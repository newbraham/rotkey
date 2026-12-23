import unittest
from itertools import product

from rotkey.calibration import CalibrationResult, calibrate
from rotkey.joint import optimize_joint


class CalibrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.plans = tuple(
            optimize_joint(16, (1, 2), [[(0, 1)]], layouts=[(0, stride)],
                           memory_budget=10**9, threads=1)
            for stride in (1, 2, 4)
        )

    def test_matches_first_exhaustive_minimum(self):
        traces = [(0,), (0, 2), (1, 1), (1, 2), (2**70, 1), (2**70, 0)]
        for costs in product(traces, repeat=len(self.plans)):
            times = dict(zip(self.plans, costs))
            first = min(self.plans, key=lambda p: sum(times[p]))
            for bound in (None, lambda p: times[p][0]):
                result = calibrate(iter(self.plans), times.__getitem__, lower_bound=bound)
                self.assertIs(result.selected, first)
                self.assertEqual(result.total, sum(times[first]))

    def test_tied_prefix_closes_before_measuring_next_plan(self):
        first, tied, winner = self.plans
        closed = []

        def measure(plan):
            if plan is first:
                return [2, 3]
            if plan is tied:
                return stream
            self.assertEqual(closed, [tied])
            return [4]

        def slow():
            try:
                yield 1
                yield 4
                self.fail("read past a tie")
            finally:
                closed.append(tied)

        stream = slow()
        result = calibrate(self.plans, measure)
        self.assertEqual(result, CalibrationResult(winner, 4, 3, 2, 5, 0))

    def test_bound_skips_a_tie(self):
        first, tied, winner = self.plans
        times = {first: [3], winner: [2]}
        bounds = {first: 1, tied: 3, winner: 1}
        result = calibrate(self.plans, times.__getitem__, lower_bound=bounds.__getitem__)
        self.assertEqual(result, CalibrationResult(winner, 2, 2, 2, 2, 1))

    def test_zero_skips_all_remaining_callbacks(self):
        first = self.plans[0]
        result = calibrate(iter(self.plans), {first: [0]}.__getitem__,
                           lower_bound={first: 0}.__getitem__)
        self.assertEqual(result, CalibrationResult(first, 0, 1, 1, 1, 2))

    def test_tie_on_last_part_can_save_no_measurements(self):
        first, second, _ = self.plans
        result = calibrate([first, second], lambda plan: [4, 1])
        self.assertEqual(result, CalibrationResult(first, 5, 2, 1, 4, 0))

    def test_measurement_failure_propagates(self):
        def measure(plan):
            yield 1
            raise RuntimeError("query failed")

        with self.assertRaisesRegex(RuntimeError, "query failed"):
            calibrate(self.plans, measure)

    def test_invalid_part_closes_measurement_source(self):
        class Source:
            closed = False

            def __iter__(self):
                return iter([1, -2])

            def close(self):
                self.closed = True

        source = Source()
        with self.assertRaises(ValueError):
            calibrate(self.plans, lambda p: source)
        self.assertTrue(source.closed)

    def test_rejects_invalid_observations(self):
        for bad, error in [(-1, ValueError), (1.0, TypeError), (True, TypeError)]:
            with self.subTest(value=bad):
                with self.assertRaises(error):
                    calibrate(self.plans, lambda p: [1, bad])
                with self.assertRaises(error):
                    calibrate(self.plans, lambda p: [1], lower_bound=lambda p: bad)
        with self.assertRaises(ValueError):
            calibrate([], lambda p: [1])
        with self.assertRaises(ValueError):
            calibrate(self.plans, lambda p: [])
        with self.assertRaises(ValueError):
            calibrate(self.plans, lambda p: [1], lower_bound=lambda p: 2)
        with self.assertRaises(TypeError):
            calibrate([None], lambda p: [1])
