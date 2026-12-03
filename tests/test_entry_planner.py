import time
import unittest

from analysis_engine import LONG, SHORT
from entry_planner import pullback_confirmed, setup_is_invalidated


class PullbackPlannerTests(unittest.TestCase):
    def test_long_requires_zone_touch_and_bullish_reclaim_after_setup(self):
        candles = [
            {"time": 100, "low": 99.0, "high": 100.0, "open": 99.5, "close": 99.7},
            {"time": 200, "low": 99.4, "high": 100.2, "open": 99.5, "close": 100.1},
        ]
        self.assertTrue(pullback_confirmed(LONG, candles, 99.5, 100.0, 1.0, not_before=150))
        self.assertFalse(pullback_confirmed(LONG, candles, 99.5, 100.0, 1.0, not_before=250))

    def test_short_requires_zone_touch_and_bearish_reclaim(self):
        candles = [
            {"time": 100, "low": 100.1, "high": 100.8, "open": 100.4, "close": 100.5},
            {"time": 200, "low": 99.7, "high": 100.5, "open": 100.3, "close": 99.8},
        ]
        self.assertTrue(pullback_confirmed(SHORT, candles, 100.0, 100.5, 1.0, not_before=150))

    def test_setup_expires_or_invalidates_beyond_zone(self):
        setup = {
            "direction": LONG, "zone_low": 99.0, "zone_high": 100.0,
            "atr_at_setup": 1.0, "expires_at": 500,
        }
        self.assertFalse(setup_is_invalidated(setup, 99.2, now=400))
        self.assertTrue(setup_is_invalidated(setup, 98.4, now=400))
        self.assertTrue(setup_is_invalidated(setup, 99.5, now=501))


if __name__ == "__main__":
    unittest.main()
