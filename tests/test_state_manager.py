import json
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

import config
from state_manager import get_oi_change, load_state, mark_signal_sent, save_state, signal_is_on_cooldown, _merge_state

class StateManagerTests(unittest.TestCase):
    def test_load_state_removes_legacy_radar_and_tracker_data(self):
        legacy = {
            "open_interest": {"BTCUSDT": 123.0},
            "signals": {"BTCUSDT:LONG": 12345.0},
            "tracked_signals": [{"id": "old-1"}],
            "radar_watchlist": {"BTCUSDT:LONG": {}},
            "discovery_signals": {"BTCUSDT:SHORT": 1},
            "custom_legacy_field": {"keep": True},
        }
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "state.json"
            path.write_text(json.dumps(legacy), encoding="utf-8")
            with patch.object(config, "STATE_FILE", str(path)):
                loaded = load_state()
                self.assertNotIn("tracked_signals", loaded)
                self.assertNotIn("radar_watchlist", loaded)
                self.assertNotIn("discovery_signals", loaded)
                self.assertEqual(loaded["custom_legacy_field"], {"keep": True})
                save_state(loaded)
                persisted = json.loads(path.read_text(encoding="utf-8"))
                self.assertNotIn("tracked_signals", persisted)
                self.assertNotIn("radar_watchlist", persisted)
                self.assertNotIn("discovery_signals", persisted)

    def test_oi_history_and_signal_cooldown_work(self):
        now = time.time()
        state = {"open_interest": {"BTC_USDT": 100.0}, "signals": {"BTC_USDT:LONG": now - 60}}
        with patch.object(config, "SIGNAL_COOLDOWN_MINUTES", 120):
            self.assertAlmostEqual(get_oi_change(state, "BTCUSDT", 110.0), 10.0)
            self.assertTrue(signal_is_on_cooldown(state, "BTCUSDT", "LONG"))
            mark_signal_sent(state, "ETHUSDT", "SHORT")
            self.assertTrue(signal_is_on_cooldown(state, "ETHUSDT", "SHORT"))

    def test_cooldown_normalizes_symbol_separators_and_direction_aliases(self):
        now = time.time()
        state = {"signals": {"UNITREE_USDT:SELL": now - 30}}
        with patch.object(config, "SIGNAL_COOLDOWN_MINUTES", 180):
            self.assertTrue(signal_is_on_cooldown(state, "UNITREEUSDT", "SHORT"))
            mark_signal_sent(state, "UNITREE_USDT", "SELL")
            self.assertTrue(signal_is_on_cooldown(state, "UNITREEUSDT", "SHORT"))

    def test_legacy_cooldowns_are_reset_once_but_oi_is_preserved(self):
        legacy = {
            "open_interest": {"BTCUSDT": 123.0},
            "signals": {"BTCUSDT:LONG": time.time()},
        }
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "state.json"
            path.write_text(json.dumps(legacy), encoding="utf-8")
            with patch.object(config, "STATE_FILE", str(path)):
                loaded = load_state()
                self.assertEqual(loaded["open_interest"], {"BTCUSDT": 123.0})
                self.assertEqual(loaded["signals"], {})
                self.assertEqual(loaded["schema_version"], 2)
                save_state(loaded)
                persisted = json.loads(path.read_text(encoding="utf-8"))
                self.assertEqual(persisted["signals"], {})
                self.assertEqual(persisted["open_interest"], {"BTCUSDT": 123.0})

    def test_pending_entry_setups_are_persisted_and_can_be_cleared(self):
        merged = _merge_state(
            {"schema_version": 2, "pending_setups": {"BTCUSDT": {"direction": "LONG"}}},
            {"schema_version": 2, "pending_setups": {"ETHUSDT": {"direction": "SHORT"}}},
        )
        self.assertEqual(set(merged["pending_setups"]), {"ETHUSDT"})
        cleared = _merge_state(merged, {"schema_version": 2, "pending_setups": {}})
        self.assertEqual(cleared["pending_setups"], {})

    def test_merge_preserves_oi_and_latest_signal_timestamp_only(self):
        merged = _merge_state(
            {"schema_version": 2, "open_interest": {"BTC": 100}, "signals": {"BTC:LONG": 10}, "tracked_signals": [1]},
            {"schema_version": 2, "open_interest": {"ETH": 200}, "signals": {"BTC:LONG": 20}, "radar_watchlist": {"x": 1}},
        )
        self.assertEqual(merged["open_interest"], {"BTC": 100, "ETH": 200})
        self.assertEqual(merged["signals"]["BTC:LONG"], 20)
        self.assertNotIn("tracked_signals", merged)
        self.assertNotIn("radar_watchlist", merged)

if __name__ == "__main__":
    unittest.main()
