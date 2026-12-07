"""Historical replay (backtest) of the live decision pipeline.

It walks through the last N days of KCEX candles, calls the very same
`pipeline.evaluate_symbol` the live bot uses, applies the same loss-protection
rules, and then replays each signal on the following 5m candles (stop wins if
both levels are inside one candle). Fees and slippage are subtracted.

Limits of this test (be honest when reading the result):
  * order-book / trade-flow / open-interest data does not exist historically,
    so the engine runs without those families (it renormalises missing data);
  * news/social intelligence is not replayed;
  * spread is unknown, only fee + slippage are charged;
  * the universe is today's most liquid contracts (mild survivorship bias).

Usage:
  python backtest.py --days 60 --symbols 15 --step-min 30
  python backtest.py --synthetic            # offline self-test with fake data
Environment variables of config.py (MIN_QUALITY_SCORE, TARGET_RR, ...) apply,
so different settings can be compared by running the script several times.
"""
from __future__ import annotations

import argparse
import bisect
import csv
import json
import math
import os
import random
import sys
import time
from collections import defaultdict
from typing import Any

import config
from analysis_engine import LONG, SHORT
from market_intelligence import build_market_context
from pipeline import evaluate_symbol

STEP_5M = 300
WARMUP_DAYS = 12  # 220 hourly candles are needed by the engine


# --------------------------------------------------------------------------
# Candle helpers
# --------------------------------------------------------------------------
def aggregate(c5: list[dict[str, float]], size: int) -> list[dict[str, float]]:
    """Build complete `size`-second candles from 5m candles."""
    buckets: dict[int, list[dict[str, float]]] = defaultdict(list)
    for c in c5:
        buckets[int(c["time"] // size) * size].append(c)
    need = size // STEP_5M
    out: list[dict[str, float]] = []
    for b in sorted(buckets):
        rows = buckets[b]
        if len(rows) < need:
            continue
        rows.sort(key=lambda r: r["time"])
        out.append({
            "time": float(b), "open": rows[0]["open"],
            "high": max(r["high"] for r in rows), "low": min(r["low"] for r in rows),
            "close": rows[-1]["close"], "volume": sum(r["volume"] for r in rows),
        })
    return out


class SymbolData:
    def __init__(self, symbol: str, c5: list[dict[str, float]], turnover: float):
        self.symbol = symbol
        self.turnover = turnover
        self.c5 = sorted(c5, key=lambda r: r["time"])
        self.t5 = [c["time"] for c in self.c5]
        self.c15 = aggregate(self.c5, 900)
        self.t15 = [c["time"] for c in self.c15]
        self.c1h = aggregate(self.c5, 3600)
        self.t1h = [c["time"] for c in self.c1h]

    def window(self, now: float, limit: int):
        i5 = bisect.bisect_right(self.t5, now - 300)
        i15 = bisect.bisect_right(self.t15, now - 900)
        i1h = bisect.bisect_right(self.t1h, now - 3600)
        return (
            i5,
            self.c5[max(0, i5 - limit):i5],
            self.c15[max(0, i15 - limit):i15],
            self.c1h[max(0, i1h - limit):i1h],
        )

    def change_pct(self, i5: int) -> float | None:
        if i5 < 290:
            return None
        base = self.c5[i5 - 1 - 288]["close"]
        return (self.c5[i5 - 1]["close"] / base - 1.0) * 100.0 if base > 0 else None


# --------------------------------------------------------------------------
# Data loading
# --------------------------------------------------------------------------
def load_live_universe(count: int, days: int, cache: str | None):
    from bot import eligible_contracts
    from kcex_client import KcexClient, normalize_ticker

    client = KcexClient()
    contracts, _ = eligible_contracts(client.get_contracts())
    tickers: dict[str, dict[str, Any]] = {}
    for raw in client.get_tickers():
        t = normalize_ticker(raw)
        if t:
            tickers[t["symbol"]] = t
    ranked = sorted(
        (s for s in contracts if (tickers.get(s) or {}).get("turnover_usdt")),
        key=lambda s: float(tickers[s]["turnover_usdt"]), reverse=True,
    )
    chosen = [s for s in ranked if float(tickers[s]["turnover_usdt"]) >= config.MIN_24H_TURNOVER_USDT][:count]
    for must in ("BTCUSDT", "ETHUSDT"):
        if must in contracts and must not in chosen:
            chosen.append(must)
    end = int(time.time()) // STEP_5M * STEP_5M
    start = end - (days + WARMUP_DAYS) * 86400
    data: dict[str, SymbolData] = {}
    cached: dict[str, list] = {}
    if cache and os.path.isfile(cache):
        with open(cache, "r", encoding="utf-8") as handle:
            cached = json.load(handle)
    for n, symbol in enumerate(chosen, 1):
        if symbol in cached:
            rows = cached[symbol]
        else:
            print(f"DOWNLOAD {n}/{len(chosen)} | {symbol}", flush=True)
            try:
                rows = client.get_klines_range(str(contracts[symbol]["_api_symbol"]), "Min5", start, end)
            except Exception as exc:  # keep going with the other symbols
                print(f"  skipped {symbol}: {type(exc).__name__}: {str(exc)[:120]}")
                continue
            cached[symbol] = rows
        if len(rows) > 3000:
            data[symbol] = SymbolData(symbol, rows, float(tickers[symbol]["turnover_usdt"]))
    if cache:
        with open(cache, "w", encoding="utf-8") as handle:
            json.dump(cached, handle)
    return data


def synthetic_universe(days: int, count: int = 6):
    rng = random.Random(7)
    end = 1_800_000_000 // STEP_5M * STEP_5M
    start = end - (days + WARMUP_DAYS) * 86400
    data = {}
    names = ["BTCUSDT", "ETHUSDT", "SOLUSDT", "XRPUSDT", "DOGEUSDT", "ADAUSDT", "LINKUSDT"][:count]
    for name in names:
        price, drift, rows = 100.0 * rng.uniform(0.5, 5), 0.0, []
        for t in range(start, end, STEP_5M):
            if rng.random() < 0.004:
                drift = rng.uniform(-0.0006, 0.0006)
            ret = drift + rng.gauss(0, 0.0015)
            o = price
            price = max(0.01, price * (1 + ret))
            hi = max(o, price) * (1 + abs(rng.gauss(0, 0.0007)))
            lo = min(o, price) * (1 - abs(rng.gauss(0, 0.0007)))
            vol = 1000 * rng.uniform(0.5, 1.5) * (3 if rng.random() < 0.03 else 1)
            rows.append({"time": float(t), "open": o, "high": hi, "low": lo, "close": price, "volume": vol})
        data[name] = SymbolData(name, rows, 50_000_000.0)
    return data


# --------------------------------------------------------------------------
# Trade simulation
# --------------------------------------------------------------------------
def simulate(sd: SymbolData, i5: int, direction: str, sl: float, tp: float):
    """Replay candles after the signal. Returns (result, exit_price, close_time) or None."""
    max_bars = int(config.TRACK_MAX_HOURS * 12)
    last = min(len(sd.c5), i5 + max_bars)
    for k in range(i5, last):
        c = sd.c5[k]
        if direction == LONG:
            stop_hit, tp_hit = c["low"] <= sl, c["high"] >= tp
        else:
            stop_hit, tp_hit = c["high"] >= sl, c["low"] <= tp
        if stop_hit:  # stop wins when both are inside one candle
            return "SL", sl, c["time"] + STEP_5M
        if tp_hit:
            return "TP", tp, c["time"] + STEP_5M
    if i5 + max_bars <= len(sd.c5) and last > i5:
        c = sd.c5[last - 1]
        return "TIMEOUT", c["close"], c["time"] + STEP_5M
    return None  # data ended before the trade resolved


def run(data: dict[str, SymbolData], days: int, step_min: int, verbose: bool = True):
    all_end = min(sd.t5[-1] for sd in data.values()) + STEP_5M
    start_t = all_end - days * 86400
    step = step_min * 60
    t = math.ceil(start_t / step) * step
    trades: list[dict[str, Any]] = []
    cooldown: dict[tuple[str, str], float] = {}
    sl_lock: dict[str, float] = {}
    pause_until = 0.0
    streak_reset_at = 0.0
    rejects: dict[str, int] = defaultdict(int)
    errors = scans = 0
    cost_pct = 2.0 * config.TAKER_FEE_PCT + config.ASSUMED_SLIPPAGE_PCT
    started = time.time()

    while t <= all_end - 3600:
        scans += 1
        if verbose and scans % 100 == 0:
            print(f"  scan {scans} | {time.strftime('%Y-%m-%d', time.gmtime(t))} | trades={len(trades)} | {time.time() - started:.0f}s", flush=True)
        closed = sorted((x for x in trades if x["close_time"] <= t and x["close_time"] > streak_reset_at),
                        key=lambda x: x["close_time"])
        streak = 0
        for x in reversed(closed):
            if x["result"] == "SL":
                streak += 1
            else:
                break
        if streak >= config.LOSS_STREAK_PAUSE_COUNT and closed:
            pause_until = closed[-1]["close_time"] + config.LOSS_STREAK_PAUSE_MINUTES * 60
            streak_reset_at = pause_until
        if t < pause_until:
            t += step
            continue

        views = {}
        tickers = {}
        for sym, sd in data.items():
            i5, w5, w15, w1h = sd.window(t, config.KLINE_LIMIT)
            if len(w5) < 120 or len(w15) < 60 or len(w1h) < 60:
                continue
            views[sym] = (i5, w5, w15, w1h)
            tickers[sym] = {
                "symbol": sym, "last_price": w5[-1]["close"], "change_pct": sd.change_pct(i5),
                "turnover_usdt": sd.turnover, "bid": None, "ask": None, "funding_rate": None,
            }
        if not views:
            t += step
            continue

        btc = views.get("BTCUSDT")
        block_long = block_short = False
        btc_1h = btc[3] if btc else None
        if btc and config.BTC_FILTER_ENABLED and len(btc[2]) >= 5:
            chg = (btc[2][-1]["close"] / btc[2][-5]["close"] - 1.0) * 100.0
            block_long, block_short = chg <= -config.BTC_FILTER_MOVE_PCT, chg >= config.BTC_FILTER_MOVE_PCT
        eth = views.get("ETHUSDT")
        try:
            context = build_market_context(btc_1h, eth[3] if eth else None, tickers, 0.0)
        except Exception:
            context = {}

        open_now = [x for x in trades if x["close_time"] > t]
        candidates = []
        for sym, (i5, w5, w15, w1h) in views.items():
            def precheck(direction: str, sym=sym) -> str | None:
                if sl_lock.get(sym, 0.0) > t:
                    return "sl_locked"
                if any(x["symbol"] == sym for x in open_now) or cooldown.get((sym, direction), 0.0) > t:
                    return "cooldown_suppressed"
                return None
            try:
                cand, reject, _detail = evaluate_symbol(
                    sym, tickers[sym], w5, w15, w1h, {}, None,
                    block_long=block_long, block_short=block_short, precheck=precheck,
                    btc_c1h=btc_1h, market_context=context, symbol_intel=None,
                )
            except Exception:
                errors += 1
                continue
            if cand is None:
                rejects[str(reject)] += 1
                continue
            cand["_i5"] = i5
            candidates.append(cand)

        candidates.sort(key=lambda c: (float(c.get("quality_score", 0.0)),
                                       float(c["master_vote"].get("consensus_pct", 0.0))), reverse=True)
        sent = 0
        by_dir = {LONG: sum(1 for x in open_now if x["direction"] == LONG),
                  SHORT: sum(1 for x in open_now if x["direction"] == SHORT)}
        for cand in candidates:
            if sent >= config.MAX_SIGNALS_PER_SCAN:
                break
            d = cand["direction"]
            if by_dir.get(d, 0) >= config.MAX_OPEN_SAME_DIRECTION:
                rejects["corr_capped"] += 1
                continue
            risk = cand["risk"]
            sd = data[cand["symbol"]]
            outcome = simulate(sd, cand["_i5"], d, float(risk["sl"]), float(risk["tp1"]))
            by_dir[d] = by_dir.get(d, 0) + 1
            sent += 1
            cooldown[(cand["symbol"], d)] = t + config.SIGNAL_COOLDOWN_MINUTES * 60
            if outcome is None:
                continue
            result, exit_price, close_time = outcome
            entry, sl = float(risk["entry"]), float(risk["sl"])
            risk_dist = abs(entry - sl)
            sign = 1.0 if d == LONG else -1.0
            gross_r = sign * (exit_price - entry) / risk_dist if risk_dist > 0 else 0.0
            cost_r = cost_pct / float(risk["risk_pct"]) if float(risk["risk_pct"]) > 0 else 0.0
            if result == "SL":
                sl_lock[cand["symbol"]] = close_time + config.SYMBOL_SL_LOCK_HOURS * 3600
            trades.append({
                "time_utc": time.strftime("%Y-%m-%d %H:%M", time.gmtime(t)), "ts": t,
                "symbol": cand["symbol"], "direction": d, "entry": entry, "sl": sl,
                "tp": float(risk["tp1"]), "risk_pct": round(float(risk["risk_pct"]), 3),
                "quality": round(float(cand.get("quality_score", 0.0)), 1),
                "votes_pct": round(float(cand["master_vote"].get("consensus_pct", 0.0)), 1),
                "triggers": "|".join(cand.get("triggers") or []),
                "result": result, "gross_r": round(gross_r, 3), "cost_r": round(cost_r, 3),
                "r_net": round(gross_r - cost_r, 3), "close_time": close_time,
            })
        t += step
    return trades, dict(rejects), errors, scans


# --------------------------------------------------------------------------
# Reporting
# --------------------------------------------------------------------------
def summarize(trades: list[dict[str, Any]], title: str) -> list[str]:
    n = len(trades)
    if n == 0:
        return [f"{title}: no trades"]
    wins = sum(1 for x in trades if x["result"] == "TP")
    losses = sum(1 for x in trades if x["result"] == "SL")
    timeouts = n - wins - losses
    rs = [x["r_net"] for x in trades]
    gross_win = sum(r for r in rs if r > 0)
    gross_loss = -sum(r for r in rs if r < 0)
    pf = gross_win / gross_loss if gross_loss > 0 else float("inf")
    equity = peak = max_dd = 0.0
    for x in sorted(trades, key=lambda x: x["close_time"]):
        equity += x["r_net"]
        peak = max(peak, equity)
        max_dd = max(max_dd, peak - equity)
    avg_cost = sum(x["cost_r"] for x in trades) / n
    breakeven = (1.0 + avg_cost) / (config.TARGET_RR + 1.0) * 100.0
    return [
        f"{title}: trades={n} TP={wins} SL={losses} timeout={timeouts} "
        f"win_rate={wins / n * 100:.1f}% (break-even ≈ {breakeven:.1f}%)",
        f"   avg_R_net={sum(rs) / n:+.3f} total_R={sum(rs):+.1f} profit_factor={pf:.2f} max_drawdown={max_dd:.1f}R",
    ]


def group_report(trades: list[dict[str, Any]], key, title: str, top: int = 8) -> list[str]:
    groups: dict[str, list[float]] = defaultdict(list)
    for x in trades:
        for k in key(x):
            groups[k].append(x["r_net"])
    lines = [title]
    for k, v in sorted(groups.items(), key=lambda kv: -len(kv[1]))[:top]:
        lines.append(f"   {k:<24} n={len(v):<4} avg_R={sum(v) / len(v):+.3f} total_R={sum(v):+.1f}")
    return lines


def report(trades, rejects, errors, scans, days: int) -> str:
    lines = [f"BACKTEST | {days} days | scans={scans} | engine_errors={errors}",
             f"settings: RR={config.TARGET_RR} min_quality={config.MIN_QUALITY_SCORE} "
             f"early_min_triggers={config.EARLY_MIN_TRIGGERS} early_min_volume={config.EARLY_MIN_VOLUME_RATIO} "
             f"min_stop_atr={config.MIN_STOP_ATR_MULT}", ""]
    lines += summarize(trades, "ALL")
    if trades:
        ordered = sorted(trades, key=lambda x: x["ts"])
        cut = int(len(ordered) * (1.0 - config.OOS_FRACTION))
        lines += summarize(ordered[:cut], "FIRST PART (in-sample)")
        lines += summarize(ordered[cut:], "LAST PART (out-of-sample)")
        lines.append("")
        lines += group_report(trades, lambda x: [x["direction"]], "By direction:")
        lines += group_report(trades, lambda x: x["triggers"].split("|") if x["triggers"] else ["-"], "By trigger:")
        lines += group_report(trades, lambda x: [x["symbol"]], "By symbol:")
        lines += group_report(trades, lambda x: [f"quality {int(x['quality'] // 5 * 5)}+"], "By quality bucket:")
    lines.append("")
    lines.append("Top reject reasons: " + ", ".join(f"{k}={v}" for k, v in sorted(rejects.items(), key=lambda kv: -kv[1])[:8]))
    n = len(trades)
    lines.append("")
    if n < 30:
        lines.append("VERDICT: sample too small (<30 trades) - loosen filters or lengthen the period before judging.")
    else:
        avg = sum(x["r_net"] for x in trades) / n
        lines.append("VERDICT: " + ("positive expectancy after costs - still validate with a live forward test."
                                    if avg > 0 else "negative expectancy after costs - do NOT trade these settings."))
    return "\n".join(lines)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--days", type=int, default=60)
    parser.add_argument("--symbols", type=int, default=15)
    parser.add_argument("--step-min", type=int, default=30, help="minutes between replayed scans")
    parser.add_argument("--cache", default="", help="json file to cache downloaded candles")
    parser.add_argument("--synthetic", action="store_true", help="offline self-test with random data")
    args = parser.parse_args()

    data = synthetic_universe(args.days) if args.synthetic else load_live_universe(args.symbols, args.days, args.cache or None)
    if not data:
        print("No data loaded.", file=sys.stderr)
        return 1
    print(f"Loaded {len(data)} symbols: {', '.join(data)}", flush=True)
    trades, rejects, errors, scans = run(data, args.days, max(5, args.step_min))
    text = report(trades, rejects, errors, scans, args.days)
    print(text)
    with open("backtest_summary.txt", "w", encoding="utf-8") as handle:
        handle.write(text + "\n")
    if trades:
        with open("backtest_trades.csv", "w", newline="", encoding="utf-8") as handle:
            writer = csv.DictWriter(handle, fieldnames=list(trades[0].keys()))
            writer.writeheader()
            writer.writerows(trades)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
