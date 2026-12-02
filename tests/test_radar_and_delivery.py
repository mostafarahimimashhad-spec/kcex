import json
import unittest
from unittest.mock import patch

import config
import telegram_sender
from bot import build_discovery_message
from trade_tracker import monitor_tracked_signals


class DummyResponse:
    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False

    def read(self):
        return b'{"ok": true}'


class RadarAndDeliveryTests(unittest.TestCase):
    def test_radar_message_says_scenario_levels_are_tracked(self):
        setup = {
            "direction": "LONG", "kind": "REVERSAL", "symbol": "BTCUSDT",
            "score": 82.0, "trend_15m": True, "trend_1h": True,
            "touches": 3, "ichimoku_ok": True, "macd_ok": True,
            "candle_ok": True, "volume_ok": True, "rsi": 42.0,
            "change_pct": -55.0, "price": 100.0, "turnover_usdt": 2_000_000,
            "entry_low": 99.0, "entry_high": 100.0, "trigger": 100.5,
            "invalidation": 97.0, "tp1": 103.0, "tp2": 106.0,
        }
        message = build_discovery_message(setup)
        self.assertIn("سطوح سناریوی رادار", message)
        self.assertIn("برای TP/SL پیگیری می‌شود", message)

    def test_radar_tracker_is_monitored_and_target_notifications_are_sent(self):
        import time
        from trade_tracker import create_tracking_record, register_tracking_record

        now = time.time()
        record = create_tracking_record(
            symbol="BTCUSDT", api_symbol="BTC_USDT", direction="LONG",
            entry=100.0, stop=95.0, targets={"tp1": 105.0, "tp2": 110.0},
            source="RADAR", created_at=now - 600,
        )
        first = record["first_candle_time"]
        # Candle timestamps must be newer than the record's tracking start.
        candles = [{
            "time": float(first), "open": 101.0, "high": 106.0,
            "low": 99.0, "close": 105.5, "volume": 10.0,
        }]

        class FakeClient:
            def get_klines(self, symbol, interval, limit):
                self.args = (symbol, interval, limit)
                return candles

        sent = []
        state = {"tracked_signals": [record]}
        with patch("trade_tracker.time.sleep", return_value=None):
            events, errors = monitor_tracked_signals(
                FakeClient(), state, {}, sent.append
            )
        self.assertEqual((events, errors), (1, 0))
        self.assertEqual(record["targets_hit"], ["TP1"])
        self.assertEqual(len(sent), 1)
        self.assertIn("سناریوی رادار", sent[0])
        self.assertIn("TP1", sent[0])

    def test_radar_tracker_finishes_after_its_last_configured_target(self):
        from trade_tracker import create_tracking_record, advance_tracking_record
        import time
        record = create_tracking_record(
            symbol="ETHUSDT", api_symbol="ETH_USDT", direction="SHORT",
            entry=100.0, stop=105.0, targets={"tp1": 95.0, "tp2": 90.0},
            source="RADAR", created_at=time.time(),
        )
        first = record["first_candle_time"]
        candles = [{
            "time": float(first), "open": 94.0, "high": 96.0,
            "low": 89.0, "close": 90.0, "volume": 10.0,
        }]
        events = advance_tracking_record(record, candles)
        self.assertEqual([event["kind"] for event in events], ["COMPLETED"])
        self.assertEqual(record["status"], "TP2")

    def test_telegram_sender_uses_text_message_endpoint_only(self):
        with patch.object(config, "TELEGRAM_TOKEN", "test-token"), \
             patch.object(config, "TELEGRAM_CHAT_ID", "test-chat"), \
             patch.object(telegram_sender.urllib.request, "urlopen", return_value=DummyResponse()) as urlopen:
            telegram_sender.send_message("test")
        request = urlopen.call_args.args[0]
        self.assertTrue(request.full_url.endswith("/sendMessage"))
        self.assertNotIn("sendPhoto", request.full_url)
        payload = request.data.decode("utf-8")
        self.assertIn("text=test", payload)


if __name__ == "__main__":
    unittest.main()
