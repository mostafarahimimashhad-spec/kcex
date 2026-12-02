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
    build_votes, calculate_consensus, make_risk_levels, entry_quality_filters,
)
from kcex_client import (
    KcexAPIError, KcexClient, normalize_symbol, normalize_ticker,
)
from state_manager import (
    get_oi_change, load_state, mark_signal_sent, save_state,
    signal_is_on_cooldown, discovery_is_on_cooldown, mark_discovery_sent,
)
from discovery_engine import analyze_extreme_mover, analyze_prebreakout
from telegram_sender import send_message
from trade_tracker import (
    create_tracking_record, register_tracking_record, monitor_tracked_signals,
)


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


def fmt_price(value: float) -> str:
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
) -> str:
    """Build the primary consensus alert with a clean, consistent hierarchy."""
    direction = str(consensus["direction"])
    is_long = direction == LONG
    direction_emoji = "🟢" if is_long else "🔴"
    rsi_value = metrics.get("rsi", float("nan"))
    atr_pct = metrics.get("atr_pct", float("nan"))
    change = ticker.get("change_pct")
    fund = ticker.get("funding_rate")
    oi_text = signed_pct(oi_change) if oi_change is not None else "بدون سابقه"
    funding_text = signed_pct(fund * 100.0) if fund is not None else "ناموجود"
    change_text = signed_pct(change) if change is not None else "ناموجود"
    entry = risk["entry"]
    leverage = recommended_leverage(change, atr_pct if math.isfinite(atr_pct) else 99.0)

    sl_return = directional_return_pct(direction, entry, risk["sl"])
    tp_returns = [
        directional_return_pct(direction, entry, risk[f"tp{i}"])
        for i in (1, 2, 3)
    ]

    vote_names = {
        "swing_levels": "سقف و کف",
        "support_resistance": "حمایت و مقاومت",
        "rsi": "RSI",
        "macd": "MACD",
        "ema": "EMA",
        "bollinger": "Bollinger",
        "volume": "حجم معاملات",
        "market_structure": "ساختار بازار",
        "multi_timeframe": "چندتایم‌فریم",
        "divergence": "واگرایی",
        "candlestick": "کندل‌شناسی",
        "funding": "Funding",
        "open_interest": "Open Interest",
        "vwap": "VWAP",
        "momentum": "مومنتوم",
    }
    vote_lines: list[str] = []
    for key, label in vote_names.items():
        vote = votes.get(key)
        shown = (
            "🟢 LONG" if vote == LONG else
            "🔴 SHORT" if vote == SHORT else
            "⚪ خنثی" if vote == NEUTRAL else "➖ بدون داده"
        )
        vote_lines.append(f"{label}: {shown}")

    rsi_text = f"{rsi_value:.1f}" if math.isfinite(rsi_value) else "ناموجود"
    atr_text = f"{atr_pct:.2f}%" if math.isfinite(atr_pct) else "ناموجود"
    leverage_returns = [signed_pct(value * leverage) for value in (sl_return, *tp_returns)]

    return "\n".join([
        "━━━━━━━━━━━━━━━━━━━━━━",
        f"{direction_emoji} <b>KCEX FUTURES  |  سیگنال {direction}</b>",
        f"💠 <b>{symbol}</b>  ·  {priority}",
        "",
        "<b>📊 قدرت اجماع</b>",
        f"🟢 خرید: <b>{consensus['long_pct']:.1f}%</b>     🔴 فروش: <b>{consensus['short_pct']:.1f}%</b>",
        f"🧮 پوشش آرای معتبر: <b>{consensus['coverage_pct']:.0f}%</b>",
        f"📈 تغییر ۲۴ساعته: <b>{change_text}</b>  |  💵 گردش مالی: <b>{fmt_money(ticker.get('turnover_usdt'))} USDT</b>",
        "",
        "<b>🎯 نقشه معامله</b>",
        f"ورود مرجع  │  <code>{fmt_price(entry)}</code>",
        f"حد ضرر     │  <code>{fmt_price(risk['sl'])}</code>  <b>({signed_pct(sl_return)})</b>",
        f"هدف اول    │  <code>{fmt_price(risk['tp1'])}</code>  <b>({signed_pct(tp_returns[0])})</b>",
        f"هدف دوم    │  <code>{fmt_price(risk['tp2'])}</code>  <b>({signed_pct(tp_returns[1])})</b>",
        f"هدف سوم    │  <code>{fmt_price(risk['tp3'])}</code>  <b>({signed_pct(tp_returns[2])})</b>",
        f"کف ساختاری │  <code>{fmt_price(metrics.get('recent_support', 0.0))}</code>",
        f"سقف ساختاری│  <code>{fmt_price(metrics.get('recent_resistance', 0.0))}</code>",
        f"فاصله SL: <b>{risk.get('stop_atr', 0.0):.2f} ATR</b> · فضای TP1: <b>{risk.get('tp1_room_r', 0.0):.2f}R</b>",
        "🧠 حدضرر پشت کف/سقف ساختاری با حاشیه ATR قرار گرفته؛ اگر بیش از حد دور باشد، سیگنال حذف می‌شود.",
        "",
        "<b>⚙️ مدیریت ریسک</b>",
        f"لوریج پیشنهادی: <b>{leverage}×</b>  ·  صرفاً پیشنهاد نمایشی",
        f"بازده تقریبی با لوریج: حدضرر <b>{leverage_returns[0]}</b>  |  TP1 <b>{leverage_returns[1]}</b>",
        f"TP2 <b>{leverage_returns[2]}</b>  |  TP3 <b>{leverage_returns[3]}</b>",
        "",
        "<b>🧭 شاخص‌های کلیدی</b>",
        f"RSI: <b>{rsi_text}</b>  |  ATR پانزده‌دقیقه: <b>{atr_text}</b>",
        f"Funding: <b>{funding_text}</b>  |  تغییر Open Interest: <b>{oi_text}</b>",
        "",
        "<b>🗳 جزئیات آرای ۱۵گانه</b>",
        *[f"• {line}" for line in vote_lines],
        "📡 پیگیری خودکار لمس حدضرر و اهداف: <b>فعال</b> (کندل بسته‌شده ۵ دقیقه‌ای)",
        "━━━━━━━━━━━━━━━━━━━━━━",
        "<i>تحلیل تکنیکال خطاپذیر است؛ پیش از ورود، قیمت و اندازه موقعیت را بررسی کن.</i>",
    ])

def build_discovery_message(setup: dict[str, Any]) -> str:
    """Polished independent radar alert; its score is not a win probability."""
    direction = str(setup["direction"])
    long = direction == LONG
    icon = "🟢" if long else "🔴"
    if setup.get("kind") == "BREAKOUT":
        label = "رادار شکست مقاومت" if long else "رادار شکست حمایت"
        level_label = "مقاومت پیش‌رو" if long else "حمایت زیرین"
    else:
        label = "رادار برگشت از حمایت" if long else "رادار برگشت از مقاومت"
        level_label = "حمایت معتبر" if long else "مقاومت معتبر"
    trend_15m = "هم‌جهت ✅" if setup["trend_15m"] else "تأیید نشده ◻️"
    trend_1h = "هم‌جهت ✅" if setup["trend_1h"] else "تأیید نشده ◻️"
    checks = [
        f"ساختار قیمت: {level_label} با {setup['touches']} برخورد",
        f"روند ۱۵ دقیقه: {trend_15m}",
        f"روند یک‌ساعته: {trend_1h}",
        f"ایچیموکو: {'هم‌جهت ✅' if setup['ichimoku_ok'] else 'ترکیبی ◻️'}",
        f"MACD: {'تأیید ✅' if setup['macd_ok'] else 'تأیید نشده ◻️'}",
        f"کندل: {'تأیید ✅' if setup['candle_ok'] else 'تأیید نشده ◻️'}",
        f"افزایش حجم: {'تأیید ✅' if setup['volume_ok'] else 'تأیید نشده ◻️'}",
    ]
    rsi_value = setup.get("rsi")
    rsi_text = f"{rsi_value:.1f}" if rsi_value is not None else "ناموجود"
    change = float(setup["change_pct"])
    return "\n".join([
        "━━━━━━━━━━━━━━━━━━━━━━",
        f"{icon} <b>KCEX | {label}</b>",
        f"💠 نماد: <b>{setup['symbol']}</b>  |  جهت بررسی: <b>{direction}</b>",
        f"🏅 امتیاز فنی: <b>{setup['score']:.1f} از ۱۰۰</b>",
        "<i>این امتیاز، احتمال آماری برد نیست؛ رتبه‌بندی شرایط تکنیکال است.</i>",
        "",
        "<b>📊 وضعیت بازار</b>",
        f"قیمت آخرین کندل ۱۵m: <code>{fmt_price(float(setup['price']))}</code>",
        f"تغییر ۲۴ساعته: <b>{signed_pct(change)}</b>",
        f"گردش مالی: <b>{fmt_money(float(setup['turnover_usdt']))} USDT</b>",
        f"RSI (۱۵m): <b>{rsi_text}</b>",
        "",
        "<b>🎯 نقشه احتمالی ورود</b>",
        f"محدوده بررسی: <code>{fmt_price(float(setup['entry_low']))}</code> تا <code>{fmt_price(float(setup['entry_high']))}</code>",
        f"محرک تأیید: <code>{fmt_price(float(setup['trigger']))}</code>",
        f"ابطال سناریو: <code>{fmt_price(float(setup['invalidation']))}</code>",
        f"هدف تحلیلی ۱: <code>{fmt_price(float(setup['tp1']))}</code>",
        f"هدف تحلیلی ۲: <code>{fmt_price(float(setup['tp2']))}</code>",
        "",
        "<b>🧠 بررسی چندعاملی</b>",
        *[f"• {line}" for line in checks],
        "",
        "ℹ️ سطوح سناریوی رادار از ورود مرجعِ محدوده پیشنهادی برای TP/SL پیگیری می‌شود؛ این نتیجه، معامله واقعی یا سود تحقق‌یافته نیست.",
        "⚠️ <b>هشدار:</b> این پیام رادار و واچ‌لیست مستقل است، نه سیگنال اجماع اصلی و نه دستور اجرای خودکار. ورود فقط پس از واکنش قیمت و مدیریت ریسک بررسی شود.",
        "━━━━━━━━━━━━━━━━━━━━━━",
    ])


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
        existing = tickers_by_symbol.get(normalized["symbol"])
        # Prefer the newest ticker when duplicate aliases are returned.
        if existing is None or (normalized.get("timestamp") or 0) >= (existing.get("timestamp") or 0):
            tickers_by_symbol[normalized["symbol"]] = normalized

    # Track levels from previously sent alerts before scanning for new signals.
    # This module is read-only and does not interact with order endpoints.
    tracker_events, tracker_errors = monitor_tracked_signals(
        client, state, contracts, send_message
    )
    save_state(state)
    if tracker_events or tracker_errors:
        print(
            f"TRACKER SUMMARY | events={tracker_events} errors={tracker_errors} "
            f"open={sum(item.get('status') == 'OPEN' for item in state.get('tracked_signals', []))}"
        )

    stats = {
        "contracts_active_usdt": len(contracts),
        "ticker_matched": 0,
        "ticker_missing": 0,
        "turnover_missing": 0,
        "below_turnover": 0,
        "change_missing": 0,
        "candidates": 0,
        "analyzed": 0,
        "consensus_rejected": 0,
        "coverage_rejected": 0,
        "volatility_rejected": 0,
        "risk_rejected": 0,
        "quality_rejected": 0,
        "cooldown_suppressed": 0,
        "signals_found": 0,
        "errors": 0,
    }

    candidates: list[tuple[int, float, float, str, dict[str, Any], dict[str, Any]]] = []
    for symbol, contract in contracts.items():
        ticker = tickers_by_symbol.get(symbol)
        if ticker is None:
            stats["ticker_missing"] += 1
            continue
        stats["ticker_matched"] += 1
        turnover = ticker.get("turnover_usdt")
        change = ticker.get("change_pct")
        if turnover is None:
            stats["turnover_missing"] += 1
            continue
        if turnover < config.MIN_24H_TURNOVER_USDT:
            stats["below_turnover"] += 1
            continue
        if change is None:
            stats["change_missing"] += 1
            continue
        extreme = (
            change >= config.LONG_EXTREME_CHANGE_PCT
            or change <= config.SHORT_EXTREME_CHANGE_PCT
        )
        priority = 1 if extreme else 0
        # All eligible contracts remain in the scan. Extreme movers are only
        # moved to the front of the queue, not auto-assigned a direction.
        candidates.append((priority, turnover, abs(change), symbol, ticker, contract))

    # Scan every eligible contract; order the queue by extreme-move priority,
    # then real USDT turnover, then absolute 24h move. This is not a coin allowlist.
    candidates.sort(key=lambda item: (item[0], item[1], item[2]), reverse=True)
    stats["candidates"] = len(candidates)
    print(
        f"MARKET INVENTORY | raw_contracts={len(contracts_raw)} "
        f"active_USDT={len(contracts)} exclusions={contract_reasons} "
        f"raw_tickers={len(ticker_raw)} normalized_tickers={len(tickers_by_symbol)} "
        f"matched={stats['ticker_matched']} candidates={len(candidates)}"
    )
    print(
        "FILTER COUNTS | "
        f"ticker_missing={stats['ticker_missing']} "
        f"turnover_missing={stats['turnover_missing']} "
        f"below_min_turnover={stats['below_turnover']} "
        f"change_missing={stats['change_missing']}"
    )

    messages: list[tuple[str, str, str, dict[str, Any], dict[str, Any], dict[str, Any], int]] = []
    discovery_messages: list[dict[str, Any]] = []
    for _priority, _turnover, _abs_change, symbol, ticker, contract in candidates:
        try:
            api_symbol = str(contract["_api_symbol"])
            candles_5m = client.get_klines(api_symbol, "Min5", config.KLINE_LIMIT)
            time.sleep(config.REQUEST_DELAY_SECONDS)
            candles_15m = client.get_klines(api_symbol, "Min15", config.KLINE_LIMIT)
            time.sleep(config.REQUEST_DELAY_SECONDS)
            candles_1h = client.get_klines(api_symbol, "Min60", config.KLINE_LIMIT)
            stats["analyzed"] += 1

            # Independent opportunity radar: only analyzes liquid extreme movers.
            # It uses the candles already downloaded for the consensus engine.
            try:
                radar_setups = analyze_extreme_mover(
                    symbol, ticker, candles_5m, candles_15m, candles_1h
                )
                radar_setups.extend(analyze_prebreakout(
                    symbol, ticker, candles_5m, candles_15m, candles_1h
                ))
                for setup in radar_setups:
                    radar_direction = str(setup["direction"])
                    if signal_is_on_cooldown(state, symbol, radar_direction):
                        continue
                    if discovery_is_on_cooldown(state, symbol, radar_direction):
                        continue
                    discovery_messages.append(setup)
                    print(
                        f"RADAR SETUP | {symbol} {radar_direction} "
                        f"score={setup['score']:.1f}/100 "
                        f"support_resistance={setup['level']:.10g}"
                    )
            except Exception as radar_exc:
                print(f"RADAR ERROR | {symbol}: {type(radar_exc).__name__}: {radar_exc}")

            oi_change = get_oi_change(state, symbol, ticker.get("open_interest"))
            votes, metrics = build_votes(
                candles_5m, candles_15m, candles_1h, ticker, oi_change
            )
            consensus = calculate_consensus(votes)
            direction = consensus["direction"]
            score = consensus["long_pct"] if direction == LONG else consensus["short_pct"]

            if consensus["coverage_pct"] < config.MIN_VOTE_COVERAGE_PCT:
                stats["coverage_rejected"] += 1
                continue
            if direction not in (LONG, SHORT) or score < config.MIN_CONSENSUS_PCT:
                stats["consensus_rejected"] += 1
                continue

            atr_for_quality = metrics.get("atr", float("nan"))
            quality_ok, quality_reasons, quality_details = entry_quality_filters(
                direction, candles_5m, candles_15m, candles_1h,
                atr_for_quality if math.isfinite(atr_for_quality) else 0.0,
                metrics.get("recent_support"), metrics.get("recent_resistance"),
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
            risk = make_risk_levels(
                direction,
                metrics["entry_reference"],
                metrics["atr"],
                metrics["recent_support"],
                metrics["recent_resistance"],
            )
            if not risk or risk["risk_pct"] > config.MAX_STOP_RISK_PCT:
                stats["risk_rejected"] += 1
                continue
            if signal_is_on_cooldown(state, symbol, direction):
                stats["cooldown_suppressed"] += 1
                continue

            change = ticker.get("change_pct")
            extreme = change is not None and (
                change >= config.LONG_EXTREME_CHANGE_PCT
                or change <= config.SHORT_EXTREME_CHANGE_PCT
            )
            priority_text = "🔥 حرکت ۲۴ساعته بسیار شدید" if extreme else "💧 گردش مالی بالاتر از حداقل"
            leverage = recommended_leverage(change, atr_pct)
            message = build_signal_message(
                symbol, ticker, consensus, votes, metrics, risk,
                oi_change, priority_text,
            )
            messages.append((symbol, direction, message, consensus, ticker, risk, leverage))
            stats["signals_found"] += 1
            print(f"SIGNAL FOUND | {symbol} {direction} consensus={score:.1f}% coverage={consensus['coverage_pct']:.0f}%")

        except Exception as exc:
            stats["errors"] += 1
            print(f"ANALYSIS ERROR | {symbol}: {type(exc).__name__}: {exc}")
        finally:
            time.sleep(config.REQUEST_DELAY_SECONDS)

    # Keep one best direction per symbol to avoid contradictory radar notices.
    best_by_symbol: dict[str, dict[str, Any]] = {}
    for setup in discovery_messages:
        old = best_by_symbol.get(setup["symbol"])
        if old is None or setup["score"] > old["score"]:
            best_by_symbol[setup["symbol"]] = setup
    discovery_messages = sorted(
        best_by_symbol.values(),
        key=lambda item: (item["score"], item["turnover_usdt"]),
        reverse=True,
    )
    stats["radar_setups"] = len(discovery_messages)

    # Persist updated OI snapshots even when no signal is sent.
    save_state(state)

    signals_to_send = messages
    if config.MAX_SIGNALS_PER_SCAN > 0:
        signals_to_send = messages[:config.MAX_SIGNALS_PER_SCAN]
        omitted = max(0, len(messages) - len(signals_to_send))
        if omitted:
            print(f"TELEGRAM CAP | {omitted} qualified signals were not sent because MAX_SIGNALS_PER_SCAN={config.MAX_SIGNALS_PER_SCAN}; all candidates were still analyzed")

    sent = 0
    for symbol, direction, message, signal_consensus, signal_ticker, signal_risk, signal_leverage in signals_to_send:
        try:
            # Text-only delivery. Images are intentionally disabled.
            send_message(message)
            tracking = create_tracking_record(
                symbol=symbol,
                api_symbol=str(contracts[symbol]["_api_symbol"]),
                direction=direction,
                entry=float(signal_risk["entry"]),
                stop=float(signal_risk["sl"]),
                targets={
                    "tp1": float(signal_risk["tp1"]),
                    "tp2": float(signal_risk["tp2"]),
                    "tp3": float(signal_risk["tp3"]),
                },
                source="CONSENSUS",
            )
            register_tracking_record(state, tracking)
            mark_signal_sent(state, symbol, direction)
            save_state(state)
            sent += 1
            print(f"TELEGRAM SENT | {symbol} {direction}")
            time.sleep(config.TELEGRAM_SEND_DELAY_SECONDS)
        except Exception as exc:
            stats["errors"] += 1
            print(f"TELEGRAM ERROR | {symbol}: {type(exc).__name__}: {exc}")

    # Send the best independent radar alerts; the rest were still analyzed.
    radar_to_send = discovery_messages
    if config.MAX_DISCOVERY_ALERTS_PER_SCAN > 0:
        radar_to_send = radar_to_send[:config.MAX_DISCOVERY_ALERTS_PER_SCAN]
    for setup in radar_to_send:
        symbol = setup["symbol"]
        direction = setup["direction"]
        # If the primary consensus signal for this direction was sent above,
        # it already carries priority and suppresses a duplicate radar alert.
        if signal_is_on_cooldown(state, symbol, direction):
            continue
        if discovery_is_on_cooldown(state, symbol, direction):
            continue
        try:
            # Radar setups are tracked as hypothetical scenarios from their
            # reference entry (midpoint of the displayed entry zone). This is
            # price-level monitoring only, never an executed-position claim.
            score = float(setup["score"])
            send_message(build_discovery_message(setup))
            entry_reference = (float(setup["entry_low"]) + float(setup["entry_high"])) / 2.0
            radar_tracking = create_tracking_record(
                symbol=symbol,
                api_symbol=str(contracts[symbol]["_api_symbol"]),
                direction=direction,
                entry=entry_reference,
                stop=float(setup["invalidation"]),
                targets={
                    "tp1": float(setup["tp1"]),
                    "tp2": float(setup["tp2"]),
                },
                source="RADAR",
            )
            radar_tracking["radar_kind"] = str(setup.get("kind", "REVERSAL"))
            radar_tracking["radar_score"] = score
            radar_tracking["entry_zone"] = [float(setup["entry_low"]), float(setup["entry_high"])]
            register_tracking_record(state, radar_tracking)
            mark_discovery_sent(state, symbol, direction)
            save_state(state)
            sent += 1
            print(f"RADAR TELEGRAM SENT | {symbol} {direction} score={score:.1f}")
            time.sleep(config.TELEGRAM_SEND_DELAY_SECONDS)
        except Exception as exc:
            stats["errors"] += 1
            print(f"RADAR TELEGRAM ERROR | {symbol}: {type(exc).__name__}: {exc}")

    print(
        "SCAN COMPLETE | "
        f"active_USDT={stats['contracts_active_usdt']} "
        f"matched={stats['ticker_matched']} candidates={stats['candidates']} "
        f"analyzed={stats['analyzed']} found={stats['signals_found']} "
        f"radar_setups={stats.get('radar_setups', 0)} sent={sent} "
        f"coverage_rejected={stats['coverage_rejected']} quality_rejected={stats['quality_rejected']} "
        f"consensus_rejected={stats['consensus_rejected']} "
        f"volatility_rejected={stats['volatility_rejected']} "
        f"risk_rejected={stats['risk_rejected']} "
        f"cooldown={stats['cooldown_suppressed']} errors={stats['errors']}"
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
