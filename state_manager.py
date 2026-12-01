"""Tiny JSON state store for OI deltas and duplicate-signal cooldowns."""

from __future__ import annotations

import json
import os
import time
from typing import Any

import config


def load_state() -> dict[str, Any]:
    try:
        with open(config.STATE_FILE, "r", encoding="utf-8") as handle:
            state = json.load(handle)
        if isinstance(state, dict):
            state.setdefault("open_interest", {})
            state.setdefault("signals", {})
            state.setdefault("discovery_signals", {})
            state.setdefault("tracked_signals", [])
            return state
    except (OSError, json.JSONDecodeError):
        pass
    return {"open_interest": {}, "signals": {}, "discovery_signals": {}, "tracked_signals": []}


def save_state(state: dict[str, Any]) -> None:
    state["updated_at"] = int(time.time())
    temp = config.STATE_FILE + ".tmp"
    with open(temp, "w", encoding="utf-8") as handle:
        json.dump(state, handle, ensure_ascii=False, indent=2)
    os.replace(temp, config.STATE_FILE)


def get_oi_change(state: dict[str, Any], symbol: str, current: float | None) -> float | None:
    if current is None or current <= 0:
        return None
    old = state.get("open_interest", {}).get(symbol)
    state.setdefault("open_interest", {})[symbol] = current
    if old is None or float(old) <= 0:
        return None
    return (current / float(old) - 1.0) * 100.0


def signal_is_on_cooldown(state: dict[str, Any], symbol: str, direction: str) -> bool:
    key = f"{symbol}:{direction}"
    previous = state.get("signals", {}).get(key)
    if previous is None:
        return False
    age_minutes = (time.time() - float(previous)) / 60.0
    return age_minutes < config.SIGNAL_COOLDOWN_MINUTES


def mark_signal_sent(state: dict[str, Any], symbol: str, direction: str) -> None:
    key = f"{symbol}:{direction}"
    state.setdefault("signals", {})[key] = time.time()


def discovery_is_on_cooldown(state: dict[str, Any], symbol: str, direction: str) -> bool:
    key = f"{symbol}:{direction}"
    previous = state.get("discovery_signals", {}).get(key)
    if previous is None:
        return False
    age_minutes = (time.time() - float(previous)) / 60.0
    return age_minutes < config.DISCOVERY_COOLDOWN_MINUTES


def mark_discovery_sent(state: dict[str, Any], symbol: str, direction: str) -> None:
    key = f"{symbol}:{direction}"
    state.setdefault("discovery_signals", {})[key] = time.time()
