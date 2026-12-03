"""KCEX Futures Consensus Signal Scanner (public-data only)."""

from __future__ import annotations

import argparse
import math
import sys
import time
from typing import Any

import config
from analysis_engine import (
    LONG, SHORT, NEUTRAL,
    build_votes, calculate_consensus, make_risk_levels, entry_quality_filters, score_signal_quality,
    calculate_master_vote_consensus, indicator_vote_gate, professional_confluence_gate,
    structural_direction_gate,
)
from kcex_client import (
    KcexAPIError, KcexClient, normalize_symbol, normalize_ticker,
)
from state_manager import (
    get_oi_change, load_state, mark_signal_sent, save_state,
    signal_is_on_cooldown,
)
from professional_engine import analyze_professional, blend_decision
from external_flow import BinanceFuturesMarketData, build_kcex_flow_snapshot
from entry_planner import make_pullback_plan, pullback_confirmed, setup_is_invalidated
from telegram_sender import send_message


def contract_symbol(contract: dict[str, Any]) -> str:
    return str(contract.get("symbol", contract.get("contractCode", ""))).strip()


def contract_base(contract: dict[str, Any]) -> str:
    base = str(contract.get("baseCoin", contract.get("base", ""))).upper().strip()
    if base:
        return base
    normalized = normalize_symbol(contract_symbol(contract))
    return normalized[:-4] if normalized.endswith("USDT") else normalized


def contract_is_active(contract: dict[str, Any]) -> bool:
    """Use KCEX's state=0 convention; recognize common string status fields."""
    if "state" in contract and contract.get("state") not in (None, ""):
        state = contract.get("state")
        if isinstance(state, bool):
            return state
        try:
            return int(state) == 0
        except (TypeError, ValueError):
            pass
    status = contract.get("status", contract.get("contractStatus"))
    if status is None or status == "":
        return True
    if isinstance(status, bool):
        return status
    text = str(status).strip().lower()
    if text in {"active", "enabled", "online", "trading", "open", "1"}:
        return True
    if text in {"inactive", "disabled", "offline", "closed", "suspended", "delisted", "0"}:
        return False
    # An unrecognized status should be visible for review, not silently
    # discarded. Symbol/quote/turnover checks still apply below.
    return True


def eligible_contracts(contracts: list[dict[str, Any]]) -> tuple[dict[str, dict[str, Any]], dict[str, int]]:
    """Return every active USDT-settled USDT-quoted contract, without allowlisting."""
    result: dict[str, dict[str, Any]] = {}
    reasons = {"inactive": 0, "not_usdt_contract": 0, "missing_symbol": 0}
    for contract in contracts:
        raw_symbol = contract_symbol(contract)
        symbol = normalize_symbol(raw_symbol)
        if not symbol:
            reasons["missing_symbol"] += 1
            continue
        if not contract_is_active(contract):
            reasons["inactive"] += 1
            continue

        quote = str(contract.get("quoteCoin", contract.get("quote", ""))).upper().strip()
        settle = str(contract.get("settleCoin", contract.get("settle", ""))).upper().strip()
        # If fields are absent, infer only from the explicit USDT symbol suffix.
        if not quote:
            quote = "USDT" if symbol.endswith("USDT") else ""
        if not settle:
            settle = quote
        if quote != "USDT" or settle != "USDT" or not symbol.endswith("USDT"):
            reasons["not_usdt_contract"] += 1
            continue

        # Keep the original API symbol for kline calls; the normalized symbol
        # is only used to join contracts and tickers.
        contract_copy = dict(contract)
        contract_copy["_api_symbol"] = raw_symbol
        contract_copy["_base_coin"] = contract_base(contract)
        result[symbol] = contract_copy
    return result, reasons


def fmt_price(value: float | None) -> str:
    if value is None:
        return "نامشخص"
    try:
        value = float(value)
    except (TypeError, ValueError):
        return "نامشخص"
    if not math.isfinite(value) or value <= 0:
        return "نامشخص"
    if value >= 1000:
        return f"{value:,.2f}"
    if value >= 1:
        return f"{value:.6f}".rstrip("0").rstrip(".")
    return f"{value:.10f}".rstrip("0").rstrip(".")


def fmt_money(value: float | None) -> str:
    if value is None or not math.isfinite(value):
        return "نامشخص"
    if value >= 1_000_000_000:
        return f"{value / 1_000_000_000:.2f}B"
    if value >= 1_000_000:
        return f"{value / 1_000_000:.2f}M"
    if value >= 1_000:
        return f"{value / 1_000:.1f}K"
    return f"{value:.2f}"


def signed_pct(value: float) -> str:
    return f"{value:+.2f}%"


def directional_return_pct(direction: str, entry: float, price: float) -> float:
    """P&L percent in trade direction, not raw price-change direction."""
    if entry <= 0:
        return 0.0
    raw_move = (price / entry - 1.0) * 100.0
    return raw_move if direction == LONG else -raw_move


def recommended_leverage(change_pct: float | None, atr_pct: float) -> int:
    extreme = change_pct is not None and (
        change_pct >= config.LONG_EXTREME_CHANGE_PCT
        or change_pct <= config.SHORT_EXTREME_CHANGE_PCT
    )
    if extreme:
        return config.LEVERAGE_EXTREME
    if atr_pct >= config.ATR_HIGH_VOL_PCT:
        return config.LEVERAGE_HIGH_VOL
    if atr_pct >= config.ATR_MEDIUM_VOL_PCT:
        return config.LEVERAGE_MEDIUM_VOL
    return config.LEVERAGE_LOW_VOL


def build_signal_message(
    symbol: str,
    ticker: dict[str, Any],
    consensus: dict[str, Any],
    votes: dict[str, str | None],
    metrics: dict[str, float],
    risk: dict[str, float],
    oi_change: float | None,
    priority: str,
    professional: dict[str, Any] | None = None,
    decision: dict[str, Any] | None = None,
    master_vote: dict[str, Any] | None = None,
    stage: str = "ENTRY",
    entry_zone: dict[str, float] | None = None,
) -> str:
    """Compact Telegram signal card; only the unified vote is displayed."""
    professional = professional or {}
    decision = decision or {}
    master_vote = master_vote or {}
    direction = str(decision.get("direction") or consensus.get("direction", NEUTRAL))
    is_long = direction == LONG
    direction_emoji = "🟢" if is_long else "🔴"
    entry = float(risk["entry"])
    change = ticker.get("change_pct")
    atr_pct = metrics.get("atr_pct", float("nan"))
    leverage = recommended_leverage(
        change, atr_pct if isinstance(atr_pct, (int, float)) and math.isfinite(float(atr_pct)) else 99.0
    )
    vote_pct = float(master_vote.get("consensus_pct", decision.get("master_consensus_pct", 0.0)) or 0.0)
    sl_pct = directional_return_pct(direction, entry, float(risk["sl"]))
    tp_pct = [directional_return_pct(direction, entry, float(risk[f"tp{i}"])) for i in (1, 2, 3)]
    change_text = signed_pct(float(change)) if isinstance(change, (int, float)) else "ناموجود"
    evidence = [str(x) for x in professional.get("evidence", []) if x]
    if not evidence:
        evidence = [
            f"ساختار ۱۵m: {'صعودی' if is_long else 'نزولی'}",
            f"حمایت/مقاومت: {'هم‌جهت با لانگ' if is_long else 'هم‌جهت با شورت'}",
        ]
    reasons = "\n".join(f"• {item}" for item in evidence[:3])

    lines = [
        "━━━━━━━━━━━━━━━━━━━━━━",
        f"{direction_emoji} <b>KCEX FUTURES | {direction}</b>",
        f"💠 <b>{symbol}</b>  ·  {priority}",
        ("📡 آماده‌باش: منتظر پولبک به ناحیه ورود" if stage == "SETUP" else "🚀 ورود تأیید شد؛ پولبک در ۵m برگشت داد"),
        "⏱ سبک: کوتاه‌مدت | تحلیل اصلی: ۱۵m | تأیید ورود: ۵m",
        "",
        f"🗳 رأی نهایی وزنی: <b>{vote_pct:.1f}%</b>  |  حد لازم: <b>{config.MIN_CONSENSUS_PCT:.0f}%</b>",
        "",
        ("<b>🎯 محدوده ورود مورد انتظار</b>" if stage == "SETUP" else "<b>🎯 سطوح ورود تأییدشده</b>"),
        (f"محدوده │ <code>{fmt_price(float((entry_zone or {}).get('low', entry)))}</code> تا <code>{fmt_price(float((entry_zone or {}).get('high', entry)))}</code>" if stage == "SETUP" else f"ورود مرجع │ <code>{fmt_price(entry)}</code>"),
        f"قیمت مطلوب │ <code>{fmt_price(entry)}</code>",
        f"حد ضرر    │ <code>{fmt_price(float(risk['sl']))}</code> <b>({signed_pct(sl_pct)})</b>",
        f"هدف اول   │ <code>{fmt_price(float(risk['tp1']))}</code> <b>({signed_pct(tp_pct[0])})</b>",
        f"هدف دوم   │ <code>{fmt_price(float(risk['tp2']))}</code> <b>({signed_pct(tp_pct[1])})</b>",
        f"هدف سوم   │ <code>{fmt_price(float(risk['tp3']))}</code> <b>({signed_pct(tp_pct[2])})</b>",
        "",
        f"📊 تغییر ۲۴ساعته: <b>{change_text}</b>",
        f"⚙️ اهرم پیشنهادی: <b>{leverage}×</b>",
        "",
        "<b>🔎 شواهد اصلی</b>",
        reasons,
        ("⏳ فقط پس از رسیدن قیمت به محدوده و تأیید برگشت ۵m، ورود نهایی ارسال می‌شود." if stage == "SETUP" else "✅ ورود با واکنش قیمت در محدوده و تأیید کندل ۵m فعال شده است."),
        "",
        "━━━━━━━━━━━━━━━━━━━━━━",
    ]
    return "\n".join(lines)

def test_api(client: KcexClient) -> None:
    contracts_raw = client.get_contracts()
    tickers_raw = client.get_tickers()
    contracts, contract_reasons = eligible_contracts(contracts_raw)
    ticker_map: dict[str, dict[str, Any]] = {}
    for raw in tickers_raw:
        normalized = normalize_ticker(raw)
        if normalized:
            ticker_map[normalized["symbol"]] = normalized

    matched = set(contracts).intersection(ticker_map)
    liquid_movers: list[tuple[str, float, float]] = []
    for symbol in matched:
        ticker = ticker_map[symbol]
        turnover, change = ticker.get("turnover_usdt"), ticker.get("change_pct")
        if turnover is not None and turnover >= config.MIN_24H_TURNOVER_USDT and change is not None:
            if change >= config.LONG_EXTREME_CHANGE_PCT or change <= config.SHORT_EXTREME_CHANGE_PCT:
                liquid_movers.append((symbol, change, turnover))

    print(f"API base (last successful endpoint): {client.last_base}")
    print(f"Raw contracts: {len(contracts_raw)} | active USDT contracts: {len(contracts)}")
    print(f"Contract exclusions: {contract_reasons}")
    print(f"Raw tickers: {len(tickers_raw)} | normalized tickers: {len(ticker_map)} | symbol matches: {len(matched)}")
    print(f"Liquid extreme movers (turnover >= {config.MIN_24H_TURNOVER_USDT:,.0f} USDT): {len(liquid_movers)}")
    for symbol, change, turnover in sorted(liquid_movers, key=lambda x: abs(x[1]), reverse=True)[:30]:
        print(f"MOVER {symbol}: 24h={change:+.2f}% turnover={turnover:,.0f} USDT")

    btc_contract = contracts.get("BTCUSDT")
    if not btc_contract:
        raise KcexAPIError("BTCUSDT was not found among active USDT futures contracts")
    candles = client.get_klines(str(btc_contract["_api_symbol"]), "Min15", 100)
    print(f"BTC 15m completed candles: {len(candles)}")
    print(f"Latest closed BTC candle: {candles[-1]}")
    print("Public market-data test passed. No order endpoint was called.")


def run_scan(client: KcexClient) -> tuple[int, int, int]:
    state = load_state()
    contracts_raw = client.get_contracts()
    ticker_raw = client.get_tickers()
    contracts, contract_reasons = eligible_contracts(contracts_raw)

    tickers_by_symbol: dict[str, dict[str, Any]] = {}
    for raw in ticker_raw:
        normalized = normalize_ticker(raw)
        if not normalized:
            continue
        old = tickers_by_symbol.get(normalized["symbol"])
        if old is None or (normalized.get("timestamp") or 0) >= (old.get("timestamp") or 0):
            tickers_by_symbol[normalized["symbol"]] = normalized

    stats = {
        "contracts_active_usdt": len(contracts), "ticker_matched": 0,
        "ticker_missing": 0, "turnover_missing": 0, "below_turnover": 0,
        "change_missing": 0, "candidates": 0, "analyzed": 0,
        "consensus_rejected": 0, "coverage_rejected": 0,
        "volatility_rejected": 0, "risk_rejected": 0,
        "quality_rejected": 0, "indicator_rejected": 0,
        "professional_rejected": 0, "composite_rejected": 0, "structure_rejected": 0, "cooldown_suppressed": 0,
        "signals_found": 0, "errors": 0, "native_flow_symbols": 0,
        "external_flow_symbols": 0, "pending_setups_waiting": 0,
    }

    candidates: list[tuple[int, float, float, str, dict[str, Any], dict[str, Any]]] = []
    for symbol, contract in contracts.items():
        ticker = tickers_by_symbol.get(symbol)
        if ticker is None:
            stats["ticker_missing"] += 1
            continue
        stats["ticker_matched"] += 1
        turnover, change = ticker.get("turnover_usdt"), ticker.get("change_pct")
        if turnover is None:
            stats["turnover_missing"] += 1
            continue
        if turnover < config.MIN_24H_TURNOVER_USDT:
            stats["below_turnover"] += 1
            continue
        if change is None:
            stats["change_missing"] += 1
            continue
        extreme = change >= config.LONG_EXTREME_CHANGE_PCT or change <= config.SHORT_EXTREME_CHANGE_PCT
        priority = 1 if extreme else 0
        candidates.append((priority, turnover, abs(change), symbol, ticker, contract))

    # Every eligible liquid contract is scanned; extreme movers only affect ordering.
    candidates.sort(key=lambda item: (item[0], item[1], item[2]), reverse=True)
    stats["candidates"] = len(candidates)
    native_flow_symbols = {x[3] for x in candidates[:max(0, config.NATIVE_FLOW_MAX_SYMBOLS_PER_SCAN)]}
    external_flow_symbols = {x[3] for x in candidates[:max(0, config.EXTERNAL_FLOW_MAX_SYMBOLS_PER_SCAN)]} if config.EXTERNAL_FLOW_ENABLED else set()
    external_client = BinanceFuturesMarketData() if external_flow_symbols else None

    print(
        f"MARKET INVENTORY | raw_contracts={len(contracts_raw)} active_USDT={len(contracts)} "
        f"exclusions={contract_reasons} tickers={len(tickers_by_symbol)} "
        f"matched={stats['ticker_matched']} candidates={len(candidates)} "
    )
    print(
        "FILTER COUNTS | "
        f"ticker_missing={stats['ticker_missing']} turnover_missing={stats['turnover_missing']} "
        f"below_min_turnover={stats['below_turnover']} change_missing={stats['change_missing']}"
    )

    signal_candidates: list[dict[str, Any]] = []
    for _priority, _turnover, _abs_change, symbol, ticker, contract in candidates:
        try:
            api_symbol = str(contract["_api_symbol"])
            candles_5m = client.get_klines(api_symbol, "Min5", config.KLINE_LIMIT)
            time.sleep(config.REQUEST_DELAY_SECONDS)
            candles_15m = client.get_klines(api_symbol, "Min15", config.KLINE_LIMIT)
            time.sleep(config.REQUEST_DELAY_SECONDS)
            candles_1h = client.get_klines(api_symbol, "Min60", config.KLINE_LIMIT)
            stats["analyzed"] += 1

            # KCEX-native public depth/tape (best effort). A missing or
            # unsupported KCEX route simply leaves that factor unavailable.
            native_depth = native_trades = None
            if symbol in native_flow_symbols:
                try:
                    native_depth = client.get_orderbook(api_symbol, 50)
                    time.sleep(config.REQUEST_DELAY_SECONDS)
                    native_trades = client.get_recent_trades(api_symbol)
                except Exception as flow_exc:
                    print(f"KCEX FLOW UNAVAILABLE | {symbol}: {type(flow_exc).__name__}")
            native_flow = build_kcex_flow_snapshot(ticker, native_depth, native_trades)
            if native_flow.get("available"):
                stats["native_flow_symbols"] += 1

            # Track native OI history separately from the external reference.
            oi_change = get_oi_change(state, symbol, ticker.get("open_interest"))
            if oi_change is not None:
                native_flow["oi_change_pct"] = oi_change
                if "KCEX_NATIVE" not in native_flow.setdefault("sources", []):
                    native_flow["sources"].append("KCEX_NATIVE")

            external_flow: dict[str, Any] = {}
            if external_client is not None and symbol in external_flow_symbols:
                try:
                    external_flow = external_client.get_snapshot(symbol)
                    if external_flow.get("available"):
                        stats["external_flow_symbols"] += 1
                except Exception as flow_exc:
                    print(f"EXTERNAL FLOW UNAVAILABLE | {symbol}: {type(flow_exc).__name__}")

            # Keep source-specific fields distinct. Prefer the KCEX-native
            # funding/OI when present; use external values only as fallback.
            flow_data = dict(native_flow)
            if external_flow.get("cvd_ratio") is not None:
                flow_data["cvd_ratio"] = external_flow["cvd_ratio"]
            if external_flow.get("trade_count") is not None:
                flow_data["trade_count"] = external_flow["trade_count"]
            if native_flow.get("native_cvd_ratio") is not None:
                flow_data["last_trade_time"] = native_flow.get("native_last_trade_time")
            elif external_flow.get("cvd_ratio") is not None:
                flow_data["last_trade_time"] = external_flow.get("last_trade_time")
            if external_flow.get("depth_imbalance") is not None:
                flow_data["depth_imbalance"] = external_flow["depth_imbalance"]
            if native_flow.get("funding_rate") is None and external_flow.get("funding_rate") is not None:
                flow_data["funding_rate"] = external_flow["funding_rate"]
            if native_flow.get("oi_change_pct") is None and external_flow.get("oi_change_pct") is not None:
                flow_data["oi_change_pct"] = external_flow["oi_change_pct"]
            if native_flow.get("native_trade_count") is not None:
                flow_data["native_trade_count"] = native_flow["native_trade_count"]
            if external_flow.get("long_short_ratio") is not None:
                flow_data["long_short_ratio"] = external_flow["long_short_ratio"]
            sources = list(native_flow.get("sources", []))
            if external_flow.get("available"):
                sources.append("BINANCE_UM")
            flow_data["sources"] = list(dict.fromkeys(sources))
            flow_data["external_reference"] = external_flow if external_flow else None

            votes, metrics = build_votes(candles_5m, candles_15m, candles_1h, ticker, oi_change)
            base_consensus = calculate_consensus(votes)
            if config.PRO_ANALYSIS_ENABLED:
                professional = analyze_professional(
                    candles_5m, candles_15m, candles_1h, ticker,
                    flow_data=flow_data, oi_change_pct=oi_change,
                )
            else:
                professional = {
                    "direction": NEUTRAL, "bias": 0.0, "confidence": 50.0,
                    "coverage_pct": 0.0, "groups": {}, "features": {}, "evidence": [],
                }
            decision = blend_decision(base_consensus, professional)

            # One weighted ballot now governs every signal path. Each section
            # contributes its real LONG/SHORT/neutral share; unavailable feeds
            # reduce coverage and never become synthetic votes.
            master_vote = calculate_master_vote_consensus(votes, professional)
            direction = str(master_vote.get("direction", NEUTRAL))
            if not master_vote.get("passed"):
                stats["composite_rejected"] += 1
                print(
                    f"MASTER VOTE REJECTED | {symbol} direction={direction} "
                    f"long={master_vote.get('long_pct', 0.0):.1f}% "
                    f"short={master_vote.get('short_pct', 0.0):.1f}% "
                    f"neutral={master_vote.get('neutral_pct', 0.0):.1f}% "
                    f"coverage={master_vote.get('coverage_pct', 0.0):.1f}% "
                    f"required={master_vote.get('threshold_pct', config.MIN_CONSENSUS_PCT):.1f}%"
                )
                continue
            if direction not in (LONG, SHORT):
                stats["consensus_rejected"] += 1
                continue

            structure_ok, structure_reasons, structure_details = structural_direction_gate(
                direction, professional, votes, metrics
            )
            if not structure_ok:
                stats["structure_rejected"] += 1
                print(
                    f"STRUCTURE REJECTED | {symbol} {direction} "
                    f"reasons={','.join(structure_reasons)}"
                )
                continue
            metrics.update(structure_details)

            # Master weighted votes decide direction. Keep the blended engine's
            # technical confidence as a descriptive/ranking field only.
            decision = dict(decision)
            blended_direction = str(decision.get("direction", NEUTRAL))
            decision["direction"] = direction
            decision["master_consensus_pct"] = float(master_vote.get("consensus_pct", 0.0))
            decision["master_coverage_pct"] = float(master_vote.get("coverage_pct", 0.0))
            decision["disagreement"] = bool(decision.get("disagreement")) or (
                blended_direction in (LONG, SHORT) and blended_direction != direction
            )

            # Preserve familiar diagnostic fields in the signal card; these
            # diagnostics no longer act as separate competing signal gates.
            _, _, indicator_details = indicator_vote_gate(direction, votes)
            _, _, professional_details = professional_confluence_gate(direction, professional)
            metrics.update(indicator_details)
            metrics.update(professional_details)
            metrics["master_consensus_pct"] = float(master_vote.get("consensus_pct", 0.0))
            metrics["master_coverage_pct"] = float(master_vote.get("coverage_pct", 0.0))

            # Blend structural levels from the legacy pivot engine and the
            # new SMC swing engine; choose the nearest valid levels around price.
            entry_reference = float(metrics.get("entry_reference", candles_15m[-1]["close"]))
            features = professional.get("features", {})
            pro_support = features.get("recent_support")
            pro_resistance = features.get("recent_resistance")
            support_options = [float(x) for x in (metrics.get("recent_support"), pro_support) if isinstance(x, (int, float)) and 0 < float(x) < entry_reference]
            resistance_options = [float(x) for x in (metrics.get("recent_resistance"), pro_resistance) if isinstance(x, (int, float)) and float(x) > entry_reference]
            support = max(support_options) if support_options else 0.0
            resistance = min(resistance_options) if resistance_options else float("inf")
            metrics["recent_support"] = support
            metrics["recent_resistance"] = resistance

            # Existing setup: wait for a fresh touch of its zone and a 5m reversal.
            pending_map = state.setdefault("pending_setups", {})
            pending = pending_map.get(symbol)
            if pending:
                current_price = float(candles_5m[-1]["close"])
                if str(pending.get("direction")) != direction or setup_is_invalidated(pending, current_price):
                    pending_map.pop(symbol, None)
                    print(f"PULLBACK SETUP CANCELLED | {symbol} reason=direction_changed_or_invalidated")
                    pending = None
                else:
                    zone_low = float(pending["zone_low"])
                    zone_high = float(pending["zone_high"])
                    was_triggered = bool(pending.get("triggered")) and abs(current_price - float(pending["entry"])) <= max(metrics.get("atr", 0.0) * 0.9, float(pending["entry"]) * 0.002)
                    confirmed = was_triggered or pullback_confirmed(
                        direction, candles_5m, zone_low, zone_high, float(metrics.get("atr", 0.0)),
                        not_before=float(pending.get("created_at", 0.0)),
                    )
                    if confirmed:
                        risk = dict(pending["risk"])
                        quality_score, quality_components = score_signal_quality(
                            direction, base_consensus, professional, decision, metrics, risk
                        )
                        metrics.update(quality_components)
                        signal_candidates.append({
                            "symbol": symbol, "direction": direction, "ticker": ticker,
                            "consensus": base_consensus, "votes": votes, "metrics": metrics,
                            "risk": risk, "oi_change": oi_change, "priority": "🎯 پولبک به ناحیه ورود تأیید شد",
                            "professional": professional, "decision": decision,
                            "quality_score": quality_score, "api_symbol": api_symbol,
                            "master_vote": master_vote, "stage": "ENTRY",
                            "entry_zone": {"low": zone_low, "high": zone_high},
                        })
                        stats["signals_found"] += 1
                        print(f"PULLBACK ENTRY CONFIRMED | {symbol} {direction} zone={zone_low:.8g}-{zone_high:.8g}")
                    else:
                        stats["pending_setups_waiting"] = stats.get("pending_setups_waiting", 0) + 1
                        print(f"PULLBACK SETUP WAITING | {symbol} {direction} zone={zone_low:.8g}-{zone_high:.8g}")
                    # Do not publish duplicate setup alerts while one is pending.
                    continue

            atr_for_quality = metrics.get("atr", float("nan"))
            quality_ok, quality_reasons, quality_details = entry_quality_filters(
                direction, candles_5m, candles_15m, candles_1h,
                atr_for_quality if math.isfinite(atr_for_quality) else 0.0,
                support, resistance,
            )
            if not quality_ok:
                stats["quality_rejected"] += 1
                print(f"QUALITY REJECTED | {symbol} {direction} reasons={','.join(quality_reasons)} details={quality_details}")
                continue
            metrics.update(quality_details)

            atr_pct = metrics.get("atr_pct", float("nan"))
            if not math.isfinite(atr_pct) or atr_pct <= 0 or atr_pct > config.MAX_ATR_PCT:
                stats["volatility_rejected"] += 1
                continue
            plan = make_pullback_plan(
                direction, candles_5m, candles_15m, metrics["atr"], support, resistance
            )
            if not plan:
                stats["risk_rejected"] += 1
                print(f"PULLBACK PLAN REJECTED | {symbol} {direction} reason=no_valid_nearby_retest_zone")
                continue
            risk = dict(plan["risk"])

            quality_score, quality_components = score_signal_quality(
                direction, base_consensus, professional, decision, metrics, risk
            )
            metrics.update(quality_components)
            # Quality is retained for ranking; the single 70% master ballot is the vote gate.
            if signal_is_on_cooldown(state, symbol, direction):
                stats["cooldown_suppressed"] += 1
                continue

            change = ticker.get("change_pct")
            extreme = change is not None and (change >= config.LONG_EXTREME_CHANGE_PCT or change <= config.SHORT_EXTREME_CHANGE_PCT)
            priority_text = "🔥 حرکت ۲۴ساعته بسیار شدید" if extreme else "💧 بازار نقدشونده · تحلیل چندعاملی"
            signal_candidates.append({
                "symbol": symbol, "direction": direction, "ticker": ticker,
                "consensus": base_consensus, "votes": votes, "metrics": metrics,
                "risk": risk, "oi_change": oi_change, "priority": priority_text,
                "professional": professional, "decision": decision,
                "quality_score": quality_score, "api_symbol": api_symbol,
                "master_vote": master_vote, "stage": "SETUP",
                "entry_zone": {"low": plan["zone_low"], "high": plan["zone_high"]},
                "plan": plan,
            })
            stats["signals_found"] += 1
            print(
                f"SIGNAL CANDIDATE | {symbol} {direction} "
                f"composite={decision['confidence']:.1f}/100 "
                f"master_votes={master_vote.get('consensus_pct', 0.0):.1f}% "
                f"pro_coverage={professional.get('coverage_pct', 0):.0f}% "
                f"quality={quality_score:.1f}/100"
            )
        except Exception as exc:
            stats["errors"] += 1
            print(f"ANALYSIS ERROR | {symbol}: {type(exc).__name__}: {exc}")
        finally:
            time.sleep(config.REQUEST_DELAY_SECONDS)

    signal_candidates.sort(
        key=lambda item: (
            float(item.get("master_vote", {}).get("consensus_pct", 0.0)),
            float(item.get("quality_score", 0.0)),
            float(item["decision"].get("confidence", 0.0)),
            float(item["ticker"].get("turnover_usdt") or 0.0),
        ),
        reverse=True,
    )
    # The configuration itself is clamped to 1..4, and this local hard cap
    # protects the signal output even if env is mis-set.
    max_total_alerts = 4
    main_signal_limit = min(max_total_alerts, config.MAX_SIGNALS_PER_SCAN)
    signals_to_send = signal_candidates[:main_signal_limit]
    if len(signal_candidates) > len(signals_to_send):
        print(
            f"MASTER VOTE TOP-4 | main_sent_limit={len(signals_to_send)} "
            f"qualified_held_back={len(signal_candidates) - len(signals_to_send)}"
        )

    sent = 0
    for item in signals_to_send:
        symbol, direction = item["symbol"], item["direction"]
        stage = item.get("stage", "ENTRY")
        message = build_signal_message(
            symbol, item["ticker"], item["consensus"], item["votes"],
            item["metrics"], item["risk"], item["oi_change"], item["priority"],
            professional=item["professional"], decision=item["decision"],
            master_vote=item["master_vote"], stage=stage, entry_zone=item.get("entry_zone"),
        )
        try:
            send_message(message)
            if stage == "SETUP":
                plan = item["plan"]
                state.setdefault("pending_setups", {})[symbol] = {
                    "direction": direction, "entry": float(plan["entry"]),
                    "zone_low": float(plan["zone_low"]), "zone_high": float(plan["zone_high"]),
                    "risk": dict(plan["risk"]), "created_at": float(plan["created_at"]),
                    "expires_at": float(plan["expires_at"]),
                    "current_at_setup": float(plan["current_at_setup"]),
                    "atr_at_setup": float(plan["atr_at_setup"]),
                }
                print(f"SETUP ALERT SENT | {symbol} {direction} entry={plan['entry']:.8g}")
            else:
                mark_signal_sent(state, symbol, direction)
                state.setdefault("pending_setups", {}).pop(symbol, None)
                print(f"ENTRY SIGNAL SENT | {symbol} {direction} composite={item['decision']['confidence']:.1f}")
            save_state(state)
            sent += 1
            time.sleep(config.TELEGRAM_SEND_DELAY_SECONDS)
        except Exception as exc:
            stats["errors"] += 1
            print(f"TELEGRAM ERROR | {symbol}: {type(exc).__name__}: {exc}")

    save_state(state)
    print(
        "SCAN COMPLETE | "
        f"active_USDT={stats['contracts_active_usdt']} matched={stats['ticker_matched']} "
        f"candidates={stats['candidates']} analyzed={stats['analyzed']} "
        f"signals_found={stats['signals_found']} sent={sent} "
        f"native_flow={stats['native_flow_symbols']} external_flow={stats['external_flow_symbols']} "
        f"coverage_rejected={stats['coverage_rejected']} indicator_rejected={stats['indicator_rejected']} "
        f"structure_rejected={stats['structure_rejected']} "
        f"professional_rejected={stats['professional_rejected']} composite_rejected={stats['composite_rejected']} quality_rejected={stats['quality_rejected']} "
        f"consensus_rejected={stats['consensus_rejected']} volatility_rejected={stats['volatility_rejected']} "
        f"risk_rejected={stats['risk_rejected']} cooldown={stats['cooldown_suppressed']} "
        f"pending_waiting={stats.get('pending_setups_waiting', 0)} "
        f"errors={stats['errors']}"
    )
    return stats["analyzed"], sent, stats["errors"]

def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--test-api", action="store_true",
        help="test public contract/ticker coverage and BTC 15m candles",
    )
    args = parser.parse_args()
    client = KcexClient()
    try:
        if args.test_api:
            test_api(client)
            return 0
        run_scan(client)
        return 0
    except Exception as exc:
        print(f"BOT ERROR: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
