"""Atomic JSON state store for open-interest history and signal cooldowns."""

from __future__ import annotations

import json
import os
import time
import threading
from typing import Any

import config

_STATE_LOCK = threading.RLock()
STATE_SCHEMA_VERSION = 2


def _normalize_symbol_key(value: str) -> str:
    return "".join(character for character in str(value).upper() if character.isalnum())


def _find_legacy_mapping_value(mapping: dict[str, Any], key: str) -> Any:
    normalized = _normalize_symbol_key(key)
    for old_key, value in mapping.items():
        if _normalize_symbol_key(old_key) == normalized:
            return value
    return None


def load_state() -> dict[str, Any]:
    try:
        with open(config.STATE_FILE, "r", encoding="utf-8") as handle:
            state = json.load(handle)
        if isinstance(state, dict):
            # Keep OI history, but retire legacy market-entry cooldowns once
            # because this release changes from instant entries to pullback setups.
            try:
                old_version = int(state.get("schema_version", 0) or 0)
            except (TypeError, ValueError):
                old_version = 0
            state.setdefault("open_interest", {})
            state.setdefault("signals", {})
            state.setdefault("pending_setups", {})
            if old_version < STATE_SCHEMA_VERSION:
                state["signals"] = {}
                state["pending_setups"] = {}
            state["schema_version"] = STATE_SCHEMA_VERSION
            state.pop("discovery_signals", None)
            state.pop("tracked_signals", None)
            state.pop("radar_watchlist", None)
            state.pop("radar_watchlist_tombstones", None)
            return state
    except (OSError, json.JSONDecodeError):
        pass
    return {
        "open_interest": {}, "signals": {}, "pending_setups": {},
        "schema_version": STATE_SCHEMA_VERSION,
    }


def _merge_state(current: dict[str, Any], incoming: dict[str, Any]) -> dict[str, Any]:
    """Merge only scanner state: OI history and signal cooldown timestamps."""
    merged = dict(current)
    merged.update(incoming)
    for section in ("signals",):
        values: dict[str, float] = {}
        try:
            current_version = int(current.get("schema_version", 0) or 0)
        except (TypeError, ValueError):
            current_version = 0
        current_is_current_schema = current_version >= STATE_SCHEMA_VERSION
        sources = (current.get(section, {}), incoming.get(section, {})) if current_is_current_schema else (incoming.get(section, {}),)
        for source in sources:
            if not isinstance(source, dict):
                continue
            for key, value in source.items():
                try:
                    timestamp = float(value)
                except (TypeError, ValueError):
                    continue
                values[key] = max(values.get(key, timestamp), timestamp)
        merged[section] = values
    oi = dict(current.get("open_interest", {})) if isinstance(current.get("open_interest"), dict) else {}
    if isinstance(incoming.get("open_interest"), dict):
        oi.update(incoming["open_interest"])
    merged["open_interest"] = oi
    # Pending entry zones are setup alerts only, not active-trade tracking.
    pending_source = incoming.get("pending_setups", current.get("pending_setups", {}))
    merged["pending_setups"] = dict(pending_source) if isinstance(pending_source, dict) else {}
    merged["schema_version"] = STATE_SCHEMA_VERSION
    merged.pop("tracked_signals", None)
    merged.pop("radar_watchlist", None)
    merged.pop("radar_watchlist_tombstones", None)
    merged.pop("discovery_signals", None)
    merged["updated_at"] = max(int(current.get("updated_at") or 0), int(incoming.get("updated_at") or 0))
    return merged


def save_state(state: dict[str, Any]) -> None:
    """Atomically persist scanner state while preserving cooldown timestamps."""
    target = config.STATE_FILE
    directory = os.path.dirname(os.path.abspath(target))
    os.makedirs(directory, exist_ok=True)
    temp = target + ".tmp"

    with _STATE_LOCK:
        current: dict[str, Any] = {}
        try:
            with open(target, "r", encoding="utf-8") as handle:
                loaded = json.load(handle)
            if isinstance(loaded, dict):
                current = loaded
        except (OSError, json.JSONDecodeError):
            pass

        state["updated_at"] = int(time.time())
        persisted = _merge_state(current, state)
        with open(temp, "w", encoding="utf-8") as handle:
            json.dump(persisted, handle, ensure_ascii=False, indent=2, allow_nan=False)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp, target)

        # Keep the caller's in-memory object coherent with the committed merge.
        state.clear()
        state.update(persisted)


def get_oi_change(state: dict[str, Any], symbol: str, current: float | None) -> float | None:
    if current is None or current <= 0:
        return None
    oi_state = state.setdefault("open_interest", {})
    old = oi_state.get(symbol)
    if old is None:
        old = _find_legacy_mapping_value(oi_state, symbol)
    oi_state[symbol] = current
    if old is None:
        return None
    try:
        old_value = float(old)
    except (TypeError, ValueError):
        return None
    if old_value <= 0:
        return None
    return (current / old_value - 1.0) * 100.0


def _canonical_direction(direction: str) -> str:
    value = str(direction).strip().upper()
    if value in {"LONG", "BUY"}:
        return "LONG"
    if value in {"SHORT", "SELL"}:
        return "SHORT"
    return value


def _canonical_symbol(symbol: str) -> str:
    return _normalize_symbol_key(symbol)


def signal_is_on_cooldown(state: dict[str, Any], symbol: str, direction: str) -> bool:
    """Suppress repeat alerts despite symbol separators or BUY/SELL aliases."""
    signal_state = state.get("signals", {})
    if not isinstance(signal_state, dict):
        return False

    wanted_symbol = _canonical_symbol(symbol)
    wanted_direction = _canonical_direction(direction)
    now = time.time()
    cooldown = max(0, int(config.SIGNAL_COOLDOWN_MINUTES))

    for key, value in signal_state.items():
        old_symbol, separator, old_direction = str(key).rpartition(":")
        if not separator:
            continue
        if (
            _canonical_symbol(old_symbol) == wanted_symbol
            and _canonical_direction(old_direction) == wanted_direction
        ):
            try:
                age_minutes = (now - float(value)) / 60.0
            except (TypeError, ValueError):
                continue
            if 0 <= age_minutes < cooldown:
                return True
    return False

def mark_signal_sent(state: dict[str, Any], symbol: str, direction: str) -> None:
    state.setdefault("signals", {})[f"{_canonical_symbol(symbol)}:{_canonical_direction(direction)}"] = time.time()


