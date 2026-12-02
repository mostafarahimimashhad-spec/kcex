import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import config
from state_manager import (
    add_radar_watch, discovery_is_on_cooldown, expire_radar_watchlist,
    get_oi_change, load_state, radar_watch_for, resolve_radar_watch,
    save_state, signal_is_on_cooldown, _merge_state,
)


class StateManagerTests(unittest.TestCase):
    def test_load_state_preserves_existing_trade_history_and_adds_watchlist(self):
        legacy = {
            "open_interest": {"BTCUSDT": 123.0},
            "signals": {"BTCUSDT:LONG": 12345.0},
            "tracked_signals": [{"id": "old-1", "status": "OPEN", "source": "CONSENSUS"}],
            "custom_legacy_field": {"keep": True},
        }
        with tempfile.TemporaryDirectory() as folder:
            state_path = Path(folder) / "state.json"
            state_path.write_text(json.dumps(legacy), encoding="utf-8")
            with patch.object(config, "STATE_FILE", str(state_path)):
                loaded = load_state()
                self.assertIn("radar_watchlist", loaded)
                self.assertEqual(loaded["tracked_signals"], legacy["tracked_signals"])
                self.assertEqual(loaded["custom_legacy_field"], legacy["custom_legacy_field"])
                save_state(loaded)
                persisted = json.loads(state_path.read_text(encoding="utf-8"))
                self.assertEqual(persisted["tracked_signals"], legacy["tracked_signals"])
                self.assertEqual(persisted["custom_legacy_field"], legacy["custom_legacy_field"])
                self.assertIn("radar_watchlist_tombstones", persisted)

    def test_radar_watch_is_metadata_only_expires_and_cancels_opposite(self):
        state = {"radar_watchlist": {}}
        now = 1_800_000_000.0
        add_radar_watch(state, {"symbol": "BTCUSDT", "direction": "LONG", "score": 75, "evidence": ["sweep"]}, now)
        watch = radar_watch_for(state, "BTCUSDT")
        self.assertEqual(watch["direction"], "LONG")
        self.assertNotIn("entry", watch)
        self.assertNotIn("stop", watch)
        self.assertNotIn("targets", watch)
        add_radar_watch(state, {"symbol": "BTCUSDT", "direction": "SHORT", "score": 78, "evidence": ["BOS"]}, now + 60)
        self.assertIsNone(state["radar_watchlist"].get("BTCUSDT:LONG"))
        self.assertEqual(state["radar_watchlist"]["BTCUSDT:SHORT"]["direction"], "SHORT")
        self.assertIn("BTCUSDT:LONG", state["radar_watchlist_tombstones"])
        removed = expire_radar_watchlist(state, now + 60 + config.RADAR_WATCH_TTL_HOURS * 3600 + 1)
        self.assertEqual(removed, 1)
        self.assertEqual(state["radar_watchlist"], {})
        self.assertIn("BTCUSDT:SHORT", state["radar_watchlist_tombstones"])

    def test_real_signal_consumes_same_direction_watch_and_cancels_opposite(self):
        state = {"radar_watchlist": {}}
        now = 1_800_000_000.0
        add_radar_watch(state, {"symbol": "ETHUSDT", "direction": "LONG", "score": 80}, now)
        self.assertEqual(resolve_radar_watch(state, "ETHUSDT", "LONG"), "RADAR_CONFIRMED")
        self.assertNotIn("ETHUSDT:LONG", state["radar_watchlist"])
        self.assertIn("ETHUSDT:LONG", state["radar_watchlist_tombstones"])
        add_radar_watch(state, {"symbol": "SOLUSDT", "direction": "SHORT", "score": 80}, now)
        self.assertIsNone(resolve_radar_watch(state, "SOLUSDT", "LONG"))
        self.assertEqual(state["radar_watchlist"], {})
        self.assertIn("SOLUSDT:SHORT", state["radar_watchlist_tombstones"])

    def test_existing_underscore_keys_preserve_oi_and_cooldowns(self):
        now = __import__("time").time()
        state = {
            "open_interest": {"BTC_USDT": 100.0},
            "signals": {"BTC_USDT:LONG": now - 60},
            "discovery_signals": {"BTC_USDT:SHORT": now - 60},
        }
        with patch.object(config, "SIGNAL_COOLDOWN_MINUTES", 120), \
             patch.object(config, "DISCOVERY_COOLDOWN_MINUTES", 120):
            change = get_oi_change(state, "BTCUSDT", 110.0)
            self.assertAlmostEqual(change, 10.0)
            self.assertTrue(signal_is_on_cooldown(state, "BTCUSDT", "LONG"))
            self.assertTrue(discovery_is_on_cooldown(state, "BTCUSDT", "SHORT"))


    def test_merge_keeps_terminal_tracker_status_over_stale_open_copy(self):
        old = {"tracked_signals": [{
            "id": "sig-1", "status": "INVALIDATED", "source": "CONSENSUS",
            "created_at": 100, "last_activity_at": 200,
            "targets_hit": ["TP1"], "pending_events": [],
        }]}
        stale = {"tracked_signals": [{
            "id": "sig-1", "status": "OPEN", "source": "CONSENSUS",
            "created_at": 100, "last_activity_at": 150,
            "targets_hit": [], "pending_events": [{"message": "old"}],
        }]}
        merged = _merge_state(old, stale)
        record = merged["tracked_signals"][0]
        self.assertEqual(record["status"], "INVALIDATED")
        self.assertEqual(record["targets_hit"], ["TP1"])
        self.assertEqual(record["pending_events"], [])

    def test_new_same_direction_watch_supersedes_old_tombstone(self):
        state = {"radar_watchlist": {}, "radar_watchlist_tombstones": {"XRPUSDT:LONG": 100.0}}
        add_radar_watch(state, {"symbol": "XRPUSDT", "direction": "LONG", "score": 80}, now=200.0)
        self.assertIn("XRPUSDT:LONG", state["radar_watchlist"])
        self.assertNotIn("XRPUSDT:LONG", state["radar_watchlist_tombstones"])


if __name__ == "__main__":
    unittest.main()
