"""CLI checks for the one-shot TP/SL monitoring worker."""
from unittest.mock import patch
import unittest

import worker


class WorkerCliTests(unittest.TestCase):
    @patch("worker.run_monitor_cycle", return_value=(2, 0))
    @patch("sys.argv", ["worker.py", "--monitor-once"])
    def test_monitor_once_runs_a_single_cycle_and_returns_success(self, monitor):
        self.assertEqual(worker.main(), 0)
        monitor.assert_called_once_with()

    @patch("worker.run_monitor_cycle", return_value=(0, 3))
    @patch("sys.argv", ["worker.py", "--monitor-once"])
    def test_monitor_once_returns_error_when_tracker_reports_failures(self, monitor):
        self.assertEqual(worker.main(), 1)
        monitor.assert_called_once_with()


if __name__ == "__main__":
    unittest.main()
