"""Unit tests for the non-trading signal outcome tracker."""

import time
import unittest

from trade_tracker import create_tracking_record, advance_tracking_record, advance_live_price, format_tracking_event, _queue_event_once


class TradeTrackerTests(unittest.TestCase):
    def make_long(self):
        record = create_tracking_record(
            symbol="BTCUSDT",
            api_symbol="BTC_USDT",
            direction="LONG",
            entry=100.0,
            stop=90.0,
            targets={"tp1": 110.0, "tp2": 120.0, "tp3": 130.0},
            created_at=time.time(),
        )
        return record

    def candle(self, candle_time, low, high):
        return {
            "time": float(candle_time),
            "open": 100.0,
            "high": float(high),
            "low": float(low),
            "close": 100.0,
            "volume": 1.0,
        }

    def test_long_targets_progress_to_tp3(self):
        record = self.make_long()
        first = record["first_candle_time"]

        events = advance_tracking_record(record, [self.candle(first, 95, 111)])
        self.assertEqual([event["kind"] for event in events], ["TARGET"])
        self.assertEqual(record["targets_hit"], ["TP1"])
        self.assertEqual(record["status"], "OPEN")

        events = advance_tracking_record(record, [self.candle(first + 300, 99, 121)])
        self.assertEqual(events[0]["targets"], ["TP2"])
        self.assertEqual(record["targets_hit"], ["TP1", "TP2"])

        events = advance_tracking_record(record, [self.candle(first + 600, 119, 131)])
        self.assertIn("COMPLETED", [event["kind"] for event in events])
        self.assertEqual(record["status"], "TP3")


    def test_same_candle_target_does_not_also_emit_reversal_invalidation(self):
        record = self.make_long()
        first = record["first_candle_time"]
        candles = [
            {"time": first + i * 300, "open": 100.0, "high": 101.0,
             "low": 99.0, "close": 100.0, "volume": 10.0}
            for i in range(20)
        ]
        candles.append({"time": first + 20 * 300, "open": 100.0, "high": 100.2,
                        "low": 99.0, "close": 99.5, "volume": 12.0})
        # Same candle reaches TP1 while its close/structure would otherwise
        # satisfy the reversal confirmation. The event order is unknowable.
        candles.append({"time": first + 21 * 300, "open": 99.5, "high": 111.0,
                        "low": 98.0, "close": 98.5, "volume": 15.0})
        events = advance_tracking_record(record, candles)
        self.assertIn("TARGET", [event["kind"] for event in events])
        self.assertNotIn("INVALIDATED", [event["kind"] for event in events])
        self.assertEqual(record["status"], "OPEN")

    def test_tracker_event_queue_is_idempotent(self):
        record = self.make_long()
        event = {"kind": "TARGET", "candle_time": 123456, "targets": ["TP1"],
                 "high": 111.0, "low": 99.0}
        self.assertTrue(_queue_event_once(record, event))
        self.assertFalse(_queue_event_once(record, event))
        self.assertEqual(len(record["pending_events"]), 1)

    def test_stop_is_reported(self):
        record = self.make_long()
        first = record["first_candle_time"]
        events = advance_tracking_record(record, [self.candle(first, 89, 105)])
        self.assertEqual([event["kind"] for event in events], ["STOP"])
        self.assertEqual(record["status"], "STOP")

    def test_same_candle_tp_and_stop_is_ambiguous(self):
        record = self.make_long()
        first = record["first_candle_time"]
        events = advance_tracking_record(record, [self.candle(first, 89, 111)])
        self.assertEqual([event["kind"] for event in events], ["AMBIGUOUS"])
        self.assertEqual(record["status"], "AMBIGUOUS")
        self.assertEqual(record["targets_hit"], [])

    def test_short_target_and_stop_direction(self):
        record = create_tracking_record(
            symbol="ETHUSDT",
            api_symbol="ETH_USDT",
            direction="SHORT",
            entry=100.0,
            stop=110.0,
            targets={"tp1": 90.0, "tp2": 80.0},
            created_at=time.time(),
        )
        first = record["first_candle_time"]
        events = advance_tracking_record(
            record,
            [{"time": first, "open": 100, "high": 105, "low": 89, "close": 95, "volume": 1}],
        )
        self.assertEqual(events[0]["targets"], ["TP1"])
        self.assertEqual(record["status"], "OPEN")

        events = advance_tracking_record(
            record,
            [{"time": first + 300, "open": 95, "high": 111, "low": 92, "close": 105, "volume": 1}],
        )
        self.assertEqual(events[0]["kind"], "STOP")
        self.assertEqual(record["status"], "STOP")


    def test_live_price_triggers_stop_without_waiting_for_5m_close(self):
        record = self.make_long()
        events = advance_live_price(record, 89.5, checked_at=time.time())
        self.assertEqual([event["kind"] for event in events], ["STOP"])
        self.assertEqual(record["status"], "STOP")
        self.assertEqual(events[0]["source"], "LIVE_TICKER")

    def test_live_price_marks_reached_targets_and_does_not_repeat_them(self):
        record = self.make_long()
        first = advance_live_price(record, 111.0, checked_at=time.time())
        self.assertEqual(first[0]["targets"], ["TP1"])
        self.assertEqual(record["targets_hit"], ["TP1"])
        second = advance_live_price(record, 111.5, checked_at=time.time() + 60)
        self.assertEqual(second, [])

    def test_legacy_warning_flag_does_not_block_new_invalidation_exit(self):
        record = self.make_long()
        record["reversal_warning_sent"] = True
        record.pop("invalidation_sent", None)
        first = record["first_candle_time"]
        candles = []
        for i in range(20):
            candles.append({"time": first + i * 300, "open": 100.0, "high": 101.0,
                           "low": 99.0, "close": 100.0, "volume": 10.0})
        candles.append({"time": first + 20 * 300, "open": 100.0, "high": 100.2,
                        "low": 99.0, "close": 99.5, "volume": 12.0})
        candles.append({"time": first + 21 * 300, "open": 99.5, "high": 99.7,
                        "low": 98.0, "close": 98.5, "volume": 15.0})
        events = advance_tracking_record(record, candles)
        self.assertIn("INVALIDATED", [event["kind"] for event in events])
        self.assertEqual(record["status"], "INVALIDATED")

    def test_invalidation_message_explicitly_recommends_exit(self):
        record = self.make_long()
        event = {"kind": "INVALIDATED", "high": 99.0, "low": 98.0, "candle_time": int(time.time())}
        message = format_tracking_event(record, event)
        self.assertIn("سیگنال باطل شد", message)
        self.assertIn("از معامله خارج شوید", message)


    def test_early_reversal_warning_does_not_close_trade(self):
        record = self.make_long()
        first = record["first_candle_time"]
        candles = [
            {"time": first + i * 300, "open": 100.0, "high": 101.0,
             "low": 99.0, "close": 100.0, "volume": 10.0}
            for i in range(20)
        ]
        candles.append({"time": first + 20 * 300, "open": 100.0, "high": 100.2,
                        "low": 98.5, "close": 98.8, "volume": 16.0})

        events = advance_tracking_record(record, candles)
        self.assertIn("REVERSAL_WARNING", [event["kind"] for event in events])
        warning = next(event for event in events if event["kind"] == "REVERSAL_WARNING")
        self.assertGreaterEqual(len(warning["factors"]), 2)
        self.assertEqual(record["status"], "OPEN")
        self.assertTrue(record["reversal_warning_sent"])
        self.assertFalse(record.get("invalidation_sent", False))

        # A later confirmation can still produce the stronger manual-exit alert.
        candles.append({"time": first + 21 * 300, "open": 98.8, "high": 99.0,
                        "low": 97.8, "close": 98.0, "volume": 18.0})
        later = advance_tracking_record(record, candles)
        self.assertIn("INVALIDATED", [event["kind"] for event in later])
        self.assertEqual(record["status"], "INVALIDATED")

    def test_short_early_reversal_warning_is_mirrored(self):
        record = create_tracking_record(
            symbol="ETHUSDT", api_symbol="ETH_USDT", direction="SHORT",
            entry=100.0, stop=110.0, targets={"tp1": 90.0}, created_at=time.time(),
        )
        first = record["first_candle_time"]
        candles = [
            {"time": first + i * 300, "open": 100.0, "high": 101.0,
             "low": 99.0, "close": 100.0, "volume": 10.0}
            for i in range(20)
        ]
        candles.append({"time": first + 20 * 300, "open": 100.0, "high": 101.5,
                        "low": 99.8, "close": 101.2, "volume": 16.0})
        events = advance_tracking_record(record, candles)
        self.assertIn("REVERSAL_WARNING", [event["kind"] for event in events])
        self.assertEqual(record["status"], "OPEN")

    def test_flat_market_does_not_send_reversal_warning(self):
        record = self.make_long()
        first = record["first_candle_time"]
        candles = [
            {"time": first + i * 300, "open": 100.0, "high": 101.0,
             "low": 99.0, "close": 100.0, "volume": 10.0}
            for i in range(25)
        ]
        events = advance_tracking_record(record, candles)
        self.assertNotIn("REVERSAL_WARNING", [event["kind"] for event in events])
        self.assertEqual(record["status"], "OPEN")

    def test_signal_is_not_forced_closed_after_six_candles(self):
        record = self.make_long()
        first = record["first_candle_time"]
        candles = [
            {"time": first + i * 300, "open": 100.0, "high": 100.5,
             "low": 99.5, "close": 100.0, "volume": 10.0}
            for i in range(8)
        ]
        events = advance_tracking_record(record, candles)
        self.assertEqual(events, [])
        self.assertEqual(record["status"], "OPEN")

    def test_reversal_warning_message_explains_why_to_review_exit(self):
        record = self.make_long()
        event = {
            "kind": "REVERSAL_WARNING", "high": 99.0, "low": 98.0,
            "candle_time": int(time.time()), "factors": ["ema20_breach", "rsi_weakness"],
        }
        message = format_tracking_event(record, event)
        self.assertIn("هشدار اولیه برگشت بازار", message)
        self.assertIn("EMA20", message)
        self.assertIn("خروج یا کاهش ریسک", message)
        self.assertNotIn("ثبت سفارش", message)

    def test_candle_before_tracking_start_is_ignored(self):
        record = self.make_long()
        first = record["first_candle_time"]
        events = advance_tracking_record(record, [self.candle(first - 300, 89, 111)])
        self.assertEqual(events, [])
        self.assertEqual(record["status"], "OPEN")

    def test_confirmed_structure_break_invalidates_signal_and_recommends_exit(self):
        record = self.make_long()
        first = record["first_candle_time"]
        candles = []
        for i in range(20):
            candles.append({"time": first + i * 300, "open": 100.0, "high": 101.0,
                           "low": 99.0, "close": 100.0, "volume": 10.0})
        candles.append({"time": first + 20 * 300, "open": 100.0, "high": 100.2,
                        "low": 99.0, "close": 99.5, "volume": 12.0})
        candles.append({"time": first + 21 * 300, "open": 99.5, "high": 99.7,
                        "low": 98.0, "close": 98.5, "volume": 15.0})
        events = advance_tracking_record(record, candles)
        self.assertIn("INVALIDATED", [event["kind"] for event in events])
        self.assertEqual(record["status"], "INVALIDATED")
        self.assertTrue(record["reversal_warning_sent"])
        self.assertTrue(record["invalidation_sent"])


if __name__ == "__main__":
    unittest.main()
