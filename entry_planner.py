"""Two-stage pullback entries: publish a price zone, then confirm on 5m."""
from __future__ import annotations

import math
import time
from typing import Any

import config
from analysis_engine import LONG, SHORT, ema, make_risk_levels


def make_pullback_plan(
    direction: str,
    candles_5m: list[dict[str, float]],
    candles_15m: list[dict[str, float]],
    atr_value: float,
    support: float,
    resistance: float,
) -> dict[str, Any] | None:
    """Build a nearby EMA/structure pullback zone; never chase the live price."""
    if direction not in (LONG, SHORT) or len(candles_15m) < 30 or len(candles_5m) < 22:
        return None
    if not math.isfinite(atr_value) or atr_value <= 0:
        return None
    closes = [float(c["close"]) for c in candles_15m]
    current = closes[-1]
    ema20 = ema(closes, 20)
    if current <= 0 or ema20 is None:
        return None

    if direction == LONG:
        anchors = [x for x in (support, ema20) if isinstance(x, (int, float)) and 0 < float(x) < current]
        if not anchors:
            return None
        # Nearest meaningful pullback reference below current price.
        entry = max(float(x) for x in anchors)
    else:
        anchors = [x for x in (resistance, ema20) if isinstance(x, (int, float)) and float(x) > current]
        if not anchors:
            return None
        entry = min(float(x) for x in anchors)

    distance_atr = abs(current - entry) / atr_value
    # Too far means the move is already extended. If price is already in-zone,
    # publish the setup and wait for a fresh 5m confirmation rather than chasing.
    if distance_atr > config.MAX_PULLBACK_DISTANCE_ATR:
        return None

    half_width = max(atr_value * config.PULLBACK_ZONE_HALF_WIDTH_ATR, entry * 0.0007)
    zone_low, zone_high = entry - half_width, entry + half_width
    # If price has already crossed the entire planned zone, do not issue a stale setup.
    if direction == LONG and current < zone_low:
        return None
    if direction == SHORT and current > zone_high:
        return None

    risk = make_risk_levels(direction, entry, atr_value, support, resistance)
    if not risk or risk["risk_pct"] > config.MAX_STOP_RISK_PCT:
        return None
    return {
        "direction": direction,
        "entry": float(entry),
        "zone_low": float(zone_low),
        "zone_high": float(zone_high),
        "risk": risk,
        "created_at": time.time(),
        "expires_at": time.time() + config.PULLBACK_SETUP_TTL_SECONDS,
        "current_at_setup": float(current),
        "atr_at_setup": float(atr_value),
    }


def setup_is_invalidated(setup: dict[str, Any], current_price: float, now: float | None = None) -> bool:
    now = time.time() if now is None else now
    try:
        if now >= float(setup.get("expires_at", 0)):
            return True
        direction = str(setup["direction"])
        low, high = float(setup["zone_low"]), float(setup["zone_high"])
        atr_value = max(float(setup.get("atr_at_setup", 0)), 0.0)
    except (KeyError, TypeError, ValueError):
        return True
    if direction == LONG:
        return current_price < low - atr_value * config.PULLBACK_INVALIDATION_ATR
    if direction == SHORT:
        return current_price > high + atr_value * config.PULLBACK_INVALIDATION_ATR
    return True


def pullback_confirmed(
    direction: str,
    candles_5m: list[dict[str, float]],
    zone_low: float,
    zone_high: float,
    atr_value: float,
    not_before: float | None = None,
) -> bool:
    """Require a recent 5m wick into the zone and a directional close back out."""
    if len(candles_5m) < 2 or atr_value <= 0:
        return False
    midpoint = (zone_low + zone_high) / 2.0
    # Only the latest two closed 5m candles are eligible; stale touches cannot trigger.
    for candle in candles_5m[-2:]:
        if not_before is not None and float(candle.get("time", 0.0)) < not_before:
            continue
        low, high = float(candle["low"]), float(candle["high"])
        open_price, close = float(candle["open"]), float(candle["close"])
        touched = low <= zone_high and high >= zone_low
        if not touched:
            continue
        if direction == LONG and close > open_price and close >= midpoint and close <= zone_high + 0.55 * atr_value:
            return True
        if direction == SHORT and close < open_price and close <= midpoint and close >= zone_low - 0.55 * atr_value:
            return True
    return False
