import unittest

from analysis_engine import LONG, SHORT, make_risk_levels


class StructuralRiskTests(unittest.TestCase):
    def test_long_stop_is_below_swing_support_with_atr_buffer(self):
        risk = make_risk_levels(LONG, 100.0, 2.0, 97.0, 105.0)
        self.assertIsNotNone(risk)
        self.assertLess(risk["sl"], 97.0)
        self.assertGreaterEqual(risk["stop_atr"], 0.8)
        self.assertLessEqual(risk["stop_atr"], 2.8)

    def test_short_stop_is_above_swing_resistance_with_atr_buffer(self):
        risk = make_risk_levels(SHORT, 100.0, 2.0, 95.0, 103.0)
        self.assertIsNotNone(risk)
        self.assertGreater(risk["sl"], 103.0)
        self.assertGreaterEqual(risk["stop_atr"], 0.8)
        self.assertLessEqual(risk["stop_atr"], 2.8)

    def test_rejects_structural_stop_that_is_too_far(self):
        self.assertIsNone(make_risk_levels(LONG, 100.0, 2.0, 90.0, 115.0))

    def test_rejects_trade_when_opposing_level_blocks_tp1(self):
        self.assertIsNone(make_risk_levels(LONG, 100.0, 2.0, 97.0, 101.0))


if __name__ == "__main__":
    unittest.main()
