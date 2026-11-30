"""KCEX Futures Consensus Signal Scanner (read-only; no trade execution)."""

from __future__ import annotations

import argparse
import math
import sys
import time
from datetime import datetime, timezone
from typing import Any

import config
from analysis_engine import (
    LONG, SHORT, NEUTRAL,
    build_votes, calculate_consensus, make_risk_levels,
)
from kcex_client import KcexAPIError, KcexClient, normalize_ticker, number
from state_manager import (
    get_oi_change, load_state, mark_signal_sent, save_state,
    signal_is_on_cooldown,
)
from telegram_sender import send_message


def contract_base(contract: dict[str, Any]) -> str:
    base = str(contract.get("baseCoin", "")).upper()
    if base:
        return base
    symbol = str(contract.get("symbol", "")).upper()
    return symbol.split("_", 1)[0] if "_" in symbol else symbol.removesuffix("USDT")


def eligible_contracts(contracts: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    result = {}
    for contract in contracts:
        symbol = str(contract.get("symbol", "")).upper()
        quote = str(contract.get("quoteCoin", "USDT")).upper()
        settle = str(contract.get("settleCoin", "USDT")).upper()
        state = contract.get("state", 0)
        base = contract_base(contract)
        if not symbol or quote != "USDT" or settle != "USDT":
            continue
        if base not in config.RELIABLE_BASES:
            continue
        try:
            if int(state) != 0:
                continue
        except (TypeError, ValueError):
            pass
        result[symbol] = contract
    return result


def fmt_price(value: float) -> str:
    if value >= 1000:
        return f"{value:,.2f}"
    if value >= 1:
        return f"{value:.5f}".rstrip("0").rstrip(".")
    return f"{value:.8f}".rstrip("0").rstrip(".")


def fmt_money(value: float) -> str:
    if value >= 1_000_000_000:
        return f"{value / 1_000_000_000:.2f}B"
    if value >= 1_000_000:
        return f"{value / 1_000_000:.2f}M"
    return f"{value / 1_000:.1f}K"


def build_signal_message(symbol: str, ticker: dict[str, Any], consensus: dict[str, Any],
                         votes: dict[str, str | None], metrics: dict[str, float],
                         risk: dict[str, float], contract: dict[str, Any],
                         oi_change: float | None, priority: str) -> str:
    direction = consensus["direction"]
    emoji = "🟢" if direction == LONG else "🔴"
    base = symbol.replace("_", "")
    rsi_value = metrics.get("rsi", float("nan"))
    atr_pct = metrics.get("atr_pct", float("nan"))
    fund = ticker.get("funding_rate")
    oi_text = f"{oi_change:+.2f}%" if oi_change is not None else "دادهٔ قبلی موجود نیست"
    funding_text = f"{fund * 100:+.4f}%" if fund is not None else "ناموجود"
    change = ticker.get("change_pct")
    change_text = f"{change:+.2f}%" if change is not None else "ناموجود"

    vote_lines = []
    vote_names = {
        "swing_levels": "سقف/کف",
        "support_resistance": "حمایت/مقاومت",
        "rsi": "RSI",
        "macd": "MACD",
        "ema": "EMA",
        "bollinger": "Bollinger",
        "volume": "حجم",
        "market_structure": "ساختار بازار",
        "multi_timeframe": "چندتایم‌فریم",
        "divergence": "واگرایی",
        "candlestick": "کندل‌شناسی",
        "funding": "Funding",
        "open_interest": "Open Interest",
        "vwap": "VWAP",
        "momentum": "مومنتوم",
    }
    for key, label in vote_names.items():
        vote = votes.get(key)
        shown = "خنثی" if vote == NEUTRAL else "LONG" if vote == LONG else "SHORT" if vote == SHORT else "بدون داده"
        vote_lines.append(f"• {label}: {shown}")

    return "\n".join([
        f"{emoji} KCEX FUTURES | سیگنال {direction}",
        f"💠 نماد: {base}/USDT",
        f"📊 اجماع: {consensus['long_pct']:.1f}% LONG | {consensus['short_pct']:.1f}% SHORT",
        f"🧮 پوشش آرای معتبر: {consensus['coverage_pct']:.0f}%",
        f"💰 قیمت مرجع: {fmt_price(risk['entry'])}",
        f"📈 تغییر ۲۴ساعته: {change_text} | گردش مالی: {fmt_money(ticker['turnover_usdt'])} USDT",
        f"🚦 وضعیت: {priority}",
        "",
        "🎯 برنامهٔ قیمتی (سیگنال، نه سفارش):",
        f"ورود مرجع: {fmt_price(risk['entry'])}",
        f"حد ضرر: {fmt_price(risk['sl'])}  ({risk['risk_pct']:.2f}% فاصله)",
        f"TP1: {fmt_price(risk['tp1'])}  |  TP2: {fmt_price(risk['tp2'])}  |  TP3: {fmt_price(risk['tp3'])}",
        "",
        f"📐 RSI: {rsi_value:.1f}" if math.isfinite(rsi_value) else "📐 RSI: ناموجود",
        f"📏 ATR(15m): {atr_pct:.2f}%" if math.isfinite(atr_pct) else "📏 ATR(15m): ناموجود",
        f"💸 Funding فعلی: {funding_text} | تغییر OI نسبت به اسکن قبل: {oi_text}",
        "",
        "🗳 آرای تحلیل:",
        *vote_lines,
        "",
        "⚠️ فقط تحلیل و اطلاع‌رسانی؛ هیچ سفارشی ثبت نمی‌شود. اجماع، احتمال قطعی برد نیست.",
    ])


def test_api(client: KcexClient) -> None:
    contracts = client.get_contracts()
    tickers = client.get_tickers()
    print(f"API base: {client.last_base}")
    print(f"Contracts: {len(contracts)} | Tickers: {len(tickers)}")
    contract_symbols = {str(c.get("symbol", "")).upper() for c in contracts}
    btc_symbol = "BTC_USDT" if "BTC_USDT" in contract_symbols else next(
        (s for s in contract_symbols if s.replace("_", "") == "BTCUSDT"), None
    )
    if not btc_symbol:
        raise KcexAPIError("BTC_USDT not found in the futures contract list")
    candles = client.get_klines(btc_symbol, "Min15", 100)
    print(f"BTC 15m completed candles: {len(candles)}")
    print(f"Latest closed BTC candle: {candles[-1]}")
    print("Public market-data test passed. No trading endpoint was called.")


def run_scan(client: KcexClient) -> tuple[int, int, int]:
    state = load_state()
    contracts_raw = client.get_contracts()
    ticker_raw = client.get_tickers()
    contracts = eligible_contracts(contracts_raw)
    tickers_by_symbol = {}
    for raw in ticker_raw:
        normalized = normalize_ticker(raw)
        if normalized:
            tickers_by_symbol[normalized["symbol"]] = normalized

    candidates = []
    for symbol, contract in contracts.items():
        ticker = tickers_by_symbol.get(symbol)
        if not ticker:
            continue
        turnover = ticker["turnover_usdt"]
        change = ticker["change_pct"]
        if turnover < config.MIN_24H_TURNOVER_USDT:
            continue
        if change is None:
            continue
        extreme = change >= config.LONG_EXTREME_CHANGE_PCT or change <= config.SHORT_EXTREME_CHANGE_PCT
        priority = 2 if extreme else 1
        candidates.append((priority, turnover, symbol, ticker, contract))

    # Unusually large movers are analyzed first; other allowlisted high-volume
    # assets remain eligible so not every opportunity is discarded.
    candidates.sort(key=lambda item: (item[0], item[1]), reverse=True)
    print(
        f"Contracts={len(contracts)} | tickers={len(tickers_by_symbol)} | "
        f"eligible after allowlist + >=${config.MIN_24H_TURNOVER_USDT:,.0f} turnover: {len(candidates)}"
    )

    signal_count = 0
    analyzed_count = 0
    errors = 0
    messages: list[tuple[str, str, str]] = []

    for priority_score, _turnover, symbol, ticker, contract in candidates:
        if len(messages) >= config.MAX_SIGNALS_PER_SCAN:
            break
        try:
            candles_5m = client.get_klines(symbol, "Min5", config.KLINE_LIMIT)
            time.sleep(config.REQUEST_DELAY_SECONDS)
            candles_15m = client.get_klines(symbol, "Min15", config.KLINE_LIMIT)
            time.sleep(config.REQUEST_DELAY_SECONDS)
            candles_1h = client.get_klines(symbol, "Min60", config.KLINE_LIMIT)
            analyzed_count += 1

            oi_change = get_oi_change(state, symbol, ticker.get("open_interest"))
            votes, metrics = build_votes(
                candles_5m, candles_15m, candles_1h, ticker, oi_change
            )
            consensus = calculate_consensus(votes)
            direction = consensus["direction"]
            score = consensus["long_pct"] if direction == LONG else consensus["short_pct"]

            if consensus["coverage_pct"] < config.MIN_VOTE_COVERAGE_PCT:
                continue
            if direction not in (LONG, SHORT) or score < config.MIN_CONSENSUS_PCT:
                continue

            # Exclude abnormal 15m volatility where a conventional stop can be
            # meaningless; user can tune this limit in config.py.
            atr_pct = metrics.get("atr_pct", float("nan"))
            if not math.isfinite(atr_pct) or atr_pct <= 0 or atr_pct > 12.0:
                continue
            entry = metrics["entry_reference"]
            risk = make_risk_levels(
                direction, entry, metrics["atr"],
                metrics["recent_support"], metrics["recent_resistance"],
            )
            if not risk or risk["risk_pct"] > 15.0:
                continue
            if signal_is_on_cooldown(state, symbol, direction):
                continue

            extreme = (
                ticker["change_pct"] >= config.LONG_EXTREME_CHANGE_PCT
                or ticker["change_pct"] <= config.SHORT_EXTREME_CHANGE_PCT
            )
            priority = "🔥 حرکت ۲۴ساعتهٔ بسیار شدید" if extreme else "ارز معتبر با حجم مناسب"
            message = build_signal_message(
                symbol, ticker, consensus, votes, metrics, risk,
                contract, oi_change, priority,
            )
            messages.append((symbol, direction, message))
            mark_signal_sent(state, symbol, direction)
            print(f"SIGNAL {symbol} {direction} {score:.1f}%")
        except Exception as exc:
            errors += 1
            print(f"SKIP {symbol}: {type(exc).__name__}: {exc}")
        finally:
            time.sleep(config.REQUEST_DELAY_SECONDS)

    # Persist OI snapshots and cooldowns even when this scan produces no alert.
    save_state(state)

    for symbol, direction, message in messages:
        send_message(message)
        signal_count += 1
        print(f"Telegram alert sent: {symbol} {direction}")
        time.sleep(0.35)

    print(
        f"Scan complete | analyzed={analyzed_count} | signals={signal_count} | errors={errors}"
    )
    return analyzed_count, signal_count, errors


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--test-api", action="store_true", help="test public contracts, tickers and BTC 15m candles")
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
