import unittest
from unittest.mock import patch

import config
import telegram_sender
from bot import build_discovery_message
from trade_tracker import create_tracking_record, monitor_tracked_signals


class DummyResponse:
    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False

    def read(self):
        return b'{"ok": true}'


class RadarAndDeliveryTests(unittest.TestCase):
    def make_setup(self):
        return {
            "direction": "LONG", "kind": "REVERSAL", "symbol": "BTCUSDT",
            "score": 82.0, "trend_15m": True, "trend_1h": True,
            "touches": 3, "ichimoku_ok": True, "macd_ok": True,
            "candle_ok": True, "volume_ok": True, "rsi": 42.0,
            "change_pct": -55.0, "price": 100.0, "turnover_usdt": 2_000_000,
            # Even if the discovery analyzer has internal scenario values,
            # they must never be shown in or tracked from the radar message.
            "entry_low": 99.0, "entry_high": 100.0, "trigger": 100.5,
            "invalidation": 97.0, "tp1": 103.0, "tp2": 106.0,
            "professional_status": "هم‌جهت", "professional_coverage_pct": 70.0,
            "professional_adjustment": 4.0,
        }

    def test_radar_message_is_watchlist_only_and_hides_trade_levels(self):
        message = build_discovery_message(self.make_setup())
        self.assertIn("واچ", message)
        self.assertIn("جهت زیرنظرگیری", message)
        self.assertIn("تأیید حرفه‌ای", message)
        self.assertNotIn("99.0", message)
        self.assertNotIn("100.5", message)
        self.assertNotIn("103.0", message)
        self.assertNotIn("106.0", message)
        self.assertIn("وارد ردیاب معاملات نمی‌شود", message)

    def test_radar_records_are_not_requested_from_trade_tracker(self):
        now = __import__("time").time()
        record = create_tracking_record(
            symbol="BTCUSDT", api_symbol="BTC_USDT", direction="LONG",
            entry=100.0, stop=95.0, targets={"tp1": 105.0},
            source="RADAR", created_at=now - 600,
        )

        class FakeClient:
            def get_klines(self, symbol, interval, limit):
                raise AssertionError("Radar-only ideas must not be tracked")

        sent = []
        state = {"tracked_signals": [record]}
        with patch("trade_tracker.time.sleep", return_value=None):
            events, errors = monitor_tracked_signals(FakeClient(), state, {}, sent.append)
        self.assertEqual((events, errors), (0, 0))
        self.assertEqual(sent, [])
        self.assertEqual(record["status"], "OPEN")

    def test_actual_consensus_signal_is_monitored(self):
        import time
        now = time.time()
        record = create_tracking_record(
            symbol="BTCUSDT", api_symbol="BTC_USDT", direction="LONG",
            entry=100.0, stop=95.0, targets={"tp1": 105.0},
            source="CONSENSUS", created_at=now - 600,
        )
        first = record["first_candle_time"]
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
            events, errors = monitor_tracked_signals(FakeClient(), state, {}, sent.append)
        self.assertEqual((events, errors), (1, 0))
        self.assertEqual(record["targets_hit"], ["TP1"])
        self.assertEqual(len(sent), 1)
        self.assertIn("TP1", sent[0])


    def test_monitor_uses_live_ticker_for_immediate_stop_alert(self):
        import time
        record = create_tracking_record(
            symbol="BTCUSDT", api_symbol="BTC_USDT", direction="LONG",
            entry=100.0, stop=95.0, targets={"tp1": 105.0},
            created_at=time.time(),
        )

        class FakeClient:
            def get_tickers(self):
                return [{"symbol": "BTC_USDT", "lastPrice": "94.5"}]

            def get_klines(self, symbol, interval, limit):
                raise AssertionError("A future 5m close should not be fetched yet")

        sent = []
        state = {"tracked_signals": [record]}
        with patch("trade_tracker.time.sleep", return_value=None):
            events, errors = monitor_tracked_signals(FakeClient(), state, {}, sent.append)
        self.assertEqual((events, errors), (1, 0))
        self.assertEqual(record["status"], "STOP")
        self.assertEqual(len(sent), 1)
        self.assertIn("حد ضرر لمس شد", sent[0])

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
