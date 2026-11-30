"""Read-only public market-data client for KCEX futures.

No API keys and no order endpoints are used.
"""

from __future__ import annotations

import json
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

import config


class KcexAPIError(RuntimeError):
    pass


class KcexClient:
    def __init__(self) -> None:
        self.bases = config.API_BASES
        self.last_base = ""

    def _get(self, path: str, params: dict[str, Any] | None = None) -> Any:
        errors: list[str] = []
        for base in self.bases:
            url = base + path
            if params:
                query = urllib.parse.urlencode(params)
                url = f"{url}?{query}"
            request = urllib.request.Request(
                url,
                headers={
                    "User-Agent": "KCEX-Futures-Signal-Scanner/1.0",
                    "Accept": "application/json",
                },
                method="GET",
            )
            try:
                with urllib.request.urlopen(
                    request, timeout=config.HTTP_TIMEOUT_SECONDS
                ) as response:
                    raw = response.read().decode("utf-8", "replace")
                    payload = json.loads(raw)
                if isinstance(payload, dict) and payload.get("success") is False:
                    raise KcexAPIError(
                        f"KCEX API rejected {path}: "
                        f"code={payload.get('code')} "
                        f"message={payload.get('message') or payload.get('msg')}"
                    )
                self.last_base = base
                return payload
            except urllib.error.HTTPError as exc:
                body = exc.read().decode("utf-8", "replace")[:250]
                errors.append(f"{base}{path}: HTTP {exc.code} {body}")
                # A 404 can mean this gateway does not expose the route; try
                # the next configured public gateway. Do not hide 403/429.
                if exc.code not in (404,):
                    raise KcexAPIError(errors[-1]) from exc
            except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as exc:
                errors.append(f"{base}{path}: {type(exc).__name__}: {exc}")
        raise KcexAPIError(" | ".join(errors) or f"No API base configured for {path}")

    @staticmethod
    def _unwrap(payload: Any) -> Any:
        if isinstance(payload, dict) and "data" in payload:
            return payload["data"]
        return payload

    def get_contracts(self) -> list[dict[str, Any]]:
        payload = self._unwrap(self._get("/contract/detail"))
        if isinstance(payload, dict):
            if isinstance(payload.get("list"), list):
                payload = payload["list"]
            elif isinstance(payload.get("contracts"), list):
                payload = payload["contracts"]
            else:
                payload = [payload]
        if not isinstance(payload, list):
            raise KcexAPIError(f"Unexpected contracts response: {str(payload)[:300]}")
        return [row for row in payload if isinstance(row, dict)]

    def get_tickers(self) -> list[dict[str, Any]]:
        payload = self._unwrap(self._get("/contract/ticker"))
        if isinstance(payload, dict):
            if "symbol" in payload:
                payload = [payload]
            else:
                converted = []
                for symbol, value in payload.items():
                    if isinstance(value, dict):
                        item = dict(value)
                        item.setdefault("symbol", symbol)
                        converted.append(item)
                payload = converted
        if not isinstance(payload, list):
            raise KcexAPIError(f"Unexpected ticker response: {str(payload)[:300]}")
        return [row for row in payload if isinstance(row, dict)]

    def get_klines(self, symbol: str, interval: str, limit: int) -> list[dict[str, float]]:
        """Fetch candles and normalize KCEX/MEXC-style columnar responses."""
        interval_seconds = {"Min5": 300, "Min15": 900, "Min60": 3600}[interval]
        now = int(time.time())
        start = now - interval_seconds * (limit + 3)
        path = f"/contract/kline/{urllib.parse.quote(symbol, safe='_')}"
        payload = self._unwrap(
            self._get(path, {"interval": interval, "start": start, "end": now})
        )

        rows: list[dict[str, float]] = []
        if isinstance(payload, dict) and all(
            key in payload for key in ("time", "open", "high", "low", "close")
        ):
            arrays = [payload.get(key, []) for key in ("time", "open", "high", "low", "close")]
            volume = payload.get("vol", payload.get("volume", []))
            count = min(len(a) for a in arrays)
            for i in range(count):
                rows.append({
                    "time": float(arrays[0][i]),
                    "open": float(arrays[1][i]),
                    "high": float(arrays[2][i]),
                    "low": float(arrays[3][i]),
                    "close": float(arrays[4][i]),
                    "volume": float(volume[i]) if i < len(volume) else 0.0,
                })
        elif isinstance(payload, list):
            for item in payload:
                try:
                    if isinstance(item, dict):
                        row = {
                            "time": float(item.get("time", item.get("t"))),
                            "open": float(item.get("open", item.get("o"))),
                            "high": float(item.get("high", item.get("h"))),
                            "low": float(item.get("low", item.get("l"))),
                            "close": float(item.get("close", item.get("c"))),
                            "volume": float(item.get("vol", item.get("volume", item.get("v", 0)))),
                        }
                    elif isinstance(item, list) and len(item) >= 6:
                        row = {
                            "time": float(item[0]),
                            "open": float(item[1]),
                            "high": float(item[2]),
                            "low": float(item[3]),
                            "close": float(item[4]),
                            "volume": float(item[5]),
                        }
                    else:
                        continue
                    rows.append(row)
                except (TypeError, ValueError):
                    continue
        else:
            raise KcexAPIError(f"Unexpected kline response for {symbol}: {str(payload)[:300]}")

        # KCEX/MEXC-style API timestamps are seconds. Convert ms if needed.
        for row in rows:
            if row["time"] > 10_000_000_000:
                row["time"] /= 1000.0
        rows.sort(key=lambda row: row["time"])

        # Drop the currently forming candle; only completed candles vote.
        rows = [row for row in rows if row["time"] + interval_seconds <= now]
        if len(rows) < 80:
            raise KcexAPIError(
                f"Only {len(rows)} completed {interval} candles for {symbol}; at least 80 required"
            )
        return rows[-limit:]


def number(row: dict[str, Any], *keys: str, default: float | None = None) -> float | None:
    for key in keys:
        value = row.get(key)
        if value is None or value == "":
            continue
        try:
            return float(value)
        except (TypeError, ValueError):
            continue
    return default


def normalize_change_pct(ticker: dict[str, Any]) -> float | None:
    value = number(ticker, "riseFallRate", "priceChangePercent", "changePercent")
    if value is None:
        return None
    # KCEX/MEXC-style riseFallRate is a fraction (0.01 = 1%). Some gateways
    # return percent values directly, so preserve values clearly in percent.
    return value * 100.0 if abs(value) <= 2.0 else value


def normalize_ticker(ticker: dict[str, Any]) -> dict[str, Any] | None:
    symbol = str(ticker.get("symbol", "")).upper()
    if not symbol:
        return None
    turnover = number(
        ticker,
        "amount24", "quoteVolume", "quote_volume", "turnover24", "turnover",
    )
    # Do not substitute volume24: that field is contract quantity, not USDT.
    last = number(ticker, "lastPrice", "last", "price")
    if turnover is None or last is None or last <= 0:
        return None
    return {
        "symbol": symbol,
        "last_price": last,
        "change_pct": normalize_change_pct(ticker),
        "turnover_usdt": turnover,
        "high_24h": number(ticker, "high24Price", "high", "highPrice"),
        "low_24h": number(ticker, "lower24Price", "low", "lowPrice"),
        "funding_rate": number(ticker, "fundingRate", "funding_rate"),
        "open_interest": number(ticker, "holdVol", "openInterest", "open_interest"),
        "bid": number(ticker, "bid1", "bidPrice", "bid"),
        "ask": number(ticker, "ask1", "askPrice", "ask"),
        "timestamp": number(ticker, "timestamp", "ts"),
    }
