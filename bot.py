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
)
from kcex_client import (
    KcexAPIError, KcexClient, normalize_symbol, normalize_ticker,
)
from state_manager import (
    get_oi_change, load_state, mark_signal_sent, save_state,
    signal_is_on_cooldown, discovery_is_on_cooldown, mark_discovery_sent,
    expire_radar_watchlist, add_radar_watch, radar_watch_for, resolve_radar_watch,
)
from discovery_engine import (
    analyze_extreme_mover, analyze_prebreakout, enrich_radar_with_professional,
)
from professional_engine import analyze_professional, blend_decision
from external_flow import BinanceFuturesMarketData, build_kcex_flow_snapshot
from telegram_sender import send_message
from trade_tracker import create_tracking_record, register_tracking_record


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
    radar_confirmed: bool = False,
    master_vote: dict[str, Any] | None = None,
) -> str:
    """Compose a concise actual-signal card with multi-factor context."""
    professional = professional or {}
    decision = decision or {}
    master_vote = master_vote or {}
    direction = str(decision.get("direction") or consensus["direction"])
    is_long = direction == LONG
    direction_emoji = "🟢" if is_long else "🔴"
    rsi_value = metrics.get("rsi", float("nan"))
    atr_pct = metrics.get("atr_pct", float("nan"))
    change = ticker.get("change_pct")
    fund = ticker.get("funding_rate")
    oi_text = signed_pct(oi_change) if oi_change is not None else "ناموجود"
    funding_text = signed_pct(fund * 100.0) if fund is not None else "ناموجود"
    change_text = signed_pct(change) if change is not None else "ناموجود"
    entry = risk["entry"]
    leverage = recommended_leverage(change, atr_pct if math.isfinite(atr_pct) else 99.0)
    sl_return = directional_return_pct(direction, entry, risk["sl"])
    tp_returns = [directional_return_pct(direction, entry, risk[f"tp{i}"]) for i in (1, 2, 3)]
    vote_names = {
        "swing_levels": "سقف و کف", "support_resistance": "حمایت و مقاومت",
        "rsi": "RSI", "macd": "MACD", "ema": "EMA",
        "bollinger": "Bollinger", "volume": "حجم معاملات",
        "market_structure": "ساختار بازار", "multi_timeframe": "چندتایم‌فریم",
        "divergence": "واگرایی", "candlestick": "کندل‌شناسی",
        "funding": "Funding", "open_interest": "Open Interest",
        "vwap": "VWAP", "momentum": "مومنتوم",
    }
    vote_lines: list[str] = []
    for key, label in vote_names.items():
        vote = votes.get(key)
        shown = "🟢 LONG" if vote == LONG else "🔴 SHORT" if vote == SHORT else "⚪ خنثی" if vote == NEUTRAL else "➖ بدون داده"
        vote_lines.append(f"{label}: {shown}")

    group_labels = {
        "regime": "رژیم", "structure": "ساختار", "smc": "SMC",
        "quant": "Quant", "flow": "Order Flow", "derivatives": "مشتقات",
        "momentum": "مومنتوم",
    }
    group_lines = []
    for key, label in group_labels.items():
        group = professional.get("groups", {}).get(key, {})
        if not group.get("available"):
            mark = "➖"
        else:
            bias = float(group.get("bias", 0.0))
            mark = "🟢" if bias > 0.12 else "🔴" if bias < -0.12 else "⚪"
        group_lines.append(f"{label}: {mark}")

    features = professional.get("features", {})
    profile = features.get("volume_profile") or {}
    fib = features.get("fib") or {}
    flow = features.get("flow") or {}
    rsi_text = f"{rsi_value:.1f}" if math.isfinite(rsi_value) else "ناموجود"
    atr_text = f"{atr_pct:.2f}%" if math.isfinite(atr_pct) else "ناموجود"
    confidence = float(decision.get("confidence", 50.0))
    base_coverage = float(decision.get("base_coverage_pct", consensus.get("coverage_pct", 0.0)))
    pro_coverage = float(decision.get("professional_coverage_pct", professional.get("coverage_pct", 0.0)))
    leverage_returns = [signed_pct(value * leverage) for value in (sl_return, *tp_returns)]
    tp1_room_value = risk.get("tp1_room_r")
    tp1_room_text = (
        f"{float(tp1_room_value):.2f}R"
        if isinstance(tp1_room_value, (int, float)) and math.isfinite(float(tp1_room_value))
        else "سطح مخالف مشخص نشد"
    )
    flow_sources = "+".join(flow.get("sources", [])) or "داده مستقیم ناموجود"
    radar_label = "🎯 تأییدشده از واچ‌لیست رادار" if radar_confirmed else "📡 سیگنال مستقل موتور اصلی"
    regime = str(features.get("regime", "نامشخص"))
    fib_levels = fib.get("levels") or {}
    fib_mid = fib_levels.get("0.5")
    fib_ext = fib_levels.get("1.618")
    liquidity_map = features.get("liquidity_map") or {}
    squeeze = features.get("squeeze_context") or {}

    lines = [
        "━━━━━━━━━━━━━━━━━━━━━━",
        f"{direction_emoji} <b>KCEX FUTURES | سیگنال {direction}</b>",
        f"💠 <b>{symbol}</b>  ·  {priority}",
        radar_label,
        "",
        "<b>🧠 تصمیم چندعاملی</b>",
        f"امتیاز فنی ترکیبی: <b>{confidence:.1f}/100</b>  ·  کیفیت انتخاب: <b>{float(metrics.get('quality_score', 0.0)):.1f}/100</b>",
        f"پوشش موتور حرفه‌ای: <b>{pro_coverage:.0f}%</b>",
        f"اجماع پایه: خرید <b>{consensus['long_pct']:.1f}%</b> | فروش <b>{consensus['short_pct']:.1f}%</b> | پوشش <b>{base_coverage:.0f}%</b>",
        f"<b>🗳 رأی نهایی همه بخش‌ها: {float(master_vote.get('consensus_pct', 0.0)):.1f}% {direction}</b> · حد لازم {float(master_vote.get('threshold_pct', config.MIN_CONSENSUS_PCT)):.0f}% · پوشش داده {float(master_vote.get('coverage_pct', 0.0)):.1f}%",
        f"LONG <b>{float(master_vote.get('long_pct', 0.0)):.1f}%</b> | SHORT <b>{float(master_vote.get('short_pct', 0.0)):.1f}%</b> | خنثی <b>{float(master_vote.get('neutral_pct', 0.0)):.1f}%</b>",
        f"رأی اندیکاتورها: تأیید هم‌جهت <b>{float(metrics.get('indicator_support_pct', 0.0)):.1f}%</b> · توافق رأی‌های جهت‌دار <b>{float(metrics.get('indicator_agreement_pct', 0.0)):.1f}%</b>",
        f"اندیکاتورهای موافق/مخالف: <b>{int(metrics.get('supporting_indicator_votes', 0))}</b> / <b>{int(metrics.get('opposing_indicator_votes', 0))}</b> · هم‌جهتی گروه حرفه‌ای <b>{float(metrics.get('professional_group_alignment_pct', 0.0)):.1f}%</b>",
        f"رژیم بازار: <b>{'رونددار' if regime == 'TREND' else 'رنج/گذار'}</b>  ·  Order Flow: <b>{flow_sources}</b>",
        " | ".join(group_lines),
        "بخش‌های رأی‌دهنده: " + " | ".join(
            f"{item.get('label', key)} {item.get('vote', 'UNAVAILABLE')} "
            f"({float(item.get('effective_weight', 0.0)):.1f}وزن)"
            for key, item in (master_vote.get("sections", {}) or {}).items()
            if float(item.get("effective_weight", 0.0)) > 0
        ),
        "",
        "<b>🎯 نقشه معامله</b>",
        f"ورود مرجع │ <code>{fmt_price(entry)}</code>",
        f"حد ضرر    │ <code>{fmt_price(risk['sl'])}</code> <b>({signed_pct(sl_return)})</b>",
        f"هدف اول   │ <code>{fmt_price(risk['tp1'])}</code> <b>({signed_pct(tp_returns[0])})</b>",
        f"هدف دوم   │ <code>{fmt_price(risk['tp2'])}</code> <b>({signed_pct(tp_returns[1])})</b>",
        f"هدف سوم   │ <code>{fmt_price(risk['tp3'])}</code> <b>({signed_pct(tp_returns[2])})</b>",
        f"کف/سقف ساختاری │ <code>{fmt_price(metrics.get('recent_support'))}</code> / <code>{fmt_price(metrics.get('recent_resistance'))}</code>",
        f"فاصله SL: <b>{risk.get('stop_atr', 0.0):.2f} ATR</b> · فضای TP1: <b>{tp1_room_text}</b>",
        "",
        "<b>📐 نقشه حرفه‌ای بازار</b>",
        f"Volume Profile تقریبی │ POC <code>{fmt_price(profile.get('poc'))}</code> · VAH/VAL <code>{fmt_price(profile.get('vah'))}</code>/<code>{fmt_price(profile.get('val'))}</code>",
        f"HVN/LVN <code>{fmt_price(profile.get('hvn'))}</code>/<code>{fmt_price(profile.get('lvn'))}</code> · Anchored VWAP <code>{fmt_price(features.get('anchored_vwap'))}</code>",
        f"Fib ۵۰٪ <code>{fmt_price(fib_mid)}</code> · Extension ۱.۶۱۸ <code>{fmt_price(fib_ext)}</code> · ADX <b>{features.get('adx'):.1f}</b>" if isinstance(features.get("adx"), (int, float)) else f"Fib ۵۰٪ <code>{fmt_price(fib_mid)}</code> · Extension ۱.۶۱۸ <code>{fmt_price(fib_ext)}</code> · ADX ناموجود",
        f"نقدینگی بالا/پایین: <code>{fmt_price(liquidity_map.get('buy_side_pool'))}</code>/<code>{fmt_price(liquidity_map.get('sell_side_pool'))}</code> · ریسک فشار لانگ/شورت: {'بله' if squeeze.get('long_squeeze_risk') else 'خیر'}/{ 'بله' if squeeze.get('short_squeeze_risk') else 'خیر' }",
        f"RSI: <b>{rsi_text}</b>  ·  ATR ۱۵m: <b>{atr_text}</b>  ·  تغییر ۲۴h: <b>{change_text}</b>",
        f"Funding: <b>{funding_text}</b>  ·  تغییر OI: <b>{oi_text}</b>",
        f"CVD: <b>{signed_pct(float(flow.get('cvd_ratio') if flow.get('cvd_ratio') is not None else flow.get('native_cvd_ratio')) * 100.0) if flow.get('cvd_ratio') is not None or flow.get('native_cvd_ratio') is not None else 'ناموجود'}</b> · عدم‌تعادل دفتر سفارش: <b>{signed_pct(float(flow.get('depth_imbalance') if flow.get('depth_imbalance') is not None else flow.get('native_depth_imbalance')) * 100.0) if flow.get('depth_imbalance') is not None or flow.get('native_depth_imbalance') is not None else 'ناموجود'}</b>",
        "",
        "<b>🔎 مهم‌ترین شواهد</b>",
        *[f"• {item}" for item in professional.get("evidence", [])[:6]],
        "",
        "<b>⚙️ اهرم پیشنهادی</b>",
        f"<b>{leverage}×</b>  ·  بازده تقریبی با اهرم: SL <b>{leverage_returns[0]}</b> | TP1 <b>{leverage_returns[1]}</b>",
        f"TP2 <b>{leverage_returns[2]}</b> | TP3 <b>{leverage_returns[3]}</b>",
        "",
        "<b>🗳 رأی‌های موتور پایه</b>",
        *[f"• {line}" for line in vote_lines],
        "📡 پیگیری لمس TP/SL: فعال · بر اساس کندل‌های بسته‌شده ۵ دقیقه‌ای",
        "━━━━━━━━━━━━━━━━━━━━━━",
    ]
    return "\n".join(lines)

def build_discovery_message(setup: dict[str, Any]) -> str:
    """Build a watchlist-only radar message; never expose entry/SL/TP levels."""
    direction = str(setup.get("direction", "LONG"))
    long = direction == LONG
    icon = "🟢" if long else "🔴"
    breakout = setup.get("kind") == "BREAKOUT"
    label = ("رادار شکست مقاومت" if long else "رادار شکست حمایت") if breakout else ("رادار برگشت احتمالی" if long else "رادار برگشت احتمالی")
    change = setup.get("change_pct")
    change_text = signed_pct(float(change)) if isinstance(change, (int, float)) else "ناموجود"
    price = setup.get("price")
    rsi_value = setup.get("rsi")
    evidence = list(setup.get("evidence", []))
    if not evidence:
        evidence = [
            f"ساختار قیمت: {'حمایت' if long else 'مقاومت'} با {setup.get('touches', 0)} برخورد",
            f"روند ۱۵ دقیقه: {'هم‌جهت' if setup.get('trend_15m') else 'ترکیبی'}",
            f"روند یک‌ساعته: {'هم‌جهت' if setup.get('trend_1h') else 'ترکیبی'}",
            f"SMC/کندل: {'تأیید اولیه' if setup.get('candle_ok') else 'در حال بررسی'}",
        ]
    lines = [
        "━━━━━━━━━━━━━━━━━━━━━━",
        f"{icon} <b>KCEX | {label}</b>",
        f"💠 نماد: <b>{setup.get('symbol', 'N/A')}</b>  |  جهت زیرنظرگیری: <b>{direction}</b>",
        f"🏅 امتیاز فنی رادار: <b>{float(setup.get('score', 0.0)):.1f}/100</b>",
        f"🗳 اجماع رأی همه بخش‌ها: <b>{float(setup.get('composite_consensus_pct', 0.0)):.1f}%</b>",
        "",
        "<b>📊 وضعیت بازار</b>",
        f"قیمت آخرین کندل ۱۵m: <code>{fmt_price(float(price))}</code>" if isinstance(price, (int, float)) else "قیمت: ناموجود",
        f"تغییر ۲۴ساعته: <b>{change_text}</b>",
        f"گردش مالی: <b>{fmt_money(float(setup.get('turnover_usdt', 0.0))) } USDT</b>",
        f"تأیید حرفه‌ای: <b>{setup.get('professional_status', 'ناموجود')}</b> · پوشش {float(setup.get('professional_coverage_pct', 0.0)):.0f}% · تعدیل امتیاز {float(setup.get('professional_adjustment', 0.0)):+.1f}",
        f"RSI: <b>{float(rsi_value):.1f}</b>" if isinstance(rsi_value, (int, float)) else "RSI: ناموجود",
        "",
        "<b>🧠 دلایل زیرنظرگیری</b>",
        *[f"• {item}" for item in evidence[:7]],
        "",
        f"⏳ واچ‌لیست تحلیلی تا {int(config.RADAR_WATCH_TTL_HOURS)} ساعت نگهداری می‌شود.",
        "ℹ️ این پیام فقط هشدار فرصت احتمالی است؛ نقطه ورود، حد ضرر و تارگت ندارد و وارد ردیاب معاملات نمی‌شود. سیگنال واقعی فقط پس از تأیید موتور اصلی ارسال خواهد شد.",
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
    expire_radar_watchlist(state)
    preexisting_radar_watch_keys = set(state.get("radar_watchlist", {})) if isinstance(state.get("radar_watchlist"), dict) else set()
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
        "professional_rejected": 0, "composite_rejected": 0, "cooldown_suppressed": 0,
        "signals_found": 0, "errors": 0, "native_flow_symbols": 0,
        "external_flow_symbols": 0,
    }

    watch_symbols = {
        str(item.get("symbol"))
        for item in state.get("radar_watchlist", {}).values()
        if isinstance(item, dict) and item.get("symbol")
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
        priority = 2 if symbol in watch_symbols else 1 if extreme else 0
        candidates.append((priority, turnover, abs(change), symbol, ticker, contract))

    # Every eligible contract remains in the scan. Existing radar watchlist and
    # extreme 24h movers only change ordering, never define a directional bias.
    candidates.sort(key=lambda item: (item[0], item[1], item[2]), reverse=True)
    stats["candidates"] = len(candidates)
    native_flow_symbols = {x[3] for x in candidates[:max(0, config.NATIVE_FLOW_MAX_SYMBOLS_PER_SCAN)]}
    external_flow_symbols = {x[3] for x in candidates[:max(0, config.EXTERNAL_FLOW_MAX_SYMBOLS_PER_SCAN)]} if config.EXTERNAL_FLOW_ENABLED else set()
    external_client = BinanceFuturesMarketData() if external_flow_symbols else None

    print(
        f"MARKET INVENTORY | raw_contracts={len(contracts_raw)} active_USDT={len(contracts)} "
        f"exclusions={contract_reasons} tickers={len(tickers_by_symbol)} "
        f"matched={stats['ticker_matched']} candidates={len(candidates)} "
        f"radar_watchlist={len(watch_symbols)}"
    )
    print(
        "FILTER COUNTS | "
        f"ticker_missing={stats['ticker_missing']} turnover_missing={stats['turnover_missing']} "
        f"below_min_turnover={stats['below_turnover']} change_missing={stats['change_missing']}"
    )

    signal_candidates: list[dict[str, Any]] = []
    radar_setups_all: list[dict[str, Any]] = []
    passed_master_votes: dict[tuple[str, str], dict[str, Any]] = {}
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

            # The radar and the actual signal engine share professional
            # structure/Fibonacci/flow evidence, but radar remains a watchlist
            # only and its hidden scenario levels are never sent/tracked.
            try:
                found_radar = analyze_extreme_mover(symbol, ticker, candles_5m, candles_15m, candles_1h)
                found_radar.extend(analyze_prebreakout(symbol, ticker, candles_5m, candles_15m, candles_1h))
                for setup in found_radar:
                    setup["evidence"] = list(dict.fromkeys(
                        list(setup.get("evidence", [])) + list(setup.get("checks", []))
                    ))[:6]
                found_radar = enrich_radar_with_professional(found_radar, professional)
                radar_setups_all.extend(found_radar)
            except Exception as radar_exc:
                print(f"RADAR ERROR | {symbol}: {type(radar_exc).__name__}: {radar_exc}")

            minimum_base_coverage = max(
                config.MIN_VOTE_COVERAGE_PCT,
                config.MIN_BASE_COVERAGE_FOR_SIGNAL,
            )
            if base_consensus["coverage_pct"] < minimum_base_coverage:
                stats["coverage_rejected"] += 1
                continue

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
            passed_master_votes[(symbol, direction)] = master_vote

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
            risk = make_risk_levels(direction, entry_reference, metrics["atr"], support, resistance)
            if not risk or risk["risk_pct"] > config.MAX_STOP_RISK_PCT:
                stats["risk_rejected"] += 1
                continue

            quality_score, quality_components = score_signal_quality(
                direction, base_consensus, professional, decision, metrics, risk
            )
            metrics.update(quality_components)
            # Quality is retained for ranking; the single 80% master ballot is the vote gate.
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
                "master_vote": master_vote,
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

    # Deduplicate radar ideas and persist them as non-trading watchlist entries.
    best_by_symbol: dict[tuple[str, str], dict[str, Any]] = {}
    for setup in radar_setups_all:
        setup_key = (str(setup.get("symbol", "")), str(setup.get("direction", "")))
        old = best_by_symbol.get(setup_key)
        if old is None or float(setup.get("score", 0.0)) > float(old.get("score", 0.0)):
            best_by_symbol[setup_key] = setup
    # Keep all internally detected radar watches (the watchlist is not a
    # Telegram alert); only the outgoing radar messages must pass the 80% ballot.
    radar_watch_setups = sorted(
        best_by_symbol.values(),
        key=lambda item: (float(item.get("score", 0.0)), float(item.get("turnover_usdt", 0.0))),
        reverse=True,
    )
    for setup in radar_watch_setups:
        add_radar_watch(state, setup)
    stats["radar_setups"] = len(radar_watch_setups)

    qualified_radar: list[dict[str, Any]] = []
    for setup in radar_watch_setups:
        key = (str(setup.get("symbol", "")), str(setup.get("direction", "")))
        master = passed_master_votes.get(key)
        if not master or not master.get("passed"):
            continue
        setup["composite_consensus_pct"] = float(master.get("consensus_pct", 0.0))
        qualified_radar.append(setup)
    radar_setups = sorted(
        qualified_radar,
        key=lambda item: (
            float(item.get("composite_consensus_pct", 0.0)),
            float(item.get("score", 0.0)),
            float(item.get("turnover_usdt", 0.0)),
        ),
        reverse=True,
    )

    # A same-direction radar watch is consumed only after the actual Telegram
    # signal succeeds. Opposite-direction radar watches are cancelled then.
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
    # protects the combined main-signal + radar output even if env is mis-set.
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
        current_watch = radar_watch_for(state, symbol)
        radar_confirmed = bool(
            f"{symbol}:{direction}" in preexisting_radar_watch_keys
            and current_watch and current_watch.get("direction") == direction
        )
        message = build_signal_message(
            symbol, item["ticker"], item["consensus"], item["votes"],
            item["metrics"], item["risk"], item["oi_change"], item["priority"],
            professional=item["professional"], decision=item["decision"],
            radar_confirmed=radar_confirmed, master_vote=item["master_vote"],
        )
        try:
            send_message(message)
            tracking = create_tracking_record(
                symbol=symbol, api_symbol=item["api_symbol"], direction=direction,
                entry=float(item["risk"]["entry"]), stop=float(item["risk"]["sl"]),
                targets={
                    "tp1": float(item["risk"]["tp1"]),
                    "tp2": float(item["risk"]["tp2"]),
                    "tp3": float(item["risk"]["tp3"]),
                },
                source="CONSENSUS",
            )
            register_tracking_record(state, tracking)
            mark_signal_sent(state, symbol, direction)
            resolve_radar_watch(state, symbol, direction)
            save_state(state)
            sent += 1
            print(f"SIGNAL SENT | {symbol} {direction} composite={item['decision']['confidence']:.1f}")
            time.sleep(config.TELEGRAM_SEND_DELAY_SECONDS)
        except Exception as exc:
            stats["errors"] += 1
            print(f"TELEGRAM ERROR | {symbol}: {type(exc).__name__}: {exc}")

    # Radar messages remain watchlist-only and share the hard four-message cap.
    remaining_slots = max(0, 4 - sent)
    radar_limit = min(max(0, config.MAX_DISCOVERY_ALERTS_PER_SCAN), remaining_slots)
    radar_to_send = radar_setups[:radar_limit]
    for setup in radar_to_send:
        symbol, direction = str(setup["symbol"]), str(setup["direction"])
        if signal_is_on_cooldown(state, symbol, direction):
            continue
        if discovery_is_on_cooldown(state, symbol, direction):
            continue
        try:
            send_message(build_discovery_message(setup))
            mark_discovery_sent(state, symbol, direction)
            save_state(state)
            sent += 1
            print(f"RADAR SENT | {symbol} {direction} score={float(setup.get('score', 0.0)):.1f}")
            time.sleep(config.TELEGRAM_SEND_DELAY_SECONDS)
        except Exception as exc:
            stats["errors"] += 1
            print(f"RADAR TELEGRAM ERROR | {symbol}: {type(exc).__name__}: {exc}")

    expire_radar_watchlist(state)
    save_state(state)
    print(
        "SCAN COMPLETE | "
        f"active_USDT={stats['contracts_active_usdt']} matched={stats['ticker_matched']} "
        f"candidates={stats['candidates']} analyzed={stats['analyzed']} "
        f"signals_found={stats['signals_found']} radar_setups={stats['radar_setups']} sent={sent} "
        f"native_flow={stats['native_flow_symbols']} external_flow={stats['external_flow_symbols']} "
        f"coverage_rejected={stats['coverage_rejected']} indicator_rejected={stats['indicator_rejected']} "
        f"professional_rejected={stats['professional_rejected']} composite_rejected={stats['composite_rejected']} quality_rejected={stats['quality_rejected']} "
        f"consensus_rejected={stats['consensus_rejected']} volatility_rejected={stats['volatility_rejected']} "
        f"risk_rejected={stats['risk_rejected']} cooldown={stats['cooldown_suppressed']} "
        f"watchlist_active={len(state.get('radar_watchlist', {}))} errors={stats['errors']}"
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
