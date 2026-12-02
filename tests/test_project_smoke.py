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
    "professional_engine.py",
    "external_flow.py",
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
            'MIN_CONSENSUS_PCT: "70"',
            'MIN_VOTE_COVERAGE_PCT: "50"',
            'MIN_FINAL_CONFIDENCE_PCT: "61"',
            'MIN_5M_VOLUME_RATIO: "1.05"',
            'MAX_EMA20_EXTENSION_ATR: "3.80"',
            'REQUIRE_1H_TREND: "false"',
            'REQUIRE_5M_CONFIRMATION: "false"',
            'REQUIRE_VOLUME_CONFIRMATION: "false"',
            'PRO_ANALYSIS_ENABLED: "true"',
            'EXTERNAL_FLOW_ENABLED: "true"',
            'RADAR_WATCH_TTL_HOURS: "36"',
        )
        for setting in expected:
            with self.subTest(setting=setting):
                self.assertIn(setting, workflow)
        self.assertNotIn('MIN_CONSENSUS_PCT: "78"', workflow)
        self.assertNotIn('MIN_VOTE_COVERAGE_PCT: "65"', workflow)


if __name__ == "__main__":
    unittest.main()
