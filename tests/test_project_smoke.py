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
    "worker.py",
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

    def test_worker_deploy_config_uses_elite_thresholds_and_separate_schedules(self):
        compose = (ROOT / "docker-compose.yml").read_text(encoding="utf-8")
        dockerfile = (ROOT / "Dockerfile").read_text(encoding="utf-8")
        config = (ROOT / "config.py").read_text(encoding="utf-8")
        workflow = (ROOT / ".github/workflows/main.yml").read_text(encoding="utf-8")
        tracker_workflow = (ROOT / ".github/workflows/tracker.yml").read_text(encoding="utf-8")
        expected = (
            'MONITOR_INTERVAL_SECONDS: "300"',
            'SCAN_INTERVAL_SECONDS: "1800"',
            'MAX_SIGNALS_PER_SCAN: "4"',
            'MAX_DISCOVERY_ALERTS_PER_SCAN: "1"',
            'MIN_COMPOSITE_COVERAGE_PCT: "70"',
            'MIN_24H_TURNOVER_USDT: "1000000"',
            'EXTERNAL_FLOW_ENABLED: "true"',
        )
        for setting in expected:
            with self.subTest(setting=setting):
                self.assertIn(setting, compose)
        self.assertIn('MONITOR_INTERVAL_SECONDS=300', dockerfile)
        self.assertIn('MONITOR_INTERVAL_SECONDS", 300', config)
        self.assertIn('SCAN_INTERVAL_SECONDS", 1800', config)
        self.assertIn('MAX_SIGNALS_PER_SCAN", 4', config)
        self.assertIn('python -m unittest discover -s tests -v', workflow)
        self.assertIn('python -u bot.py', workflow)
        self.assertIn('cron: "*/30 * * * *"', workflow)
        self.assertIn('MIN_CONSENSUS_PCT: "70"', workflow)
        self.assertIn('cron: "*/5 * * * *"', tracker_workflow)
        self.assertIn('python -u worker.py --monitor-once', tracker_workflow)
        self.assertIn('MONITOR_INTERVAL_SECONDS: "300"', tracker_workflow)



if __name__ == "__main__":
    unittest.main()
