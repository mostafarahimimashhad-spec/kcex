"""Basic repository checks for the KCEX GitHub Actions workflow."""

from pathlib import Path
import py_compile
import unittest

ROOT = Path(__file__).resolve().parents[1]
REQUIRED_FILES = (
    "bot.py",
    "config.py",
    "kcex_client.py",
    "analysis_engine.py",
    "telegram_sender.py",
    "state_manager.py",
    "discovery_engine.py",
    "trade_tracker.py",
)


class ProjectSmokeTests(unittest.TestCase):
    def test_required_project_files_exist(self):
        missing = [name for name in REQUIRED_FILES if not (ROOT / name).is_file()]
        self.assertEqual(missing, [], f"Missing required project files: {missing}")

    def test_required_project_files_compile(self):
        for name in REQUIRED_FILES:
            path = ROOT / name
            if path.is_file():
                with self.subTest(file=name):
                    py_compile.compile(str(path), doraise=True)

    def test_workflow_uses_balanced_signal_thresholds(self):
        workflow = (ROOT / ".github/workflows/main.yml").read_text(encoding="utf-8")
        expected = (
            'MIN_CONSENSUS_PCT: "74"',
            'MIN_VOTE_COVERAGE_PCT: "58"',
            'MIN_5M_VOLUME_RATIO: "1.05"',
            'MAX_EMA20_EXTENSION_ATR: "3.00"',
            'REQUIRE_1H_TREND: "false"',
            'REQUIRE_VOLUME_CONFIRMATION: "false"',
        )
        for setting in expected:
            with self.subTest(setting=setting):
                self.assertIn(setting, workflow)
        self.assertNotIn('MIN_CONSENSUS_PCT: "83"', workflow)
        self.assertNotIn('MIN_VOTE_COVERAGE_PCT: "80"', workflow)

    def test_workflow_uses_strict_radar_thresholds(self):
        workflow = (ROOT / ".github/workflows/main.yml").read_text(encoding="utf-8")
        expected = (
            'DISCOVERY_MIN_SCORE: "76"',
            'DISCOVERY_BREAKOUT_MIN_SCORE: "82"',
            'DISCOVERY_MIN_CONFIRMATIONS: "4"',
            'DISCOVERY_COOLDOWN_MINUTES: "120"',
            'MAX_DISCOVERY_ALERTS_PER_SCAN: "4"',
        )
        for setting in expected:
            with self.subTest(setting=setting):
                self.assertIn(setting, workflow)
        self.assertNotIn('DISCOVERY_MIN_SCORE: "65"', workflow)
        self.assertNotIn('DISCOVERY_BREAKOUT_MIN_SCORE: "70"', workflow)
        self.assertNotIn('DISCOVERY_MIN_CONFIRMATIONS: "2"', workflow)


if __name__ == "__main__":
    unittest.main()
