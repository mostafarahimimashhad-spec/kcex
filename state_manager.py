"""Atomic JSON state store, signal cooldowns and non-trading radar watchlist."""

from __future__ import annotations

import json
import os
import time
import threading
from typing import Any

import config

RADAR_TOMBSTONE_TTL_SECONDS = 7 * 24 * 60 * 60
_STATE_LOCK = threading.RLock()


def _normalize_symbol_key(value: str) -> str:
    return "".join(character for character in str(value).upper() if character.isalnum())


def _find_legacy_mapping_value(mapping: dict[str, Any], key: str) -> Any:
    normalized = _normalize_symbol_key(key)
    for old_key, value in mapping.items():
        if _normalize_symbol_key(old_key) == normalized:
            return value
    return None


def _remove_watch(state: dict[str, Any], key: str, now: float) -> None:
    watchlist = state.setdefault("radar_watchlist", {})
    if isinstance(watchlist, dict):
        watchlist.pop(key, None)
    state.setdefault("radar_watchlist_tombstones", {})[key] = float(now)


def _prune_watch_tombstones(state: dict[str, Any], now: float) -> None:
    tombstones = state.setdefault("radar_watchlist_tombstones", {})
    if not isinstance(tombstones, dict):
        state["radar_watchlist_tombstones"] = {}
        return
    cutoff = now - RADAR_TOMBSTONE_TTL_SECONDS
    for key, timestamp in list(tombstones.items()):
        try:
            if float(timestamp) < cutoff:
                tombstones.pop(key, None)
        except (TypeError, ValueError):
            tombstones.pop(key, None)


def load_state() -> dict[str, Any]:
    try:
        with open(config.STATE_FILE, "r", encoding="utf-8") as handle:
            state = json.load(handle)
        if isinstance(state, dict):
            # setdefault-only migration: all existing signal records and other
            # historical state fields are preserved verbatim.
            state.setdefault("open_interest", {})
            state.setdefault("signals", {})
            state.setdefault("discovery_signals", {})
            state.setdefault("tracked_signals", [])
            state.setdefault("radar_watchlist", {})
            state.setdefault("radar_watchlist_tombstones", {})
            return state
    except (OSError, json.JSONDecodeError):
        pass
    return {
        "open_interest": {}, "signals": {}, "discovery_signals": {},
        "tracked_signals": [], "radar_watchlist": {},
        "radar_watchlist_tombstones": {},
    }


def _record_timestamp(record: dict[str, Any]) -> float:
    values = (
        record.get("last_checked_candle_time"),
        record.get("last_live_check_at"),
        record.get("last_activity_at"),
        record.get("closed_at"),
        record.get("created_at"),
    )
    parsed = []
    for value in values:
        try:
            parsed.append(float(value))
        except (TypeError, ValueError):
            continue
    return max(parsed, default=0.0)


def _merge_tracked_records(current: Any, incoming: Any) -> list[dict[str, Any]]:
    records: dict[str, dict[str, Any]] = {}

    def merge(old: dict[str, Any] | None, new: dict[str, Any]) -> dict[str, Any]:
        if old is None:
            return dict(new)
        old_copy, new_copy = dict(old), dict(new)
        if _record_timestamp(new_copy) >= _record_timestamp(old_copy):
            result = dict(old_copy)
            result.update(new_copy)
            # Pending events are a queue. Take the queue from the newest copy;
            # unioning stale copies would resend already-delivered Telegram alerts.
            if "pending_events" in new_copy:
                result["pending_events"] = list(new_copy.get("pending_events", []))
            elif "pending_events" not in old_copy:
                result.pop("pending_events", None)
        else:
            result = dict(new_copy)
            result.update(old_copy)
            if "pending_events" in old_copy:
                result["pending_events"] = list(old_copy.get("pending_events", []))
            elif "pending_events" not in new_copy:
                result.pop("pending_events", None)

        old_status = str(old_copy.get("status", "OPEN")).upper()
        new_status = str(new_copy.get("status", "OPEN")).upper()
        if old_status != "OPEN" and new_status == "OPEN":
            result["status"] = old_status
        elif new_status != "OPEN" and old_status == "OPEN":
            result["status"] = new_status
        elif old_status != "OPEN" and new_status != "OPEN":
            result["status"] = (
                new_status if _record_timestamp(new_copy) >= _record_timestamp(old_copy)
                else old_status
            )

        hits = set(old_copy.get("targets_hit", [])) | set(new_copy.get("targets_hit", []))
        ordered = [name for name in ("TP1", "TP2", "TP3") if name in hits]
        ordered.extend(sorted(hits - {"TP1", "TP2", "TP3"}))
        if "targets_hit" in old_copy or "targets_hit" in new_copy:
            result["targets_hit"] = ordered
        else:
            result.pop("targets_hit", None)

        for field in ("created_at", "first_candle_time"):
            values = []
            for source in (old_copy, new_copy):
                try:
                    values.append(float(source[field]))
                except (KeyError, TypeError, ValueError):
                    pass
            if values:
                result[field] = min(values)
        for field in ("last_checked_candle_time", "closed_at", "last_live_check_at", "last_activity_at"):
            values = []
            for source in (old_copy, new_copy):
                try:
                    values.append(float(source[field]))
                except (KeyError, TypeError, ValueError):
                    pass
            if values:
                result[field] = max(values)

        targets = dict(old_copy.get("targets", {}))
        targets.update(new_copy.get("targets", {}))
        if targets:
            result["targets"] = targets
        return result

    for source in (current, incoming):
        if not isinstance(source, list):
            continue
        for item in source:
            if not isinstance(item, dict):
                continue
            key = str(item.get("id") or json.dumps(item, sort_keys=True, ensure_ascii=False))
            records[key] = merge(records.get(key), item)
    return sorted(records.values(), key=lambda item: float(item.get("created_at") or 0))


def _merge_state(current: dict[str, Any], incoming: dict[str, Any]) -> dict[str, Any]:
    merged = dict(current)
    merged.update(incoming)

    for section in ("signals", "discovery_signals"):
        values: dict[str, float] = {}
        for source in (current.get(section, {}), incoming.get(section, {})):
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

    merged["tracked_signals"] = _merge_tracked_records(
        current.get("tracked_signals", []), incoming.get("tracked_signals", [])
    )

    watches: dict[str, dict[str, Any]] = {}
    for source in (current.get("radar_watchlist", {}), incoming.get("radar_watchlist", {})):
        if not isinstance(source, dict):
            continue
        for key, item in source.items():
            if not isinstance(item, dict):
                continue
            old = watches.get(key)
            if old is None or float(item.get("updated_at") or 0) >= float(old.get("updated_at") or 0):
                watches[key] = dict(item)
    tombstones: dict[str, float] = {}
    for source in (current.get("radar_watchlist_tombstones", {}), incoming.get("radar_watchlist_tombstones", {})):
        if not isinstance(source, dict):
            continue
        for key, value in source.items():
            try:
                timestamp = float(value)
            except (TypeError, ValueError):
                continue
            tombstones[key] = max(tombstones.get(key, timestamp), timestamp)
    for key, deleted_at in tombstones.items():
        watch = watches.get(key)
        if watch is not None and deleted_at >= float(watch.get("updated_at") or 0):
            watches.pop(key, None)
    merged["radar_watchlist"] = watches
    merged["radar_watchlist_tombstones"] = tombstones
    merged["updated_at"] = max(
        int(current.get("updated_at") or 0),
        int(incoming.get("updated_at") or 0),
    )
    return merged


def save_state(state: dict[str, Any]) -> None:
    """Atomically persist while merging concurrent monitor/scan state updates."""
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


def signal_is_on_cooldown(state: dict[str, Any], symbol: str, direction: str) -> bool:
    signal_state = state.get("signals", {})
    previous = signal_state.get(f"{symbol}:{direction}")
    if previous is None and isinstance(signal_state, dict):
        for key, value in signal_state.items():
            old_symbol, separator, old_direction = str(key).rpartition(":")
            if separator and old_direction.upper() == direction.upper() and _normalize_symbol_key(old_symbol) == _normalize_symbol_key(symbol):
                previous = value
                break
    if previous is None:
        return False
    try:
        age = (time.time() - float(previous)) / 60.0
    except (TypeError, ValueError):
        return False
    return 0 <= age < config.SIGNAL_COOLDOWN_MINUTES


def mark_signal_sent(state: dict[str, Any], symbol: str, direction: str) -> None:
    state.setdefault("signals", {})[f"{symbol}:{direction}"] = time.time()


def discovery_is_on_cooldown(state: dict[str, Any], symbol: str, direction: str) -> bool:
    discovery_state = state.get("discovery_signals", {})
    previous = discovery_state.get(f"{symbol}:{direction}")
    if previous is None and isinstance(discovery_state, dict):
        for key, value in discovery_state.items():
            old_symbol, separator, old_direction = str(key).rpartition(":")
            if separator and old_direction.upper() == direction.upper() and _normalize_symbol_key(old_symbol) == _normalize_symbol_key(symbol):
                previous = value
                break
    if previous is None:
        return False
    try:
        age = (time.time() - float(previous)) / 60.0
    except (TypeError, ValueError):
        return False
    return 0 <= age < config.DISCOVERY_COOLDOWN_MINUTES


def mark_discovery_sent(state: dict[str, Any], symbol: str, direction: str) -> None:
    state.setdefault("discovery_signals", {})[f"{symbol}:{direction}"] = time.time()


def expire_radar_watchlist(state: dict[str, Any], now: float | None = None) -> int:
    now = time.time() if now is None else float(now)
    watchlist = state.setdefault("radar_watchlist", {})
    if not isinstance(watchlist, dict):
        state["radar_watchlist"] = {}
        watchlist = state["radar_watchlist"]
    expired = []
    for key, item in watchlist.items():
        if not isinstance(item, dict):
            expired.append(key)
            continue
        try:
            expiry = float(item.get("expires_at", 0))
        except (TypeError, ValueError):
            expiry = 0
        if expiry <= now:
            expired.append(key)
    for key in expired:
        _remove_watch(state, key, now)
    _prune_watch_tombstones(state, now)
    return len(expired)


def add_radar_watch(state: dict[str, Any], setup: dict[str, Any], now: float | None = None) -> None:
    """Store only symbol/direction/reason metadata; no hypothetical trade levels."""
    now = time.time() if now is None else float(now)
    symbol = str(setup.get("symbol", "")).upper().strip()
    direction = str(setup.get("direction", "")).upper().strip()
    if not symbol or direction not in {"LONG", "SHORT"}:
        return
    expire_radar_watchlist(state, now)
    watchlist = state.setdefault("radar_watchlist", {})
    tombstones = state.setdefault("radar_watchlist_tombstones", {})
    key = f"{symbol}:{direction}"
    old = watchlist.get(key, {}) if isinstance(watchlist.get(key), dict) else {}
    opposite_key = f"{symbol}:{'SHORT' if direction == 'LONG' else 'LONG'}"
    if opposite_key in watchlist:
        _remove_watch(state, opposite_key, now)
    # A fresh watch supersedes any older deletion marker for itself.
    tombstones.pop(key, None)
    score = float(setup.get("score", 0.0) or 0.0)
    watchlist[key] = {
        "symbol": symbol,
        "direction": direction,
        "kind": str(setup.get("kind", "SETUP")),
        "score": max(score, float(old.get("score", 0.0) or 0.0)),
        "created_at": float(old.get("created_at", now)),
        "updated_at": now,
        "expires_at": now + config.RADAR_WATCH_TTL_HOURS * 3600.0,
        "reasons": list(dict.fromkeys(
            [str(x) for x in setup.get("evidence", []) if x]
            + [str(setup.get("reason", "فرصت در حال بررسی"))]
        ))[:8],
    }
    if len(watchlist) > config.MAX_RADAR_WATCHLIST:
        ordered = sorted(
            watchlist.items(), key=lambda pair: float(pair[1].get("updated_at", 0)), reverse=True
        )
        keep = dict(ordered[:config.MAX_RADAR_WATCHLIST])
        for removed_key in set(watchlist) - set(keep):
            _remove_watch(state, removed_key, now)
        state["radar_watchlist"] = keep
    _prune_watch_tombstones(state, now)


def radar_watch_for(state: dict[str, Any], symbol: str) -> dict[str, Any] | None:
    expire_radar_watchlist(state)
    watchlist = state.get("radar_watchlist", {})
    if not isinstance(watchlist, dict):
        return None
    matches = [item for item in watchlist.values() if isinstance(item, dict) and item.get("symbol") == symbol]
    return matches[0] if matches else None


def resolve_radar_watch(state: dict[str, Any], symbol: str, actual_direction: str) -> str | None:
    """Consume radar watches after a real signal and persist deletion markers."""
    now = time.time()
    watchlist = state.setdefault("radar_watchlist", {})
    if not isinstance(watchlist, dict):
        state["radar_watchlist"] = {}
        watchlist = state["radar_watchlist"]
    direction = str(actual_direction).upper()
    if direction not in {"LONG", "SHORT"}:
        return None
    same_key = f"{symbol}:{direction}"
    opposite = "SHORT" if direction == "LONG" else "LONG"
    opposite_key = f"{symbol}:{opposite}"
    same = watchlist.get(same_key)
    _remove_watch(state, same_key, now)
    _remove_watch(state, opposite_key, now)
    _prune_watch_tombstones(state, now)
    return "RADAR_CONFIRMED" if isinstance(same, dict) else None
