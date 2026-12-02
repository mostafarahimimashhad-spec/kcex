"""Configuration for the read-only, multi-factor KCEX futures scanner."""

from __future__ import annotations

import os


def env_float(name: str, default: float) -> float:
    try:
        value = float(os.getenv(name, str(default)))
        return value if value == value and abs(value) != float("inf") else default
    except (TypeError, ValueError):
        return default


def env_int(name: str, default: int) -> int:
    try:
        return int(os.getenv(name, str(default)))
    except (TypeError, ValueError):
        return default


def env_bool(name: str, default: bool) -> bool:
    return os.getenv(name, str(default)).strip().lower() in {"1", "true", "yes", "on"}


# Public, read-only KCEX market-data gateways. No order routes are used.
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

# Universe and scheduling.
MIN_24H_TURNOVER_USDT = env_float("MIN_24H_TURNOVER_USDT", 1_000_000.0)
LONG_EXTREME_CHANGE_PCT = env_float("LONG_EXTREME_CHANGE_PCT", 100.0)
SHORT_EXTREME_CHANGE_PCT = env_float("SHORT_EXTREME_CHANGE_PCT", -50.0)
KLINE_LIMIT = env_int("KLINE_LIMIT", 220)
HTTP_TIMEOUT_SECONDS = env_int("HTTP_TIMEOUT_SECONDS", 18)
REQUEST_DELAY_SECONDS = env_float("REQUEST_DELAY_SECONDS", 0.15)
TELEGRAM_SEND_DELAY_SECONDS = env_float("TELEGRAM_SEND_DELAY_SECONDS", 0.35)
# Hard cap: one complete scan can never send more than four market alerts.
# A legacy value of 0 previously meant unlimited; it now maps to the safe cap of 4.
_raw_max_signals = env_int("MAX_SIGNALS_PER_SCAN", 4)
MAX_SIGNALS_PER_SCAN = min(4, max(1, _raw_max_signals if _raw_max_signals > 0 else 4))
SIGNAL_COOLDOWN_MINUTES = env_int("SIGNAL_COOLDOWN_MINUTES", 60)
MONITOR_INTERVAL_SECONDS = max(30, env_int("MONITOR_INTERVAL_SECONDS", 300))
SCAN_INTERVAL_SECONDS = max(300, env_int("SCAN_INTERVAL_SECONDS", 1800))
# Optional finite runtime for hosted runners; 0 means run continuously (VPS/Docker).
WORKER_MAX_RUNTIME_SECONDS = max(0, env_int("WORKER_MAX_RUNTIME_SECONDS", 0))

# Main engine: 15 legacy technical votes are retained as one input, not as the
# sole gate. The composite engine dynamically renormalizes missing data.
MIN_CONSENSUS_PCT = env_float("MIN_CONSENSUS_PCT", 70.0)
MIN_VOTE_COVERAGE_PCT = env_float("MIN_VOTE_COVERAGE_PCT", 70.0)
MIN_BASE_COVERAGE_FOR_SIGNAL = env_float("MIN_BASE_COVERAGE_FOR_SIGNAL", 65.0)
MIN_COMPOSITE_COVERAGE_PCT = env_float("MIN_COMPOSITE_COVERAGE_PCT", 70.0)

# One master ballot (weights sum to 100). The 15 legacy indicators share 30;
# remaining vote weight is split across independent professional evidence families.
COMPOSITE_SECTION_WEIGHTS = {
    "indicators": 30.0,
    "market_structure": 15.0,
    "multi_timeframe": 15.0,
    "smc": 15.0,
    "flow": 10.0,
    "derivatives": 5.0,
    "quant_momentum": 10.0,
}
COMPOSITE_BIAS_THRESHOLD = env_float("COMPOSITE_BIAS_THRESHOLD", 0.20)
# Explicit indicator-vote gate: directional support is measured against all valid
# configured vote weight, while agreement excludes neutral votes.
MIN_DIRECTIONAL_VOTE_WEIGHT_PCT = env_float("MIN_DIRECTIONAL_VOTE_WEIGHT_PCT", 50.0)
MIN_INDICATOR_AGREEMENT_PCT = env_float("MIN_INDICATOR_AGREEMENT_PCT", 70.0)
MIN_SUPPORTING_INDICATOR_VOTES = env_int("MIN_SUPPORTING_INDICATOR_VOTES", 6)
BASE_ENGINE_WEIGHT = env_float("BASE_ENGINE_WEIGHT", 0.55)
PROFESSIONAL_ENGINE_WEIGHT = env_float("PROFESSIONAL_ENGINE_WEIGHT", 0.45)

# Independent factor families. These weights are normalized over available
# families, so unavailable endpoints never become fabricated neutral votes.
PRO_GROUP_WEIGHTS = {
    "regime": env_float("PRO_WEIGHT_REGIME", 10.0),
    "structure": env_float("PRO_WEIGHT_STRUCTURE", 18.0),
    "smc": env_float("PRO_WEIGHT_SMC", 16.0),
    "quant": env_float("PRO_WEIGHT_QUANT", 16.0),
    "flow": env_float("PRO_WEIGHT_FLOW", 18.0),
    "derivatives": env_float("PRO_WEIGHT_DERIVATIVES", 10.0),
    "momentum": env_float("PRO_WEIGHT_MOMENTUM", 12.0),
}
PRO_MIN_COVERAGE_PCT = env_float("PRO_MIN_COVERAGE_PCT", 50.0)
MIN_PRO_GROUP_ALIGNMENT_PCT = env_float("MIN_PRO_GROUP_ALIGNMENT_PCT", 65.0)
MIN_PRO_SUPPORTING_GROUPS = env_int("MIN_PRO_SUPPORTING_GROUPS", 2)
PRO_ANALYSIS_ENABLED = env_bool("PRO_ANALYSIS_ENABLED", True)

# Entry timing filters are intentionally soft. The professional engine handles
# confluence; only severe extension / invalid data are hard rejects.
MAX_ATR_PCT = env_float("MAX_ATR_PCT", 14.0)
MAX_STOP_RISK_PCT = env_float("MAX_STOP_RISK_PCT", 9.0)
MIN_STOP_ATR_MULT = env_float("MIN_STOP_ATR_MULT", 0.75)
MAX_STOP_ATR_MULT = env_float("MAX_STOP_ATR_MULT", 3.40)
STOP_STRUCTURE_BUFFER_ATR = env_float("STOP_STRUCTURE_BUFFER_ATR", 0.25)
MIN_TP1_ROOM_R = env_float("MIN_TP1_ROOM_R", 1.40)
MIN_5M_VOLUME_RATIO = env_float("MIN_5M_VOLUME_RATIO", 1.05)
MAX_EMA20_EXTENSION_ATR = env_float("MAX_EMA20_EXTENSION_ATR", 3.80)
REQUIRE_1H_TREND = env_bool("REQUIRE_1H_TREND", False)
REQUIRE_5M_CONFIRMATION = env_bool("REQUIRE_5M_CONFIRMATION", False)
REQUIRE_VOLUME_CONFIRMATION = env_bool("REQUIRE_VOLUME_CONFIRMATION", False)

# Radar is a research/watchlist layer only. It is not a position and is not
# attached to the TP/SL tracker.
DISCOVERY_MIN_SCORE = env_float("DISCOVERY_MIN_SCORE", 78.0)
DISCOVERY_BREAKOUT_MIN_SCORE = env_float("DISCOVERY_BREAKOUT_MIN_SCORE", 82.0)
DISCOVERY_MIN_CONFIRMATIONS = env_int("DISCOVERY_MIN_CONFIRMATIONS", 4)
DISCOVERY_COOLDOWN_MINUTES = env_int("DISCOVERY_COOLDOWN_MINUTES", 90)
MAX_DISCOVERY_ALERTS_PER_SCAN = max(0, env_int("MAX_DISCOVERY_ALERTS_PER_SCAN", 1))  # watch-only alerts; share the global four-message cap
RADAR_WATCH_TTL_HOURS = env_float("RADAR_WATCH_TTL_HOURS", 36.0)
MAX_RADAR_WATCHLIST = env_int("MAX_RADAR_WATCHLIST", 250)

# Both data sources are used: KCEX-native public market data first, plus a
# clearly labelled external Binance USD-M futures reference when available.
NATIVE_FLOW_MAX_SYMBOLS_PER_SCAN = env_int("NATIVE_FLOW_MAX_SYMBOLS_PER_SCAN", 20)
EXTERNAL_FLOW_ENABLED = env_bool("EXTERNAL_FLOW_ENABLED", True)
EXTERNAL_FLOW_MAX_SYMBOLS_PER_SCAN = env_int("EXTERNAL_FLOW_MAX_SYMBOLS_PER_SCAN", 12)
EXTERNAL_FLOW_BASE = os.getenv("EXTERNAL_FLOW_BASE", "https://fapi.binance.com").strip().rstrip("/")
EXTERNAL_FLOW_TIMEOUT_SECONDS = env_int("EXTERNAL_FLOW_TIMEOUT_SECONDS", 7)
EXTERNAL_FLOW_MAX_AGE_SECONDS = env_int("EXTERNAL_FLOW_MAX_AGE_SECONDS", 600)
EXTERNAL_AGG_TRADES_LIMIT = env_int("EXTERNAL_AGG_TRADES_LIMIT", 500)
MIN_ORDERFLOW_TRADES = env_int("MIN_ORDERFLOW_TRADES", 10)

# Informational leverage only; no leverage or orders are ever sent to KCEX.
LEVERAGE_EXTREME = env_int("LEVERAGE_EXTREME", 2)
LEVERAGE_HIGH_VOL = env_int("LEVERAGE_HIGH_VOL", 2)
LEVERAGE_MEDIUM_VOL = env_int("LEVERAGE_MEDIUM_VOL", 3)
LEVERAGE_LOW_VOL = env_int("LEVERAGE_LOW_VOL", 5)
ATR_HIGH_VOL_PCT = env_float("ATR_HIGH_VOL_PCT", 3.0)
ATR_MEDIUM_VOL_PCT = env_float("ATR_MEDIUM_VOL_PCT", 1.5)

STATE_FILE = os.getenv("STATE_FILE", "state.json")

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

assert abs(sum(VOTE_WEIGHTS.values()) - 100.0) < 1e-9
assert abs(sum(PRO_GROUP_WEIGHTS.values()) - 100.0) < 1e-9
assert abs(sum(COMPOSITE_SECTION_WEIGHTS.values()) - 100.0) < 1e-9
