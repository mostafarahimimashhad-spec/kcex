"""Configuration for the read-only KCEX futures signal scanner."""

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


# KCEX's public futures site has been observed using this FAPI route.
# API_BASES can be overridden in GitHub Actions if KCEX changes its gateway.
API_BASES = [
    x.strip().rstrip("/")
    for x in os.getenv(
        "KCEX_API_BASES",
        "https://www.kcex.com/fapi/v1,https://api.kcex.com/api/v1",
    ).split(",")
    if x.strip()
]

TELEGRAM_TOKEN = os.getenv("TELEGRAM_TOKEN", "").strip()
TELEGRAM_CHAT_ID = os.getenv("TELEGRAM_CHAT_ID", "").strip()

MIN_24H_TURNOVER_USDT = env_float("MIN_24H_TURNOVER_USDT", 1_000_000.0)
LONG_EXTREME_CHANGE_PCT = env_float("LONG_EXTREME_CHANGE_PCT", 100.0)
SHORT_EXTREME_CHANGE_PCT = env_float("SHORT_EXTREME_CHANGE_PCT", -50.0)
MIN_CONSENSUS_PCT = env_float("MIN_CONSENSUS_PCT", 80.0)
MIN_VOTE_COVERAGE_PCT = env_float("MIN_VOTE_COVERAGE_PCT", 70.0)
SIGNAL_COOLDOWN_MINUTES = env_int("SIGNAL_COOLDOWN_MINUTES", 60)
MAX_SIGNALS_PER_SCAN = env_int("MAX_SIGNALS_PER_SCAN", 5)
KLINE_LIMIT = env_int("KLINE_LIMIT", 220)
HTTP_TIMEOUT_SECONDS = env_int("HTTP_TIMEOUT_SECONDS", 20)
REQUEST_DELAY_SECONDS = env_float("REQUEST_DELAY_SECONDS", 0.18)

# This allowlist is deliberately conservative. Add/remove symbols with the
# RELIABLE_BASES GitHub Actions variable (comma-separated). Only USDT perps
# whose base asset is in this list are eligible for analysis.
_DEFAULT_RELIABLE_BASES = (
    "BTC,ETH,BNB,SOL,XRP,ADA,DOGE,TRX,LINK,AVAX,DOT,LTC,BCH,UNI,NEAR,APT,"
    "ARB,OP,ATOM,SUI,TON,ETC,FIL,ICP,INJ,RENDER,TAO,AAVE,SEI,TIA,FET,HBAR,"
    "VET,XLM,PEPE,SHIB,ENA,PENDLE,JUP,WIF,CRV,SAND,MANA,ONDO,IMX,STX,"
    "MKR,COMP,FTM,ALGO,EOS,XTZ,THETA,KAS,AR,ARKM,NOT,ORDI,1000SHIB,1000PEPE"
)
RELIABLE_BASES = {
    item.strip().upper()
    for item in os.getenv("RELIABLE_BASES", _DEFAULT_RELIABLE_BASES).split(",")
    if item.strip()
}

STATE_FILE = os.getenv("STATE_FILE", "state.json")

# Vote weights add up to 100. ATR is used for volatility checks and risk levels,
# not as a directional vote.
VOTE_WEIGHTS = {
    "swing_levels": 8,
    "support_resistance": 8,
    "rsi": 6,
    "macd": 7,
    "ema": 8,
    "bollinger": 5,
    "volume": 6,
    "market_structure": 10,
    "multi_timeframe": 10,
    "divergence": 5,
    "candlestick": 5,
    "funding": 5,
    "open_interest": 5,
    "vwap": 7,
    "momentum": 5,
}

assert sum(VOTE_WEIGHTS.values()) == 100
