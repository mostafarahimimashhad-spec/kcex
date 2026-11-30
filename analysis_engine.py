"""Technical indicators, directional votes, consensus and risk levels."""

from __future__ import annotations

import math
from typing import Any

import config

LONG = "LONG"
SHORT = "SHORT"
NEUTRAL = "NEUTRAL"


def sma(values: list[float], period: int) -> float | None:
    if len(values) < period:
        return None
    return sum(values[-period:]) / period


def ema_series(values: list[float], period: int) -> list[float]:
    if len(values) < period:
        return []
    alpha = 2.0 / (period + 1.0)
    current = sum(values[:period]) / period
    out = [current]
    for value in values[period:]:
        current = alpha * value + (1 - alpha) * current
        out.append(current)
    return out


def ema(values: list[float], period: int) -> float | None:
    result = ema_series(values, period)
    return result[-1] if result else None


def rsi(values: list[float], period: int = 14) -> float | None:
    if len(values) < period + 1:
        return None
    gains = []
    losses = []
    for a, b in zip(values[-period-1:-1], values[-period:]):
        delta = b - a
        gains.append(max(delta, 0.0))
        losses.append(max(-delta, 0.0))
    avg_gain = sum(gains) / period
    avg_loss = sum(losses) / period
    if avg_loss == 0:
        return 100.0 if avg_gain > 0 else 50.0
    rs = avg_gain / avg_loss
    return 100.0 - 100.0 / (1.0 + rs)


def macd(values: list[float]) -> tuple[float, float] | None:
    fast = ema_series(values, 12)
    slow = ema_series(values, 26)
    if not fast or not slow:
        return None
    # Align the tail of the two EMA series.
    offset = len(fast) - len(slow)
    line = [fast[offset + i] - slow[i] for i in range(len(slow))]
    signal = ema(line, 9)
    if signal is None:
        return None
    return line[-1], signal


def bollinger(values: list[float], period: int = 20, mult: float = 2.0):
    if len(values) < period:
        return None
    window = values[-period:]
    mean = sum(window) / period
    variance = sum((x - mean) ** 2 for x in window) / period
    sd = math.sqrt(variance)
    return mean - mult * sd, mean, mean + mult * sd


def atr(candles: list[dict[str, float]], period: int = 14) -> float | None:
    if len(candles) < period + 1:
        return None
    true_ranges = []
    for i in range(1, len(candles)):
        current = candles[i]
        previous_close = candles[i - 1]["close"]
        true_ranges.append(max(
            current["high"] - current["low"],
            abs(current["high"] - previous_close),
            abs(current["low"] - previous_close),
        ))
    return sum(true_ranges[-period:]) / period


def vwap(candles: list[dict[str, float]], period: int = 48) -> float | None:
    sample = candles[-period:]
    denominator = sum(max(c["volume"], 0.0) for c in sample)
    if denominator <= 0:
        return None
    numerator = sum(
        ((c["high"] + c["low"] + c["close"]) / 3.0) * max(c["volume"], 0.0)
        for c in sample
    )
    return numerator / denominator


def _trend_vote(candles: list[dict[str, float]]) -> str | None:
    closes = [c["close"] for c in candles]
    fast = ema(closes, 20)
    slow = ema(closes, 50)
    if fast is None or slow is None:
        return None
    if closes[-1] > fast > slow:
        return LONG
    if closes[-1] < fast < slow:
        return SHORT
    return NEUTRAL


def _pivot_points(values: list[float], left: int = 2, right: int = 2, want_high: bool = True):
    points = []
    for i in range(left, len(values) - right):
        window = values[i-left:i+right+1]
        value = values[i]
        if want_high and value == max(window):
            points.append((i, value))
        if not want_high and value == min(window):
            points.append((i, value))
    return points


def _last_candle_vote(candles: list[dict[str, float]]) -> str | None:
    if len(candles) < 3:
        return None
    a, b = candles[-2], candles[-1]
    bullish_engulf = (
        a["close"] < a["open"] and b["close"] > b["open"]
        and b["open"] <= a["close"] and b["close"] >= a["open"]
    )
    bearish_engulf = (
        a["close"] > a["open"] and b["close"] < b["open"]
        and b["open"] >= a["close"] and b["close"] <= a["open"]
    )
    body = abs(b["close"] - b["open"])
    lower_wick = min(b["open"], b["close"]) - b["low"]
    upper_wick = b["high"] - max(b["open"], b["close"])
    if bullish_engulf or (lower_wick > max(body * 2.0, b["close"] * 0.001) and b["close"] > b["open"]):
        return LONG
    if bearish_engulf or (upper_wick > max(body * 2.0, b["close"] * 0.001) and b["close"] < b["open"]):
        return SHORT
    return NEUTRAL


def _divergence_vote(candles: list[dict[str, float]], rsi_values: list[float]) -> str | None:
    if len(candles) < 45 or len(rsi_values) < 30:
        return None
    highs = [c["high"] for c in candles]
    lows = [c["low"] for c in candles]
    p_highs = _pivot_points(highs, want_high=True)[-2:]
    p_lows = _pivot_points(lows, want_high=False)[-2:]
    # RSI is aligned approximately to close series; compute it at two recent pivots.
    def rsi_at(index: int) -> float | None:
        start = max(0, index - 15)
        return rsi([c["close"] for c in candles[start:index+1]], 14)
    if len(p_lows) == 2:
        (i1, low1), (i2, low2) = p_lows
        r1, r2 = rsi_at(i1), rsi_at(i2)
        if r1 is not None and r2 is not None and low2 < low1 and r2 > r1 + 3:
            return LONG
    if len(p_highs) == 2:
        (i1, high1), (i2, high2) = p_highs
        r1, r2 = rsi_at(i1), rsi_at(i2)
        if r1 is not None and r2 is not None and high2 > high1 and r2 < r1 - 3:
            return SHORT
    return NEUTRAL


def build_votes(
    candles_5m: list[dict[str, float]],
    candles_15m: list[dict[str, float]],
    candles_1h: list[dict[str, float]],
    ticker: dict[str, Any],
    oi_change_pct: float | None,
) -> tuple[dict[str, str | None], dict[str, float]]:
    closes = [c["close"] for c in candles_15m]
    highs = [c["high"] for c in candles_15m]
    lows = [c["low"] for c in candles_15m]
    volumes = [c["volume"] for c in candles_15m]
    close = closes[-1]
    current_atr = atr(candles_15m)
    current_rsi = rsi(closes)
    macd_values = macd(closes)
    bb = bollinger(closes)
    current_vwap = vwap(candles_15m)

    votes: dict[str, str | None] = {}

    # Swing highs/lows: vote only near the recent range edge or on a break.
    range_high = max(highs[-30:-1])
    range_low = min(lows[-30:-1])
    if close > range_high:
        votes["swing_levels"] = LONG
    elif close < range_low:
        votes["swing_levels"] = SHORT
    elif close <= range_low * 1.012:
        votes["swing_levels"] = LONG
    elif close >= range_high * 0.988:
        votes["swing_levels"] = SHORT
    else:
        votes["swing_levels"] = NEUTRAL

    # Support/resistance from recent pivot clusters, using a 1% proximity band.
    pivot_highs = _pivot_points(highs[-80:], want_high=True)
    pivot_lows = _pivot_points(lows[-80:], want_high=False)
    resistance = min((p[1] for p in pivot_highs if p[1] >= close), default=range_high)
    support = max((p[1] for p in pivot_lows if p[1] <= close), default=range_low)
    if support > 0 and (close - support) / close <= 0.01:
        votes["support_resistance"] = LONG
    elif resistance > 0 and (resistance - close) / close <= 0.01:
        votes["support_resistance"] = SHORT
    else:
        votes["support_resistance"] = NEUTRAL

    votes["rsi"] = None if current_rsi is None else (
        LONG if 52 <= current_rsi <= 72 else
        SHORT if 28 <= current_rsi <= 48 else
        NEUTRAL
    )

    votes["macd"] = None if macd_values is None else (
        LONG if macd_values[0] > macd_values[1] and macd_values[0] > 0 else
        SHORT if macd_values[0] < macd_values[1] and macd_values[0] < 0 else
        NEUTRAL
    )

    e20, e50 = ema(closes, 20), ema(closes, 50)
    votes["ema"] = None if e20 is None or e50 is None else (
        LONG if close > e20 > e50 else SHORT if close < e20 < e50 else NEUTRAL
    )

    if bb is None:
        votes["bollinger"] = None
    elif close > bb[2] and close > e20:
        votes["bollinger"] = LONG
    elif close < bb[0] and close < e20:
        votes["bollinger"] = SHORT
    elif close <= bb[0] * 1.01:
        votes["bollinger"] = LONG
    elif close >= bb[2] * 0.99:
        votes["bollinger"] = SHORT
    else:
        votes["bollinger"] = NEUTRAL

    vol_avg = sma(volumes[:-1], 20)
    last = candles_15m[-1]
    if vol_avg is None or vol_avg <= 0:
        votes["volume"] = None
    elif last["volume"] >= vol_avg * 1.25:
        votes["volume"] = LONG if last["close"] > last["open"] else SHORT if last["close"] < last["open"] else NEUTRAL
    else:
        votes["volume"] = NEUTRAL

    prev_high = max(highs[-21:-1])
    prev_low = min(lows[-21:-1])
    votes["market_structure"] = LONG if close > prev_high else SHORT if close < prev_low else (
        LONG if e20 and e50 and e20 > e50 and close > e20 else
        SHORT if e20 and e50 and e20 < e50 and close < e20 else NEUTRAL
    )

    tf_votes = [_trend_vote(candles_5m), _trend_vote(candles_15m), _trend_vote(candles_1h)]
    valid_tf = [v for v in tf_votes if v in (LONG, SHORT)]
    if not valid_tf:
        votes["multi_timeframe"] = NEUTRAL
    elif valid_tf.count(LONG) >= 2:
        votes["multi_timeframe"] = LONG
    elif valid_tf.count(SHORT) >= 2:
        votes["multi_timeframe"] = SHORT
    else:
        votes["multi_timeframe"] = NEUTRAL

    rsi_hist = [rsi(closes[:i+1]) for i in range(30, len(closes))]
    votes["divergence"] = _divergence_vote(candles_15m, [x for x in rsi_hist if x is not None])
    votes["candlestick"] = _last_candle_vote(candles_15m)

    funding = ticker.get("funding_rate")
    if funding is None:
        votes["funding"] = None
    elif funding >= 0.0003:
        votes["funding"] = SHORT  # crowded longs: contrarian warning
    elif funding <= -0.0003:
        votes["funding"] = LONG  # crowded shorts: contrarian warning
    else:
        votes["funding"] = NEUTRAL

    if oi_change_pct is None:
        votes["open_interest"] = None
    elif oi_change_pct >= 2.0:
        votes["open_interest"] = LONG if closes[-1] > closes[-2] else SHORT if closes[-1] < closes[-2] else NEUTRAL
    elif oi_change_pct <= -2.0:
        votes["open_interest"] = SHORT if closes[-1] > closes[-2] else LONG if closes[-1] < closes[-2] else NEUTRAL
    else:
        votes["open_interest"] = NEUTRAL

    votes["vwap"] = None if current_vwap is None else LONG if close > current_vwap else SHORT if close < current_vwap else NEUTRAL

    if len(closes) < 6 or closes[-6] == 0:
        votes["momentum"] = None
    else:
        roc = (close / closes[-6] - 1) * 100
        votes["momentum"] = LONG if roc >= 0.5 else SHORT if roc <= -0.5 else NEUTRAL

    metrics = {
        "rsi": current_rsi if current_rsi is not None else float("nan"),
        "atr": current_atr if current_atr is not None else float("nan"),
        "atr_pct": (current_atr / close * 100) if current_atr is not None and close > 0 else float("nan"),
        "vwap": current_vwap if current_vwap is not None else float("nan"),
        "entry_reference": close,
        "recent_support": support,
        "recent_resistance": resistance,
    }
    return votes, metrics


def calculate_consensus(votes: dict[str, str | None]) -> dict[str, float | str]:
    valid_weight = 0.0
    long_weight = 0.0
    short_weight = 0.0
    neutral_weight = 0.0
    for name, weight in config.VOTE_WEIGHTS.items():
        vote = votes.get(name)
        if vote is None:
            continue
        valid_weight += weight
        if vote == LONG:
            long_weight += weight
        elif vote == SHORT:
            short_weight += weight
        else:
            neutral_weight += weight

    if valid_weight <= 0:
        return {
            "direction": NEUTRAL, "long_pct": 0.0, "short_pct": 0.0,
            "coverage_pct": 0.0, "valid_weight": 0.0,
            "long_weight": 0.0, "short_weight": 0.0,
        }

    long_pct = long_weight / valid_weight * 100.0
    short_pct = short_weight / valid_weight * 100.0
    coverage = valid_weight  # configured weights total 100
    direction = LONG if long_pct > short_pct else SHORT if short_pct > long_pct else NEUTRAL
    return {
        "direction": direction,
        "long_pct": long_pct,
        "short_pct": short_pct,
        "coverage_pct": coverage,
        "valid_weight": valid_weight,
        "long_weight": long_weight,
        "short_weight": short_weight,
        "neutral_weight": neutral_weight,
    }


def make_risk_levels(direction: str, entry: float, atr_value: float,
                     support: float, resistance: float) -> dict[str, float] | None:
    if entry <= 0 or atr_value <= 0:
        return None
    min_distance = max(entry * 0.0035, atr_value * 1.5)
    if direction == LONG:
        swing_sl = support - atr_value * 0.25 if 0 < support < entry else entry - min_distance
        stop = min(entry - min_distance, swing_sl)
        risk = entry - stop
        if risk <= 0:
            return None
        return {"entry": entry, "sl": stop, "tp1": entry + risk,
                "tp2": entry + 1.8 * risk, "tp3": entry + 2.6 * risk,
                "risk_pct": risk / entry * 100.0}
    if direction == SHORT:
        swing_sl = resistance + atr_value * 0.25 if resistance > entry else entry + min_distance
        stop = max(entry + min_distance, swing_sl)
        risk = stop - entry
        if risk <= 0:
            return None
        return {"entry": entry, "sl": stop, "tp1": entry - risk,
                "tp2": entry - 1.8 * risk, "tp3": entry - 2.6 * risk,
                "risk_pct": risk / entry * 100.0}
    return None
