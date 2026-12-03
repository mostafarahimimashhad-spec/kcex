"""Track sent KCEX signal levels using live ticker prices and completed 5-minute candles.

This module is observational only: it never places, modifies, or closes orders.
It reports when market candles touch the signal's stop/targets. The reported
levels are not proof of an executed position or realized P&L.
"""

from __future__ import annotations

import math
import time
from typing import Any, Callable

import config

CANDLE_SECONDS = 300
MAX_TRACKING_AGE_SECONDS = 7 * 24 * 60 * 60


def create_tracking_record(
    *,
    symbol: str,
    api_symbol: str,
    direction: str,
    entry: float,
    stop: float,
    targets: dict[str, float],
    source: str = "CONSENSUS",
    created_at: float | None = None,
) -> dict[str, Any]:
    """Build a persistent tracking record; first counted candle starts later."""
    now = float(created_at if created_at is not None else time.time())
    direction = str(direction).upper()
    if direction not in {"LONG", "SHORT"}:
        raise ValueError(f"Unsupported tracking direction: {direction}")
    if not symbol or not api_symbol:
        raise ValueError("symbol and api_symbol are required")

    entry_value = float(entry)
    stop_value = float(stop)
    if entry_value <= 0 or stop_value <= 0:
        raise ValueError("entry and stop must be positive")
    if direction == "LONG" and not stop_value < entry_value:
        raise ValueError("LONG stop must be below entry")
    if direction == "SHORT" and not stop_value > entry_value:
        raise ValueError("SHORT stop must be above entry")

    cleaned_targets: dict[str, float] = {}
    previous = entry_value
    for name in ("TP1", "TP2", "TP3"):
        raw = targets.get(name.lower(), targets.get(name))
        if raw is None:
            continue
        price = float(raw)
        if price <= 0:
            continue
        # Targets must progress away from the entry in trade direction.
        valid = price > previous if direction == "LONG" else price < previous
        if not valid:
            continue
        cleaned_targets[name] = price
        previous = price

    if not cleaned_targets:
        raise ValueError("At least one valid target is required")

    first_full_candle = (int(now) // CANDLE_SECONDS + 1) * CANDLE_SECONDS
    record_id = f"{source}:{symbol}:{direction}:{time.time_ns()}"
    return {
        "id": record_id,
        "symbol": str(symbol),
        "api_symbol": str(api_symbol),
        "direction": direction,
        "source": str(source).upper(),
        "entry": entry_value,
        "stop": stop_value,
        "targets": cleaned_targets,
        "targets_hit": [],
        "reversal_warning_sent": False,
        "reversal_streak": 0,
        "status": "OPEN",
        "created_at": now,
        "first_candle_time": first_full_candle,
        "last_checked_candle_time": first_full_candle - CANDLE_SECONDS,
        "pending_events": [],
    }


def register_tracking_record(state: dict[str, Any], record: dict[str, Any]) -> None:
    records = state.setdefault("tracked_signals", [])
    records.append(record)

    # Keep active records and the latest 30 days of closed records.
    cutoff = time.time() - 30 * 24 * 60 * 60
    active = [item for item in records if item.get("status") == "OPEN"]
    closed = [
        item for item in records
        if item.get("status") != "OPEN"
        and float(item.get("closed_at", 0) or 0) >= cutoff
    ]
    state["tracked_signals"] = active + closed[-300:]


def _is_stop_touched(direction: str, low: float, high: float, stop: float) -> bool:
    return low <= stop if direction == "LONG" else high >= stop


def _new_targets_touched(record: dict[str, Any], low: float, high: float) -> list[str]:
    direction = record["direction"]
    already = set(record.get("targets_hit", []))
    result: list[str] = []
    for name in ("TP1", "TP2", "TP3"):
        if name in already or name not in record.get("targets", {}):
            continue
        price = float(record["targets"][name])
        touched = high >= price if direction == "LONG" else low <= price
        if touched:
            result.append(name)
    return result


def _event(record: dict[str, Any], kind: str, candle: dict[str, float], **extra: Any) -> dict[str, Any]:
    return {
        "kind": kind,
        "candle_time": int(candle["time"]),
        "high": float(candle["high"]),
        "low": float(candle["low"]),
        **extra,
    }



def _ema_value(values: list[float], period: int = 20) -> float | None:
    if len(values) < period:
        return None
    alpha = 2.0 / (period + 1.0)
    value = sum(values[:period]) / period
    for item in values[period:]:
        value = alpha * item + (1.0 - alpha) * value
    return value


def _rsi_value(values: list[float], period: int = 14) -> float | None:
    """Calculate a compact RSI value from the most recent completed closes."""
    if len(values) < period + 1:
        return None
    changes = [values[i] - values[i - 1] for i in range(len(values) - period, len(values))]
    gains = sum(max(change, 0.0) for change in changes) / period
    losses = sum(max(-change, 0.0) for change in changes) / period
    if losses <= 1e-12:
        return 100.0 if gains > 1e-12 else 50.0
    relative_strength = gains / losses
    return 100.0 - (100.0 / (1.0 + relative_strength))


def _reversal_warning_factors(
    record: dict[str, Any], candles: list[dict[str, float]], index: int
) -> list[str]:
    """Return independent early-reversal clues on a completed 5m candle.

    This is deliberately an early warning, not a trade-closing rule. At least
    two clues are needed, including an EMA20 breach or a micro-structure break.
    """
    if index < 20:
        return []
    sample = candles[:index + 1]
    closes = [float(item["close"]) for item in sample]
    current = sample[-1]
    previous = sample[-4:-1]
    if len(previous) < 3:
        return []

    ema_now = _ema_value(closes[-40:], 20)
    rsi_now = _rsi_value(closes, 14)
    if ema_now is None or rsi_now is None:
        return []

    direction = str(record.get("direction", "")).upper()
    close = float(current["close"])
    open_price = float(current["open"])
    volume = max(0.0, float(current.get("volume", 0.0)))
    previous_volumes = [max(0.0, float(item.get("volume", 0.0))) for item in sample[-21:-1]]
    average_volume = (sum(previous_volumes) / len(previous_volumes)) if previous_volumes else 0.0

    if direction == "LONG":
        ema_breach = close < ema_now
        rsi_weakness = rsi_now < 47.0
        structure_break = close < min(float(item["low"]) for item in previous)
        adverse_candle = close < open_price
        momentum_flip = closes[-1] < closes[-2] < closes[-3]
    elif direction == "SHORT":
        ema_breach = close > ema_now
        rsi_weakness = rsi_now > 53.0
        structure_break = close > max(float(item["high"]) for item in previous)
        adverse_candle = close > open_price
        momentum_flip = closes[-1] > closes[-2] > closes[-3]
    else:
        return []

    volume_pressure = bool(
        average_volume > 0
        and volume >= average_volume * 1.25
        and adverse_candle
    )
    factors = {
        "ema20_breach": ema_breach,
        "rsi_weakness": rsi_weakness,
        "micro_structure_break": structure_break,
        "adverse_volume": volume_pressure,
        "momentum_flip": momentum_flip,
    }
    active = [name for name, enabled in factors.items() if enabled]
    has_core_break = ema_breach or structure_break
    return active if has_core_break and len(active) >= 2 else []


def _reversal_confirmed(
    record: dict[str, Any], candles: list[dict[str, float]], index: int
) -> bool:
    """Strong exit confirmation: two 5m closes beyond EMA20 and structure break."""
    if index < 20:
        return False
    # Both confirming candles must be after the signal's tracking start.
    first_candle_time = int(record.get("first_candle_time", 0))
    if int(float(candles[index - 1]["time"])) < first_candle_time:
        return False
    closes = [float(c["close"]) for c in candles[:index + 1]]
    ema_now = _ema_value(closes[-30:], 20)
    ema_prev = _ema_value(closes[-31:-1], 20) if len(closes) >= 21 else None
    if ema_now is None or ema_prev is None:
        return False
    current = candles[index]
    previous = candles[index - 1]
    if record.get("direction") == "LONG":
        return (
            float(current["close"]) < ema_now
            and float(previous["close"]) < ema_prev
            and float(current["close"]) < float(previous["low"])
        )
    return (
        float(current["close"]) > ema_now
        and float(previous["close"]) > ema_prev
        and float(current["close"]) > float(previous["high"])
    )

def advance_live_price(
    record: dict[str, Any], price: float, checked_at: float | None = None
) -> list[dict[str, Any]]:
    """Check current exchange last-price once per monitor cycle.

    This is a live snapshot, not proof of a fill. It can trigger an immediate
    stop/target alert between completed 5-minute candles.
    """
    if record.get("status") != "OPEN":
        return []
    try:
        current = float(price)
    except (TypeError, ValueError):
        return []
    if not math.isfinite(current) or current <= 0:
        return []

    now = float(checked_at if checked_at is not None else time.time())
    record["last_live_price"] = current
    record["last_live_check_at"] = now
    record["last_activity_at"] = now

    if now - float(record.get("created_at", now)) > MAX_TRACKING_AGE_SECONDS:
        record["status"] = "EXPIRED"
        record["closed_at"] = now
        return [{"kind": "EXPIRED", "candle_time": int(now), "high": 0.0, "low": 0.0}]

    direction = str(record.get("direction", "")).upper()
    stop = float(record["stop"])
    stop_hit = current <= stop if direction == "LONG" else current >= stop
    if stop_hit:
        previous_targets = list(record.get("targets_hit", []))
        record["status"] = "STOP"
        record["closed_at"] = now
        return [{
            "kind": "STOP", "candle_time": int(now), "high": current,
            "low": current, "price": current, "source": "LIVE_TICKER",
            "stop": stop, "previous_targets": previous_targets,
        }]

    already = set(record.get("targets_hit", []))
    newly_hit: list[str] = []
    for name in ("TP1", "TP2", "TP3"):
        if name in already or name not in record.get("targets", {}):
            continue
        target = float(record["targets"][name])
        reached = current >= target if direction == "LONG" else current <= target
        if reached:
            newly_hit.append(name)

    if not newly_hit:
        return []

    record.setdefault("targets_hit", []).extend(newly_hit)
    all_hit = set(record.get("targets_hit", []))
    configured = set(record.get("targets", {}))
    event = {
        "candle_time": int(now), "high": current, "low": current,
        "price": current, "source": "LIVE_TICKER", "targets": newly_hit,
        "all_targets_hit": list(record.get("targets_hit", [])),
    }
    if configured and configured.issubset(all_hit):
        final_target = max(
            (int(name[2:]) for name in configured if name.startswith("TP") and name[2:].isdigit()),
            default=0,
        )
        record["status"] = f"TP{final_target}" if final_target else "COMPLETED"
        record["closed_at"] = now
        event["kind"] = "COMPLETED"
    else:
        event["kind"] = "TARGET"
    return [event]


def advance_tracking_record(
    record: dict[str, Any], candles: list[dict[str, float]]
) -> list[dict[str, Any]]:
    """Apply new closed 5m candles to one record and return newly found events."""
    if record.get("status") != "OPEN":
        return []

    now = time.time()
    if now - float(record.get("created_at", now)) > MAX_TRACKING_AGE_SECONDS:
        record["status"] = "EXPIRED"
        record["closed_at"] = now
        return [{"kind": "EXPIRED", "candle_time": int(now), "high": 0.0, "low": 0.0}]

    cursor = int(record.get("last_checked_candle_time", 0))
    first = int(record.get("first_candle_time", cursor + CANDLE_SECONDS))
    events: list[dict[str, Any]] = []

    if candles:
        oldest_available = int(float(candles[0]["time"]))
        expected_next = max(first, cursor + CANDLE_SECONDS)
        if oldest_available > expected_next:
            record["status"] = "DATA_GAP"
            record["closed_at"] = now
            return [{
                "kind": "DATA_GAP",
                "candle_time": now,
                "high": 0.0,
                "low": 0.0,
                "missing_from": expected_next,
                "available_from": oldest_available,
            }]

    for candle_index, candle in enumerate(candles):
        candle_time = int(float(candle["time"]))
        if candle_time < first or candle_time <= cursor:
            continue
        high = float(candle["high"])
        low = float(candle["low"])
        stop_touched = _is_stop_touched(
            record["direction"], low, high, float(record["stop"])
        )
        new_targets = _new_targets_touched(record, low, high)

        if stop_touched and new_targets:
            # A 5m OHLC candle cannot reveal which level was touched first.
            # Do not claim either a TP or a stop as the definitive result.
            record["status"] = "AMBIGUOUS"
            record["closed_at"] = candle_time + CANDLE_SECONDS
            event = _event(
                record, "AMBIGUOUS", candle,
                possible_targets=new_targets,
                stop=float(record["stop"]),
            )
            events.append(event)
            cursor = candle_time
            break

        if stop_touched:
            record["status"] = "STOP"
            record["closed_at"] = candle_time + CANDLE_SECONDS
            events.append(_event(
                record, "STOP", candle,
                stop=float(record["stop"]),
                previous_targets=list(record.get("targets_hit", [])),
            ))
            cursor = candle_time
            break

        if new_targets:
            record.setdefault("targets_hit", []).extend(new_targets)
            configured_targets = set(record.get("targets", {}))
            if configured_targets and configured_targets.issubset(set(record["targets_hit"])):
                final_target = max(
                    (int(name[2:]) for name in configured_targets if name.startswith("TP") and name[2:].isdigit()),
                    default=0,
                )
                record["status"] = f"TP{final_target}" if final_target else "COMPLETED"
                record["closed_at"] = candle_time + CANDLE_SECONDS
                events.append(_event(
                    record, "COMPLETED", candle,
                    targets=new_targets,
                    all_targets_hit=list(record["targets_hit"]),
                ))
                cursor = candle_time
                break
            events.append(_event(
                record, "TARGET", candle,
                targets=new_targets,
                all_targets_hit=list(record["targets_hit"]),
            ))

        # A target touch and a structural reversal on the same OHLC candle have
        # unknowable intrabar order. Record the target, but defer reversal logic
        # until a later completed candle to prevent contradictory same-candle alerts.
        if not new_targets and not record.get("invalidation_sent", False):
            if _reversal_confirmed(record, candles, candle_index):
                record["invalidation_sent"] = True
                record["reversal_warning_sent"] = True  # legacy compatibility
                record["status"] = "INVALIDATED"
                record["closed_at"] = candle_time + CANDLE_SECONDS
                events.append(_event(
                    record, "INVALIDATED", candle,
                    recommendation="EXIT_MANUALLY",
                    reason="two_closed_5m_closes_against_ema20_and_structure_break",
                    previous_targets=list(record.get("targets_hit", [])),
                ))
                cursor = candle_time
                break
            if not record.get("reversal_warning_sent", False):
                factors = _reversal_warning_factors(record, candles, candle_index)
                if factors:
                    record["reversal_warning_sent"] = True
                    events.append(_event(
                        record, "REVERSAL_WARNING", candle,
                        recommendation="REVIEW_EXIT",
                        factors=factors,
                        previous_targets=list(record.get("targets_hit", [])),
                    ))

        cursor = candle_time

    record["last_checked_candle_time"] = cursor
    record["last_activity_at"] = now
    return events


def format_tracking_event(record: dict[str, Any], event: dict[str, Any]) -> str:
    """Create a Telegram-ready HTML notification for a tracking event."""
    symbol = str(record.get("symbol", "UNKNOWN"))
    direction = str(record.get("direction", ""))
    source = str(record.get("source", "CONSENSUS"))
    source_label = "سیگنال اجماع" if source == "CONSENSUS" else "سناریوی رادار (سطوح تحلیلی)"
    entry = float(record.get("entry", 0))
    stop = float(record.get("stop", 0))
    targets = record.get("targets", {})
    hit_before = event.get("previous_targets", record.get("targets_hit", []))
    hit_text = "، ".join(hit_before) if hit_before else "هیچ تارگتی قبلاً ثبت نشده"
    high = float(event.get("high", 0))
    low = float(event.get("low", 0))

    def price(value: float) -> str:
        return f"{value:.10f}".rstrip("0").rstrip(".") if value < 1 else f"{value:.6f}".rstrip("0").rstrip(".")

    base = [
        "━━━━━━━━━━━━━━━━━━━━━━",
        f"💠 <b>{symbol}</b>  |  <b>{direction}</b>",
        f"نوع پیگیری: <b>{source_label}</b>",
        f"ورود مرجع: <code>{price(entry)}</code>  |  حدضرر: <code>{price(stop)}</code>",
    ]

    kind = event["kind"]
    if kind == "TARGET":
        names = "، ".join(event.get("targets", []))
        target_values = " | ".join(
            f"{name}: <code>{price(float(targets[name]))}</code>"
            for name in event.get("targets", []) if name in targets
        )
        title = f"🎯 <b>برخورد قیمت با {names}</b>"
        detail = [target_values, f"تارگت‌های تأییدشده قبلی/فعلی: <b>{'، '.join(event.get('all_targets_hit', []))}</b>"]
    elif kind == "STOP":
        title = "🛑 <b>حد ضرر لمس شد</b>"
        detail = [f"تارگت‌های قبلاً لمس‌شده: <b>{hit_text}</b>"]
    elif kind == "AMBIGUOUS":
        possible = "، ".join(event.get("possible_targets", []))
        title = "⚠️ <b>نتیجه این کندل قطعی نیست</b>"
        detail = [
            f"در یک کندل ۵ دقیقه‌ای هم حدضرر و هم سطح {possible} لمس شده‌اند.",
            "ترتیب برخورد از اطلاعات OHLC مشخص نیست؛ بنابراین برد یا باخت قطعی اعلام نمی‌شود.",
        ]
    elif kind == "COMPLETED":
        title = "🏁 <b>تمام اهداف سناریو لمس شدند</b>"
        detail = [f"اهداف ثبت‌شده: <b>{'، '.join(event.get('all_targets_hit', []))}</b>"]
    elif kind == "INVALIDATED":
        title = "🚨 <b>سیگنال باطل شد — برگشت تأیید شد؛ پیشنهاد خروج</b>"
        detail = [
            "دو کندل بسته‌شده ۵ دقیقه‌ای در خلاف جهت معامله، ماندن قیمت آن‌سوی EMA20 و شکست ساختار نزدیک را تأیید کرده‌اند.",
            "🔴 <b>پیشنهاد ربات: از معامله خارج شوید یا دست‌کم خروج را جدی بررسی کنید.</b>",
            "این هشدار فقط اطلاع‌رسانی است؛ ربات هیچ سفارش خرید یا فروشی اجرا نمی‌کند.",
        ]
    elif kind == "REVERSAL_WARNING":
        title = "⚠️ <b>هشدار اولیه برگشت بازار</b>"
        labels = {
            "ema20_breach": "بسته‌شدن قیمت در سمت مخالف EMA20",
            "rsi_weakness": "ضعف RSI در خلاف جهت سیگنال",
            "micro_structure_break": "شکست کف/سقف کوتاه‌مدت",
            "adverse_volume": "کندل مخالف با حجم بالاتر از میانگین",
            "momentum_flip": "دو حرکت پیاپی مومنتوم در خلاف جهت",
        }
        reasons = [labels.get(str(item), str(item)) for item in event.get("factors", [])]
        detail = [
            "نشانه‌های مشاهده‌شده: " + ("؛ ".join(reasons) if reasons else "ضعف هم‌زمان چند عامل کوتاه‌مدت"),
            "🔎 <b>پیشنهاد: شرایط خروج یا کاهش ریسک را بررسی کن.</b>",
            "این هشدار اولیه است، نه تأیید قطعی برگشت؛ حد ضرر اصلی همچنان معیار حفاظتی باقی می‌ماند.",
            "ربات هیچ سفارشی ثبت یا معامله‌ای را نمی‌بندد.",
        ]
    elif kind == "DATA_GAP":
        title = "⚠️ <b>وقفه در داده‌های پیگیری</b>"
        detail = [
            "بخشی از کندل‌های لازم در دسترس نبود؛ نمی‌توان با اطمینان گفت حدضرر یا تارگت لمس شده است.",
            "این پیگیری برای جلوگیری از اعلام نتیجه اشتباه متوقف شد.",
        ]
    elif kind == "EXPIRED":
        title = "⌛ <b>پایش سیگنال منقضی شد</b>"
        detail = ["پس از ۷ روز نتیجه نهایی ثبت نشده بود؛ پیگیری خودکار متوقف شد."]
    else:
        title = "ℹ️ <b>به‌روزرسانی پیگیری سیگنال</b>"
        detail = []

    # Distinguish price-level tracking from market-structure warnings.
    if kind in {"REVERSAL_WARNING", "INVALIDATED"}:
        detail.append("این هشدار از داده‌های بازار استخراج شده و به‌معنای اجرای سفارش نیست.")
    elif source == "RADAR":
        detail.append("این گزارش فقط لمس سطوح سناریوی رادار را نشان می‌دهد و سود/زیان معامله واقعی نیست.")
    else:
        detail.append("این گزارش لمس سطح قیمت را نشان می‌دهد، نه اجرای واقعی سفارش یا سود تحقق‌یافته.")

    if event.get("source") == "LIVE_TICKER" and event.get("price") is not None:
        detail.append(f"قیمت لحظه‌ای مشاهده‌شده: <code>{price(float(event['price']))}</code>")
    elif kind not in {"EXPIRED", "DATA_GAP"}:
        detail.append(f"بازه کندل ۵ دقیقه‌ای: کف <code>{price(low)}</code> تا سقف <code>{price(high)}</code>")
    return "\n".join([*base[:3], title, *base[3:], *detail, "━━━━━━━━━━━━━━━━━━━━━━"])


def _queue_event_once(record: dict[str, Any], event: dict[str, Any]) -> bool:
    """Queue each tracker transition once, even after workflow restarts."""
    kind = str(event.get("kind", "UNKNOWN")).upper()
    candle_time = int(event.get("candle_time", 0) or 0)
    targets = ",".join(sorted(event.get("targets", event.get("possible_targets", []))))
    key = f"{kind}:{candle_time}:{targets}"
    seen = record.setdefault("notified_event_keys", [])
    pending = record.setdefault("pending_events", [])
    if key in seen or any(item.get("event_key") == key for item in pending):
        return False
    # Persist the key before delivery. A queued item remains retryable until sent.
    pending.append({"event": event, "message": format_tracking_event(record, event), "event_key": key})
    seen.append(key)
    if len(seen) > 200:
        del seen[:-200]
    return True


def _send_one_digest(records: list[dict[str, Any]], send_message: Callable[[str], None]) -> tuple[int, int]:
    """Send at most one Telegram message per monitoring cycle to avoid 429 bursts."""
    max_chars = 3600
    selected: list[tuple[dict[str, Any], dict[str, Any]]] = []
    global_event_keys: set[str] = set()
    parts: list[str] = ["📡 <b>KCEX | گزارش تجمیعی پایش سیگنال‌ها</b>"]
    for record in records:
        if str(record.get("source", "CONSENSUS")).upper() != "CONSENSUS":
            continue
        pending = record.setdefault("pending_events", [])
        # Clean duplicate items left by earlier runs before batching.
        unique_pending = []
        local_keys = set()
        for item in pending:
            ev = item.get("event", {})
            ev_kind = str(ev.get("kind", "UNKNOWN")).upper()
            ev_time = int(ev.get("candle_time", 0) or 0)
            ev_targets = ",".join(sorted(ev.get("targets", ev.get("possible_targets", []))))
            ev_key = str(item.get("event_key") or f"{ev_kind}:{ev_time}:{ev_targets}")
            global_key = f"{record.get('symbol')}:{record.get('direction')}:{ev_key}"
            if ev_key in local_keys or global_key in global_event_keys:
                continue
            local_keys.add(ev_key)
            global_event_keys.add(global_key)
            item["event_key"] = ev_key
            unique_pending.append(item)
        record["pending_events"] = pending = unique_pending
        for item in pending:
            message = str(item.get("message", ""))
            block = message
            candidate = "\n\n".join(parts + [block])
            if len(candidate) > max_chars:
                break
            parts.append(block)
            selected.append((record, item))
        if sum(len(x) for x in parts) >= max_chars:
            break
    if not selected:
        return 0, 0
    try:
        send_message("\n\n".join(parts))
    except Exception as exc:
        # Telegram flood control is a deferred delivery, not a failed market scan.
        if exc.__class__.__name__ == "TelegramRateLimitError":
            print(f"TRACKER TELEGRAM DEFERRED | retry_after={getattr(exc, 'retry_after', 0)}s queued={len(selected)}")
            return 0, 0
        print(f"TRACKER TELEGRAM ERROR | {type(exc).__name__}: {exc}")
        return 0, 1
    for record, item in selected:
        try:
            record["pending_events"].remove(item)
        except ValueError:
            pass
        record["last_activity_at"] = time.time()
    print(f"TRACKER DIGEST SENT | events={len(selected)} remaining={sum(len(r.get('pending_events', [])) for r in records)}")
    return len(selected), 0


def monitor_tracked_signals(
    client: Any,
    state: dict[str, Any],
    contracts: dict[str, dict[str, Any]],
    send_message: Callable[[str], None],
) -> tuple[int, int]:
    """Monitor live prices every worker cycle and structure on each new 5m close.

    Consensus signals only are treated as tracked trades. Current ticker prices
    allow SL/TP notifications between 5-minute candle closes; closed 5m candles
    validate structural invalidation. Radar watch ideas are excluded.
    """
    from kcex_client import normalize_ticker

    records = state.setdefault("tracked_signals", [])
    tracked_sources = {"CONSENSUS"}
    open_records = [
        item for item in records
        if item.get("status") == "OPEN"
        and str(item.get("source", "CONSENSUS")).upper() in tracked_sources
        and item.get("symbol")
    ]
    open_symbols = sorted({str(item["symbol"]) for item in open_records})
    errors = 0
    event_count = 0
    now = time.time()

    # One public ticker request supplies current last prices for every open symbol.
    prices: dict[str, float] = {}
    if open_symbols and hasattr(client, "get_tickers"):
        try:
            for raw in client.get_tickers():
                item = normalize_ticker(raw)
                if item and item.get("last_price") is not None:
                    prices[item["symbol"]] = float(item["last_price"])
        except Exception as exc:
            errors += 1
            print(f"TRACKER TICKER ERROR | {type(exc).__name__}: {exc}")

    # First process real-time snapshots. A current price beyond SL/TP is alerted
    # without waiting for the next 5-minute candle to close.
    for record in open_records:
        symbol = str(record.get("symbol"))
        current = prices.get(symbol)
        if current is None:
            continue
        for event in advance_live_price(record, current, now):
            if _queue_event_once(record, event):
                event_count += 1

    # Only download 5m candles when a new one is expected to be closed.
    candles_by_symbol: dict[str, list[dict[str, float]]] = {}
    expected_by_symbol: dict[str, int] = {}
    active_after_live = [item for item in open_records if item.get("status") == "OPEN"]
    for record in active_after_live:
        symbol = str(record.get("symbol"))
        cursor = int(record.get("last_checked_candle_time", 0))
        first = int(record.get("first_candle_time", cursor + CANDLE_SECONDS))
        expected_next = max(first, cursor + CANDLE_SECONDS)
        if now < expected_next + CANDLE_SECONDS:
            continue
        contract = contracts.get(symbol)
        stored_symbol = str(record.get("api_symbol") or symbol)
        api_symbol = str((contract or {}).get("_api_symbol", stored_symbol))
        expected_by_symbol[symbol] = expected_next
        try:
            candles_by_symbol[symbol] = client.get_klines(
                api_symbol, "Min5", max(80, int(config.KLINE_LIMIT))
            )
            time.sleep(config.REQUEST_DELAY_SECONDS)
        except Exception as exc:
            errors += 1
            print(f"TRACKER KLINE ERROR | {symbol}: {type(exc).__name__}: {exc}")

    for record in active_after_live:
        candles = candles_by_symbol.get(str(record.get("symbol")))
        if not candles or record.get("status") != "OPEN":
            continue
        found = advance_tracking_record(record, candles)
        for event in found:
            if _queue_event_once(record, event):
                event_count += 1

    # Deliver a single digest per cycle. Remaining events stay persisted for the next run.
    _sent, delivery_errors = _send_one_digest(records, send_message)
    errors += delivery_errors

    if event_count or any(item.get("pending_events") for item in records):
        print(
            f"TRACKER UPDATE | new_events={event_count} "
            f"open={sum(r.get('status') == 'OPEN' for r in records)} "
            f"live_prices={len(prices)}"
        )
    return event_count, errors
