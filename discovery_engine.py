"""Independent extreme-mover opportunity radar; does not alter consensus logic."""

from __future__ import annotations

import math
from typing import Any

import config


def _closes(candles: list[dict[str, float]]) -> list[float]:
    return [float(c["close"]) for c in candles if float(c.get("close", 0)) > 0]


def _ema(values: list[float], period: int) -> float | None:
    if len(values) < period:
        return None
    alpha = 2.0 / (period + 1.0)
    value = sum(values[:period]) / period
    for item in values[period:]:
        value = alpha * item + (1.0 - alpha) * value
    return value


def _rsi(values: list[float], period: int = 14) -> float | None:
    if len(values) < period + 1:
        return None
    gains: list[float] = []
    losses: list[float] = []
    for previous, current in zip(values[-period - 1:-1], values[-period:]):
        change = current - previous
        gains.append(max(change, 0.0))
        losses.append(max(-change, 0.0))
    avg_gain = sum(gains) / period
    avg_loss = sum(losses) / period
    if avg_loss == 0:
        return 100.0 if avg_gain > 0 else 50.0
    rs = avg_gain / avg_loss
    return 100.0 - 100.0 / (1.0 + rs)


def _atr(candles: list[dict[str, float]], period: int = 14) -> float | None:
    if len(candles) < period + 1:
        return None
    ranges: list[float] = []
    for previous, current in zip(candles[-period - 1:-1], candles[-period:]):
        high = float(current["high"])
        low = float(current["low"])
        prev_close = float(previous["close"])
        ranges.append(max(high - low, abs(high - prev_close), abs(low - prev_close)))
    value = sum(ranges) / len(ranges)
    return value if value > 0 and math.isfinite(value) else None


def _midpoint(candles: list[dict[str, float]], period: int) -> float | None:
    if len(candles) < period:
        return None
    part = candles[-period:]
    return (max(float(c["high"]) for c in part) + min(float(c["low"]) for c in part)) / 2.0


def _ichimoku(candles: list[dict[str, float]]) -> dict[str, float | None]:
    tenkan = _midpoint(candles, 9)
    kijun = _midpoint(candles, 26)
    span_b = _midpoint(candles, 52)
    span_a = (tenkan + kijun) / 2.0 if tenkan is not None and kijun is not None else None
    return {"tenkan": tenkan, "kijun": kijun, "span_a": span_a, "span_b": span_b}


def _pivot_level(
    candles: list[dict[str, float]], side: str, price: float, atr_value: float
) -> tuple[float | None, int]:
    """Find the nearest pivot level and count nearby retests in recent candles."""
    sample = candles[-120:]
    if len(sample) < 12:
        return None, 0
    pivots: list[float] = []
    for i in range(2, len(sample) - 2):
        current = float(sample[i]["low"] if side == "support" else sample[i]["high"])
        neighbors = sample[i - 2:i] + sample[i + 1:i + 3]
        if side == "support":
            is_pivot = current <= min(float(c["low"]) for c in neighbors)
            if is_pivot and current < price:
                pivots.append(current)
        else:
            is_pivot = current >= max(float(c["high"]) for c in neighbors)
            if is_pivot and current > price:
                pivots.append(current)
    if not pivots:
        return None, 0

    level = max(pivots) if side == "support" else min(pivots)
    tolerance = max(atr_value * 0.35, price * 0.0015)
    touches = 0
    field = "low" if side == "support" else "high"
    for candle in sample:
        point = float(candle[field])
        if abs(point - level) <= tolerance:
            touches += 1
    return level, touches


def _macd_improving(values: list[float], direction: str) -> bool:
    if len(values) < 40:
        return False
    fast_now, slow_now = _ema(values, 12), _ema(values, 26)
    fast_old, slow_old = _ema(values[:-3], 12), _ema(values[:-3], 26)
    if None in (fast_now, slow_now, fast_old, slow_old):
        return False
    now = float(fast_now) - float(slow_now)
    old = float(fast_old) - float(slow_old)
    return now > old if direction == "LONG" else now < old


def _trend_match(candles: list[dict[str, float]], direction: str) -> bool:
    closes = _closes(candles)
    e20, e50 = _ema(closes, 20), _ema(closes, 50)
    if not closes or e20 is None or e50 is None:
        return False
    if direction == "LONG":
        return closes[-1] > e20 and e20 >= e50
    return closes[-1] < e20 and e20 <= e50


def _candle_confirmation(candles: list[dict[str, float]], direction: str) -> bool:
    if len(candles) < 3:
        return False
    current, previous = candles[-1], candles[-2]
    o, h, low, close = (float(current[k]) for k in ("open", "high", "low", "close"))
    prev_high, prev_low = float(previous["high"]), float(previous["low"])
    span = max(h - low, close * 0.000001)
    body_strength = abs(close - o) / span
    if direction == "LONG":
        return (close > o and body_strength >= 0.45) or close > prev_high
    return (close < o and body_strength >= 0.45) or close < prev_low


def _volume_expansion(candles: list[dict[str, float]]) -> bool:
    if len(candles) < 22:
        return False
    volumes = [max(0.0, float(c.get("volume", 0.0))) for c in candles]
    baseline = sum(volumes[-21:-1]) / 20.0
    return baseline > 0 and volumes[-1] >= baseline * 1.20


def _score_direction(
    direction: str,
    candles_5m: list[dict[str, float]],
    candles_15m: list[dict[str, float]],
    candles_1h: list[dict[str, float]],
) -> dict[str, Any] | None:
    closes_5m, closes_15m = _closes(candles_5m), _closes(candles_15m)
    if len(closes_5m) < 60 or len(closes_15m) < 60 or len(candles_1h) < 60:
        return None
    price = closes_15m[-1]
    atr_value = _atr(candles_15m)
    if atr_value is None or price <= 0:
        return None

    level_side = "support" if direction == "LONG" else "resistance"
    level, touches = _pivot_level(candles_15m, level_side, price, atr_value)
    if level is None:
        return None
    distance_atr = abs(price - level) / atr_value
    if distance_atr > 1.60:
        return None

    # 25 points for a close reaction area, plus 10 for repeated retests.
    structure_score = 25.0 if distance_atr <= 0.45 else 20.0 if distance_atr <= 0.85 else 14.0 if distance_atr <= 1.2 else 8.0
    structure_score += min(10.0, max(0, touches - 1) * 3.0)

    trend_15m = _trend_match(candles_15m, direction)
    trend_1h = _trend_match(candles_1h, direction)
    trend_score = (10.0 if trend_15m else 0.0) + (10.0 if trend_1h else 0.0)

    ichi = _ichimoku(candles_15m)
    tenkan, kijun = ichi["tenkan"], ichi["kijun"]
    span_a, span_b = ichi["span_a"], ichi["span_b"]
    ichi_score = 0.0
    if tenkan is not None and kijun is not None:
        if (tenkan >= kijun) == (direction == "LONG"):
            ichi_score += 6.0
        if (price >= kijun) == (direction == "LONG"):
            ichi_score += 5.0
    if span_a is not None and span_b is not None:
        cloud_top, cloud_bottom = max(span_a, span_b), min(span_a, span_b)
        if (price >= cloud_top) == (direction == "LONG") and direction == "LONG":
            ichi_score += 4.0
        elif price <= cloud_bottom and direction == "SHORT":
            ichi_score += 4.0

    rsi_now = _rsi(closes_15m)
    rsi_old = _rsi(closes_15m[:-3])
    momentum_score = 0.0
    rsi_support = False
    if rsi_now is not None and rsi_old is not None:
        rsi_support = rsi_now > rsi_old if direction == "LONG" else rsi_now < rsi_old
        if rsi_support:
            momentum_score += 7.0
        if direction == "LONG" and rsi_now <= 42:
            momentum_score += 3.0
        elif direction == "SHORT" and rsi_now >= 58:
            momentum_score += 3.0
    macd_support = _macd_improving(closes_15m, direction)
    if macd_support:
        momentum_score += 10.0

    candle_ok = _candle_confirmation(candles_5m, direction)
    volume_ok = _volume_expansion(candles_5m)
    confirmation_score = (9.0 if candle_ok else 0.0) + (6.0 if volume_ok else 0.0)

    score = min(100.0, structure_score + trend_score + ichi_score + momentum_score + confirmation_score)
    confirmations = sum((trend_15m, trend_1h, candle_ok, volume_ok, rsi_support, macd_support))
    if score < config.DISCOVERY_MIN_SCORE or confirmations < config.DISCOVERY_MIN_CONFIRMATIONS:
        return None

    # Entry/trigger/invalidation levels are a separate radar plan, not the
    # primary consensus engine's SL/TP calculation.
    if direction == "LONG":
        zone_low = level
        zone_high = level + 0.30 * atr_value
        invalidation = level - 0.55 * atr_value
        entry_ref = (zone_low + zone_high) / 2.0
        risk = max(entry_ref - invalidation, atr_value * 0.35)
        trigger = max(float(candles_5m[-1]["high"]), price)
        tp1, tp2 = entry_ref + 1.5 * risk, entry_ref + 2.5 * risk
    else:
        zone_low = level - 0.30 * atr_value
        zone_high = level
        invalidation = level + 0.55 * atr_value
        entry_ref = (zone_low + zone_high) / 2.0
        risk = max(invalidation - entry_ref, atr_value * 0.35)
        trigger = min(float(candles_5m[-1]["low"]), price)
        tp1, tp2 = entry_ref - 1.5 * risk, entry_ref - 2.5 * risk
        if tp2 <= 0:
            return None

    return {
        "direction": direction,
        "score": round(score, 1),
        "price": price,
        "level_type": level_side,
        "level": level,
        "distance_atr": distance_atr,
        "touches": touches,
        "entry_low": min(zone_low, zone_high),
        "entry_high": max(zone_low, zone_high),
        "trigger": trigger,
        "invalidation": invalidation,
        "tp1": tp1,
        "tp2": tp2,
        "rsi": rsi_now,
        "trend_15m": trend_15m,
        "trend_1h": trend_1h,
        "ichimoku_ok": ichi_score >= 6.0,
        "macd_ok": macd_support,
        "candle_ok": candle_ok,
        "volume_ok": volume_ok,
        "confirmations": confirmations,
    }


def analyze_extreme_mover(
    symbol: str,
    ticker: dict[str, Any],
    candles_5m: list[dict[str, float]],
    candles_15m: list[dict[str, float]],
    candles_1h: list[dict[str, float]],
) -> list[dict[str, Any]]:
    """Return zero or more independent radar setups for liquid extreme movers."""
    change = ticker.get("change_pct")
    turnover = ticker.get("turnover_usdt")
    if change is None or turnover is None or turnover < config.MIN_24H_TURNOVER_USDT:
        return []
    if change < config.LONG_EXTREME_CHANGE_PCT and change > config.SHORT_EXTREME_CHANGE_PCT:
        return []

    results: list[dict[str, Any]] = []
    for direction in ("LONG", "SHORT"):
        result = _score_direction(direction, candles_5m, candles_15m, candles_1h)
        if result:
            result["symbol"] = symbol
            result["change_pct"] = float(change)
            result["turnover_usdt"] = float(turnover)
            results.append(result)
    return results


def _score_prebreakout(
    direction: str,
    candles_5m: list[dict[str, float]],
    candles_15m: list[dict[str, float]],
    candles_1h: list[dict[str, float]],
) -> dict[str, Any] | None:
    """Detect an early, liquid level-break setup before a large 24h move."""
    closes_5m, closes_15m = _closes(candles_5m), _closes(candles_15m)
    if len(closes_5m) < 60 or len(closes_15m) < 60 or len(candles_1h) < 60:
        return None
    price = closes_15m[-1]
    atr_value = _atr(candles_15m)
    if atr_value is None or price <= 0:
        return None

    level_side = "resistance" if direction == "LONG" else "support"
    level, touches = _pivot_level(candles_15m, level_side, price, atr_value)
    if level is None:
        return None
    distance_atr = abs(price - level) / atr_value
    # Focus on symbols approaching a level, not those already far beyond it.
    if distance_atr > 1.05:
        return None

    trend_15m = _trend_match(candles_15m, direction)
    trend_1h = _trend_match(candles_1h, direction)
    ichi = _ichimoku(candles_15m)
    tenkan, kijun = ichi["tenkan"], ichi["kijun"]
    span_a, span_b = ichi["span_a"], ichi["span_b"]
    ichi_ok = False
    ichi_score = 0.0
    if tenkan is not None and kijun is not None:
        if (tenkan >= kijun) == (direction == "LONG"):
            ichi_score += 6.0
        if (price >= kijun) == (direction == "LONG"):
            ichi_score += 5.0
    if span_a is not None and span_b is not None:
        cloud_top, cloud_bottom = max(span_a, span_b), min(span_a, span_b)
        cloud_match = price >= cloud_top if direction == "LONG" else price <= cloud_bottom
        if cloud_match:
            ichi_score += 4.0
    ichi_ok = ichi_score >= 10.0

    rsi_now = _rsi(closes_15m)
    rsi_old = _rsi(closes_15m[:-3])
    rsi_ok = False
    momentum_score = 0.0
    if rsi_now is not None and rsi_old is not None:
        rsi_ok = rsi_now > rsi_old if direction == "LONG" else rsi_now < rsi_old
        if rsi_ok:
            momentum_score += 8.0
        if direction == "LONG" and 48 <= rsi_now <= 68:
            momentum_score += 4.0
        elif direction == "SHORT" and 32 <= rsi_now <= 52:
            momentum_score += 4.0
    macd_ok = _macd_improving(closes_15m, direction)
    if macd_ok:
        momentum_score += 8.0

    candle_ok = _candle_confirmation(candles_5m, direction)
    volume_ok = _volume_expansion(candles_5m)
    distance_score = 22.0 if distance_atr <= 0.30 else 18.0 if distance_atr <= 0.60 else 13.0 if distance_atr <= 0.85 else 8.0
    touch_score = min(7.0, max(0, touches - 1) * 2.0)
    trend_score = (10.0 if trend_15m else 0.0) + (10.0 if trend_1h else 0.0)
    confirmation_score = (10.0 if candle_ok else 0.0) + (8.0 if volume_ok else 0.0)
    score = min(100.0, distance_score + touch_score + trend_score + ichi_score + momentum_score + confirmation_score)
    confirmations = sum((trend_15m, trend_1h, ichi_ok, rsi_ok, macd_ok, candle_ok, volume_ok))
    if score < config.DISCOVERY_BREAKOUT_MIN_SCORE or confirmations < config.DISCOVERY_MIN_CONFIRMATIONS + 1:
        return None

    if direction == "LONG":
        zone_low, zone_high = level - 0.10 * atr_value, level + 0.12 * atr_value
        invalidation = level - 0.60 * atr_value
        trigger = level + 0.08 * atr_value
        entry_ref = (zone_low + zone_high) / 2.0
        risk = max(entry_ref - invalidation, atr_value * 0.30)
        tp1, tp2 = entry_ref + 1.5 * risk, entry_ref + 2.5 * risk
    else:
        zone_low, zone_high = level - 0.12 * atr_value, level + 0.10 * atr_value
        invalidation = level + 0.60 * atr_value
        trigger = level - 0.08 * atr_value
        entry_ref = (zone_low + zone_high) / 2.0
        risk = max(invalidation - entry_ref, atr_value * 0.30)
        tp1, tp2 = entry_ref - 1.5 * risk, entry_ref - 2.5 * risk
        if tp2 <= 0:
            return None

    return {
        "kind": "BREAKOUT",
        "direction": direction,
        "score": round(score, 1),
        "price": price,
        "level_type": level_side,
        "level": level,
        "distance_atr": distance_atr,
        "touches": touches,
        "entry_low": min(zone_low, zone_high),
        "entry_high": max(zone_low, zone_high),
        "trigger": trigger,
        "invalidation": invalidation,
        "tp1": tp1,
        "tp2": tp2,
        "rsi": rsi_now,
        "trend_15m": trend_15m,
        "trend_1h": trend_1h,
        "ichimoku_ok": ichi_ok,
        "macd_ok": macd_ok,
        "candle_ok": candle_ok,
        "volume_ok": volume_ok,
        "confirmations": confirmations,
    }


def analyze_prebreakout(
    symbol: str,
    ticker: dict[str, Any],
    candles_5m: list[dict[str, float]],
    candles_15m: list[dict[str, float]],
    candles_1h: list[dict[str, float]],
) -> list[dict[str, Any]]:
    """Find early level-break candidates among all liquid, non-extreme symbols."""
    change = ticker.get("change_pct")
    turnover = ticker.get("turnover_usdt")
    if change is None or turnover is None or turnover < config.MIN_24H_TURNOVER_USDT:
        return []
    # The extreme-mover engine owns these; this lane targets earlier movement.
    if change >= config.LONG_EXTREME_CHANGE_PCT or change <= config.SHORT_EXTREME_CHANGE_PCT:
        return []
    results: list[dict[str, Any]] = []
    for direction in ("LONG", "SHORT"):
        result = _score_prebreakout(direction, candles_5m, candles_15m, candles_1h)
        if result:
            result["symbol"] = symbol
            result["change_pct"] = float(change)
            result["turnover_usdt"] = float(turnover)
            results.append(result)
    return results


def enrich_radar_with_professional(
    setups: list[dict[str, Any]],
    professional: dict[str, Any],
) -> list[dict[str, Any]]:
    """Use professional evidence as a bounded radar score adjustment.

    It never converts a radar observation into an executable trade plan and
    never suppresses a setup solely because an optional feed is unavailable.
    """
    if not setups or not isinstance(professional, dict):
        return setups
    groups = professional.get("groups", {})
    if not isinstance(groups, dict):
        return setups
    weights = getattr(config, "PRO_GROUP_WEIGHTS", {})
    weighted_sum = 0.0
    active_weight = 0.0
    available_notes: list[tuple[float, str, float]] = []
    for name, weight in weights.items():
        group = groups.get(name)
        if not isinstance(group, dict) or not group.get("available"):
            continue
        try:
            confidence = max(0.0, min(1.0, float(group.get("confidence", 0.0))))
            bias = max(-1.0, min(1.0, float(group.get("bias", 0.0))))
            group_weight = max(0.0, float(weight)) * confidence
        except (TypeError, ValueError):
            continue
        if group_weight <= 0:
            continue
        active_weight += group_weight
        weighted_sum += bias * group_weight
        for note in group.get("notes", [])[:2]:
            if note:
                available_notes.append((group_weight, str(note), bias))
    if active_weight <= 0:
        for setup in setups:
            setup.setdefault("professional_coverage_pct", 0.0)
            setup.setdefault("professional_alignment", 0.0)
            setup.setdefault("professional_adjustment", 0.0)
        return setups

    aggregate_bias = max(-1.0, min(1.0, weighted_sum / active_weight))
    total_weight = sum(max(0.0, float(x)) for x in weights.values()) or 1.0
    coverage_pct = min(100.0, active_weight / total_weight * 100.0)
    # Cap the influence to +/-8 radar points. The existing radar rules still
    # supply the majority of the score and no method is an absolute gate.
    coverage_factor = min(1.0, coverage_pct / 45.0)
    for setup in setups:
        direction_sign = 1.0 if str(setup.get("direction", "")).upper() == "LONG" else -1.0
        alignment = direction_sign * aggregate_bias
        adjustment = max(-8.0, min(8.0, alignment * 8.0 * coverage_factor))
        prior_score = float(setup.get("score", 0.0) or 0.0)
        setup["score_before_professional"] = round(prior_score, 1)
        setup["score"] = round(max(0.0, min(100.0, prior_score + adjustment)), 1)
        setup["professional_coverage_pct"] = round(coverage_pct, 1)
        setup["professional_alignment"] = round(alignment, 3)
        setup["professional_adjustment"] = round(adjustment, 1)
        setup["professional_status"] = (
            "هم‌جهت" if alignment >= 0.20 else
            "مخالف" if alignment <= -0.20 else "خنثی"
        )
        ranked_notes = sorted(
            available_notes,
            key=lambda item: (item[2] * direction_sign, item[0]),
            reverse=True,
        )
        evidence = list(setup.get("evidence", []))
        for _group_weight, note, _bias in ranked_notes[:3]:
            if note not in evidence:
                evidence.append(note)
        fib = (professional.get("features") or {}).get("fib") or {}
        if fib.get("levels"):
            fib_bias = int(fib.get("bias", 0) or 0)
            fib_note = (
                "فیبوناچی با جهت رادار هم‌راستا است" if fib_bias == direction_sign else
                "فیبوناچی جهت مخالف را تأیید نمی‌کند" if fib_bias == -direction_sign else
                "سطوح فیبوناچی برای ارزیابی اصلاح موج محاسبه شد"
            )
            if fib_note not in evidence:
                evidence.append(fib_note)
        setup["evidence"] = evidence[:8]
    return setups
