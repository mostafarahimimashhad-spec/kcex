"""Configuration for the read-only KCEX futures signal scanner."""

from __future__ import annotations

import os


def env_float(name: str, default: float) -> float:
    try:
        return float(os.getenv(name, str(default)))
    except (TypeError, ValueError):
        return default


def env_int(name: str, default: int) -> int:
    try:
        return int(os.getenv(name, str(default)))
    except (TypeError, ValueError):
        return default


# Public market-data gateways only. These endpoints are read-only and are not
# authenticated order/trading APIs. Override only after independently testing.
API_BASES = [
    item.strip().rstrip("/")
    for item in os.getenv(
        "KCEX_API_BASES",
        "https://www.kcex.com/fapi/v1,https://api.kcex.com/api/v1",
    ).split(",")
    if item.strip()
]

TELEGRAM_TOKEN = os.getenv("TELEGRAM_TOKEN", "").strip()
TELEGRAM_CHAT_ID = os.getenv("TELEGRAM_CHAT_ID", "").strip()

MIN_24H_TURNOVER_USDT = env_float("MIN_24H_TURNOVER_USDT", 1_000_000.0)
LONG_EXTREME_CHANGE_PCT = env_float("LONG_EXTREME_CHANGE_PCT", 100.0)
SHORT_EXTREME_CHANGE_PCT = env_float("SHORT_EXTREME_CHANGE_PCT", -50.0)
MIN_CONSENSUS_PCT = env_float("MIN_CONSENSUS_PCT", 74.0)
MIN_VOTE_COVERAGE_PCT = env_float("MIN_VOTE_COVERAGE_PCT", 58.0)
SIGNAL_COOLDOWN_MINUTES = env_int("SIGNAL_COOLDOWN_MINUTES", 60)

# Independent extreme-mover radar. It creates watch/trigger alerts only and
# never changes the original consensus votes or the original SL/TP formula.
DISCOVERY_MIN_SCORE = env_float("DISCOVERY_MIN_SCORE", 76.0)
DISCOVERY_BREAKOUT_MIN_SCORE = env_float("DISCOVERY_BREAKOUT_MIN_SCORE", 82.0)
DISCOVERY_MIN_CONFIRMATIONS = env_int("DISCOVERY_MIN_CONFIRMATIONS", 4)
DISCOVERY_COOLDOWN_MINUTES = env_int("DISCOVERY_COOLDOWN_MINUTES", 120)
MAX_DISCOVERY_ALERTS_PER_SCAN = env_int("MAX_DISCOVERY_ALERTS_PER_SCAN", 4)

# 0 means unlimited. Crucially, a signal cap never stops market scanning.
MAX_SIGNALS_PER_SCAN = env_int("MAX_SIGNALS_PER_SCAN", 0)
KLINE_LIMIT = env_int("KLINE_LIMIT", 220)
HTTP_TIMEOUT_SECONDS = env_int("HTTP_TIMEOUT_SECONDS", 20)
REQUEST_DELAY_SECONDS = env_float("REQUEST_DELAY_SECONDS", 0.20)
TELEGRAM_SEND_DELAY_SECONDS = env_float("TELEGRAM_SEND_DELAY_SECONDS", 0.40)
MAX_ATR_PCT = env_float("MAX_ATR_PCT", 12.0)
MAX_STOP_RISK_PCT = env_float("MAX_STOP_RISK_PCT", 8.0)
MIN_STOP_ATR_MULT = env_float("MIN_STOP_ATR_MULT", 0.80)
MAX_STOP_ATR_MULT = env_float("MAX_STOP_ATR_MULT", 3.20)
STOP_STRUCTURE_BUFFER_ATR = env_float("STOP_STRUCTURE_BUFFER_ATR", 0.25)
MIN_TP1_ROOM_R = env_float("MIN_TP1_ROOM_R", 1.00)
MIN_5M_VOLUME_RATIO = env_float("MIN_5M_VOLUME_RATIO", 1.05)
MAX_EMA20_EXTENSION_ATR = env_float("MAX_EMA20_EXTENSION_ATR", 2.80)
REQUIRE_1H_TREND = os.getenv("REQUIRE_1H_TREND", "false").lower() == "true"
REQUIRE_5M_CONFIRMATION = os.getenv("REQUIRE_5M_CONFIRMATION", "false").lower() == "true"
REQUIRE_VOLUME_CONFIRMATION = os.getenv("REQUIRE_VOLUME_CONFIRMATION", "false").lower() == "true"

# Conservative informational leverage suggestion; no leverage is applied by
# the program. Extreme 24h movers or very high ATR receive the lowest tier.
LEVERAGE_EXTREME = env_int("LEVERAGE_EXTREME", 2)
LEVERAGE_HIGH_VOL = env_int("LEVERAGE_HIGH_VOL", 2)
LEVERAGE_MEDIUM_VOL = env_int("LEVERAGE_MEDIUM_VOL", 3)
LEVERAGE_LOW_VOL = env_int("LEVERAGE_LOW_VOL", 5)
ATR_HIGH_VOL_PCT = env_float("ATR_HIGH_VOL_PCT", 3.0)
ATR_MEDIUM_VOL_PCT = env_float("ATR_MEDIUM_VOL_PCT", 1.5)

STATE_FILE = os.getenv("STATE_FILE", "state.json")

# The 15-vote model is preserved; swing-high/low and support/resistance
# receive greater weight to emphasize structural price levels.
VOTE_WEIGHTS = {
    "swing_levels": 10,
    "support_resistance": 12,
    "rsi": 5,
    "macd": 6,
    "ema": 7,
    "bollinger": 4,
    "volume": 5,
    "market_structure": 10,
    "multi_timeframe": 10,
    "divergence": 5,
    "candlestick": 5,
    "funding": 5,
    "open_interest": 5,
    "vwap": 7,
    "momentum": 4,
}

assert sum(VOTE_WEIGHTS.values()) == 100
