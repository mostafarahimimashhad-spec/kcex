from __future__ import annotations

import tempfile
import unittest
import math
import random
from pathlib import Path

import config
from analysis_engine import LONG, SHORT
from discovery_engine import analyze_extreme_mover, analyze_prebreakout
from kcex_client import normalize_change_pct, normalize_symbol
from state_manager import load_state, save_state, mark_discovery_sent, discovery_is_on_cooldown


class ProjectSmokeTests(unittest.TestCase):
    def test_primary_vote_weights_are_unchanged_total_100(self):
        self.assertEqual(sum(config.VOTE_WEIGHTS.values()), 100)
        self.assertEqual(LONG, "LONG")
        self.assertEqual(SHORT, "SHORT")

    def test_symbol_and_change_normalization(self):
        self.assertEqual(normalize_symbol("BTC_USDT"), "BTCUSDT")
        self.assertEqual(normalize_symbol("APTUSDT/USDT"), "APTUSDT")
        self.assertEqual(normalize_change_pct({"riseFallRate": "0.025"}), 2.5)
        self.assertEqual(normalize_change_pct({"priceChangePercent": "2.5"}), 2.5)

    def test_extreme_radar_keeps_turnover_floor(self):
        result = analyze_extreme_mover(
            "TESTUSDT", {"change_pct": 150.0, "turnover_usdt": 999_999.0}, [], [], []
        )
        self.assertEqual(result, [])

    def test_extreme_radar_ignores_non_extreme_coins(self):
        result = analyze_extreme_mover(
            "TESTUSDT", {"change_pct": 25.0, "turnover_usdt": 5_000_000.0}, [], [], []
        )
        self.assertEqual(result, [])

    def test_prebreakout_radar_ignores_extreme_movers(self):
        result = analyze_prebreakout(
            "TESTUSDT", {"change_pct": 110.0, "turnover_usdt": 5_000_000.0}, [], [], []
        )
        self.assertEqual(result, [])


    @staticmethod
    def _synthetic_candles(n, amp, period, trend, phase=0.0, seed=1, last_bull=False):
        rng = random.Random(seed)
        candles = []
        price = 1.0
        for i in range(n):
            previous_wave = math.sin((i - 1) * period + phase)
            current_wave = math.sin(i * period + phase)
            drift = trend + amp * (current_wave - previous_wave)
            opening = price
            close = price * (1.0 + drift + rng.uniform(-0.0001, 0.0001))
            high = max(opening, close) * 1.0018
            low = min(opening, close) * 0.9982
            volume = 1000.0 * (1.0 + 0.2 * math.sin(i * 0.22))
            if i == n - 1:
                volume *= 2.0
            candles.append({
                "time": float(i), "open": opening, "high": high,
                "low": low, "close": close, "volume": volume,
            })
            price = close
        if last_bull:
            previous = candles[-2]
            opening = previous["close"] * 0.999
            close = previous["high"] * 1.003
            candles[-1] = {
                "time": float(n - 1), "open": opening, "high": close * 1.002,
                "low": opening * 0.999, "close": close, "volume": 3000.0,
            }
        return candles

    def test_radar_finds_extreme_reversal_and_early_breakout_setups(self):
        phase = (1.5 * math.pi - 215 * 0.18) % (2 * math.pi)
        candles_15m = self._synthetic_candles(220, 0.015, 0.18, 0.0005, phase, 4)
        candles_5m = self._synthetic_candles(220, 0.008, 0.28, 0.0004, 0.0, 6, True)
        candles_1h = self._synthetic_candles(220, 0.008, 0.12, 0.0012, 0.0, 7)
        market = {"turnover_usdt": 4_000_000.0}

        extreme = analyze_extreme_mover(
            "TESTUSDT", {**market, "change_pct": 130.0},
            candles_5m, candles_15m, candles_1h,
        )
        breakout = analyze_prebreakout(
            "TESTUSDT", {**market, "change_pct": 20.0},
            candles_5m, candles_15m, candles_1h,
        )
        self.assertTrue(any(item["direction"] == "LONG" for item in extreme))
        self.assertTrue(any(item.get("kind") == "BREAKOUT" for item in breakout))

    def test_state_store_supports_old_and_new_state(self):
        with tempfile.TemporaryDirectory() as folder:
            old_path = config.STATE_FILE
            try:
                config.STATE_FILE = str(Path(folder) / "state.json")
                state = load_state()
                self.assertIn("discovery_signals", state)
                mark_discovery_sent(state, "TESTUSDT", "LONG")
                self.assertTrue(discovery_is_on_cooldown(state, "TESTUSDT", "LONG"))
                save_state(state)
                loaded = load_state()
                self.assertTrue(discovery_is_on_cooldown(loaded, "TESTUSDT", "LONG"))
            finally:
                config.STATE_FILE = old_path


if __name__ == "__main__":
    unittest.main()
