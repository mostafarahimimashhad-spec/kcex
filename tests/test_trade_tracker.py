"""Unit tests for the non-trading signal outcome tracker."""

import time
import unittest

from trade_tracker import create_tracking_record, advance_tracking_record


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

    def test_candle_before_tracking_start_is_ignored(self):
        record = self.make_long()
        first = record["first_candle_time"]
        events = advance_tracking_record(record, [self.candle(first - 300, 89, 111)])
        self.assertEqual(events, [])
        self.assertEqual(record["status"], "OPEN")

    def test_reversal_warning_suggests_manual_close_without_closing_tracker(self):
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
        self.assertIn("REVERSAL_WARNING", [event["kind"] for event in events])
        self.assertEqual(record["status"], "OPEN")
        self.assertTrue(record["reversal_warning_sent"])


if __name__ == "__main__":
    unittest.main()
