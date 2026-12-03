import math
import time
import unittest
from unittest.mock import patch

import config
from bot import run_scan


def candles(count, interval, base=100.0, slope=0.018):
    rows = []
    previous = base
    for i in range(count):
        close = base + slope * i + math.sin(i / 6.0) * 0.30 + math.sin(i / 15.0) * 0.12
        open_price = previous - math.sin(i / 4.0) * 0.025
        rows.append({
            "time": float(i * interval),
            "open": open_price,
            "high": max(open_price, close) + 0.16,
            "low": min(open_price, close) - 0.16,
            "close": close,
            "volume": 100.0 + (i % 8) * 4.0 + (40.0 if i == count - 1 else 0.0),
        })
        previous = close
    return rows


class FakeKcexClient:
    def __init__(self):
        self.series = {
            "Min5": candles(220, 300),
            "Min15": candles(220, 900),
            "Min60": candles(220, 3600),
        }

    def get_contracts(self):
        return [{
            "symbol": "BTC_USDT", "quoteCoin": "USDT",
            "settleCoin": "USDT", "state": 0,
        }]

    def get_tickers(self):
        return [{
            "symbol": "BTC_USDT", "lastPrice": "104.0",
            "riseFallRate": "0.01", "amount24": "5000000",
            "fundingRate": "0.0001", "holdVol": "1000",
            "bid1": "103.9", "ask1": "104.1",
            "bid1Vol": "10", "ask1Vol": "8",
        }]

    def get_klines(self, symbol, interval, limit):
        return self.series[interval]

    def get_orderbook(self, symbol, limit=20):
        return None

    def get_recent_trades(self, symbol):
        return None


class ScanIntegrationTests(unittest.TestCase):
    def test_full_scan_path_is_read_only_and_saves_state_without_runtime_errors(self):
        state = {
            "open_interest": {}, "signals": {}, "discovery_signals": {},
            "tracked_signals": [], "radar_watchlist": {},
            "radar_watchlist_tombstones": {},
        }
        sent = []
        with (
            patch("bot.load_state", return_value=state),
            patch("bot.save_state", side_effect=lambda value: None),
            patch("bot.send_message", side_effect=sent.append),
            patch("bot.time.sleep", return_value=None),
            patch.object(config, "NATIVE_FLOW_MAX_SYMBOLS_PER_SCAN", 0),
            patch.object(config, "EXTERNAL_FLOW_ENABLED", False),
            patch.object(config, "MAX_SIGNALS_PER_SCAN", 1),
            patch.object(config, "MIN_24H_TURNOVER_USDT", 1_000_000.0),
            patch.object(config, "MIN_TP1_ROOM_R", 0.85),
            patch("bot.indicator_vote_gate", return_value=(True, [], {"indicator_support_pct": 60.0})),
            patch("bot.professional_confluence_gate", return_value=(True, [], {"professional_coverage_pct": 70.0})),
            patch("bot.structural_direction_gate", return_value=(True, [], {"swing_sequence_aligned": 1.0, "support_resistance_aligned": 1.0})),
        ):
            analyzed, sent_count, errors = run_scan(FakeKcexClient())

        self.assertEqual(analyzed, 1)
        self.assertEqual(errors, 0)
        self.assertEqual(sent_count, len(sent))
        self.assertTrue(all(isinstance(message, str) for message in sent))
        self.assertTrue(all(len(message) <= 4096 for message in sent))
        self.assertIn("سیگنال جدید", sent[0])
        self.assertIn("رأی نهایی وزنی", sent[0])
        self.assertNotIn("امتیاز فنی ترکیبی", sent[0])
        self.assertNotIn("پوشش موتور حرفه‌ای", sent[0])
        self.assertTrue(all(record.get("source") == "CONSENSUS" for record in state["tracked_signals"]))
        self.assertTrue(all("entry" not in watch and "stop" not in watch for watch in state["radar_watchlist"].values()))


if __name__ == "__main__":
    unittest.main()
