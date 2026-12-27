"""Calibrated drag planner: resolution-independent, fail-closed (Beard)."""
import unittest

from app.calibrated_drag import (
    MAX_SCALE, MIN_SCALE, calibrate_drag_scale, plan_calibrated_drag,
)


class CalibratedDragTests(unittest.TestCase):
    def test_same_fractions_same_duration_across_resolutions(self):
        small = plan_calibrated_drag(900, 1600, (0.5, 0.8), (0.5, 0.55))
        large = plan_calibrated_drag(1800, 3200, (0.5, 0.8), (0.5, 0.55))
        self.assertAlmostEqual(small.duration_ms, large.duration_ms, delta=2)
        self.assertAlmostEqual(large.distance_px, small.distance_px * 2, delta=2)

    def test_duration_is_velocity_calibrated_not_fixed(self):
        short = plan_calibrated_drag(1600, 900, (0.5, 0.6), (0.5, 0.45))
        long = plan_calibrated_drag(1600, 900, (0.5, 0.85), (0.5, 0.25))
        self.assertGreater(long.duration_ms, short.duration_ms)
        self.assertGreaterEqual(short.duration_ms, 350)
        self.assertLessEqual(long.duration_ms, 900)

    def test_end_point_clamped_inside_margin(self):
        plan = plan_calibrated_drag(1600, 900, (0.5, 0.5), (1.0, 0.5), scale=1.8)
        self.assertLessEqual(plan.end_x, 1600 - 24)
        self.assertGreaterEqual(plan.start_x, 24)

    def test_scale_lengthens_the_drag_vector(self):
        base = plan_calibrated_drag(1600, 900, (0.5, 0.7), (0.5, 0.5))
        scaled = plan_calibrated_drag(1600, 900, (0.5, 0.7), (0.5, 0.5), scale=1.4)
        self.assertGreater(scaled.distance_px, base.distance_px)

    def test_tap_like_drag_refused(self):
        with self.assertRaises(ValueError):
            plan_calibrated_drag(1600, 900, (0.5, 0.5), (0.501, 0.5))

    def test_invalid_input_fails_closed(self):
        for kwargs in (
            dict(width=100, height=900, start=(0.5, 0.5), end=(0.5, 0.2)),
            dict(width=1600, height=900, start=(1.2, 0.5), end=(0.5, 0.2)),
            dict(width=1600, height=900, start=(0.5, 0.5), end=(0.5, 0.2), scale=3.0),
            dict(width=1600, height=900, start=(0.5, float("nan")), end=(0.5, 0.2)),
        ):
            with self.assertRaises(ValueError):
                plan_calibrated_drag(**kwargs)

    def test_swipe_args_shape(self):
        plan = plan_calibrated_drag(1600, 900, (0.5, 0.8), (0.5, 0.4))
        args = plan.swipe_args()
        self.assertEqual(len(args), 5)
        self.assertTrue(all(arg.lstrip("-").isdigit() for arg in args))

    def test_calibration_corrects_toward_intended(self):
        # Moved half as far as intended: lengthen, bounded per observation.
        self.assertEqual(
            calibrate_drag_scale(intended_px=400, observed_px=200), 1.5)
        # Moved twice as far: shorten.
        self.assertAlmostEqual(
            calibrate_drag_scale(intended_px=200, observed_px=400), 0.6667, places=3)
        # Exact movement: unchanged.
        self.assertEqual(
            calibrate_drag_scale(intended_px=300, observed_px=300, current_scale=1.2), 1.2)

    def test_calibration_never_leaves_bounds(self):
        self.assertEqual(
            calibrate_drag_scale(intended_px=1000, observed_px=10, current_scale=1.7),
            MAX_SCALE)
        self.assertEqual(
            calibrate_drag_scale(intended_px=10, observed_px=1000, current_scale=0.6),
            MIN_SCALE)

    def test_zero_observed_movement_is_a_failure_not_a_calibration(self):
        with self.assertRaises(ValueError):
            calibrate_drag_scale(intended_px=400, observed_px=0)


if __name__ == "__main__":
    unittest.main()
