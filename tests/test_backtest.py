"""Deterministic replay tests for the revised multi-target backtester."""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from analysis_engine import LONG
from backtest import SymbolData, simulate


RISK = {
    "entry": 100.0, "sl": 98.0,
    "tp1": 102.0, "tp2": 103.6, "tp3": 105.2,
    "risk_pct": 2.0,
}


def make_data(rows):
    start = 1_700_000_000 // 300 * 300
    candles = []
    for i, row in enumerate(rows):
        candles.append({
            "time": float(start + i * 300),
            "open": float(row.get("open", 100.0)),
            "high": float(row.get("high", 100.5)),
            "low": float(row.get("low", 99.5)),
            "close": float(row.get("close", 100.0)),
            "volume": 100.0,
        })
    return SymbolData("TESTUSDT", candles, 50_000_000.0)


class BacktestReplayTests(unittest.TestCase):
    def test_market_trade_reaches_all_three_targets(self):
        rows = [
            {"high": 102.2, "low": 99.5, "close": 102.1},
            {"high": 103.7, "low": 101.8, "close": 103.6},
            {"high": 105.3, "low": 103.5, "close": 105.2},
        ] + [{}] * 25
        outcome = simulate(make_data(rows), 0, LONG, RISK, "MARKET")
        self.assertEqual(outcome["result"], "TP3")
        self.assertEqual(outcome["tp_hit"], 3)
        self.assertAlmostEqual(outcome["gross_r"], 1.72, places=6)

    def test_stop_wins_if_tp_and_sl_hit_same_candle(self):
        rows = [{"high": 103.0, "low": 97.0, "close": 100.0}] + [{}] * 25
        outcome = simulate(make_data(rows), 0, LONG, RISK, "MARKET")
        self.assertEqual(outcome["result"], "SL")
        self.assertAlmostEqual(outcome["gross_r"], -1.0, places=6)

    def test_market_trade_closes_at_two_hour_market_price(self):
        rows = [{"high": 101.0, "low": 99.2, "close": 99.5}] * 24
        outcome = simulate(make_data(rows), 0, LONG, RISK, "MARKET")
        self.assertEqual(outcome["result"], "TIME_EXIT")
        self.assertAlmostEqual(outcome["exit_price"], 99.5, places=6)
        self.assertAlmostEqual(outcome["gross_r"], -0.25, places=6)

    def test_limit_activates_when_entry_is_touched(self):
        risk = {**RISK, "entry": 99.0, "sl": 97.0,
                "tp1": 101.0, "tp2": 102.6, "tp3": 104.2,
                "risk_pct": 2.02}
        rows = [
            {"high": 100.5, "low": 98.9, "close": 99.2},
            {"high": 101.2, "low": 99.2, "close": 101.0},
            {"high": 102.8, "low": 100.8, "close": 102.6},
            {"high": 104.3, "low": 102.5, "close": 104.2},
        ] + [{}] * 25
        outcome = simulate(make_data(rows), 0, LONG, risk, "LIMIT")
        self.assertEqual(outcome["result"], "TP3")
        self.assertEqual(outcome["entry_type"], "LIMIT")

    def test_limit_cancels_when_target_is_hit_before_entry(self):
        risk = {**RISK, "entry": 99.0, "sl": 97.0,
                "tp1": 101.0, "tp2": 102.6, "tp3": 104.2}
        rows = [{"high": 101.2, "low": 100.0, "close": 101.0}] + [{}] * 25
        outcome = simulate(make_data(rows), 0, LONG, risk, "LIMIT")
        self.assertEqual(outcome["result"], "LIMIT_CANCELLED_TARGET_MISSED")
        self.assertIsNone(outcome["gross_r"])

    def test_limit_cancels_if_not_touched_within_two_hours(self):
        risk = {**RISK, "entry": 99.0, "sl": 97.0,
                "tp1": 102.0, "tp2": 103.6, "tp3": 105.2}
        rows = [{"high": 100.5, "low": 99.5, "close": 100.0}] * 24
        outcome = simulate(make_data(rows), 0, LONG, risk, "LIMIT")
        self.assertEqual(outcome["result"], "LIMIT_CANCELLED_TIMEOUT")


if __name__ == "__main__":
    unittest.main()
