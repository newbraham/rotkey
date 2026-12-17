import json
import subprocess
import sys
import unittest
from dataclasses import asdict, replace
from importlib.util import find_spec
from itertools import islice
from pathlib import Path
from unittest.mock import patch

from examples.calibrate_planning import Sample, fit, measure, measure_fresh, supports
from rotkey.timing import PlanningTiming, PlanningWork, StageTiming, TimeProfile, estimate_time
from rotkey.joint import optimize_joint


class PlanningMeasurementTests(unittest.TestCase):
    def test_seeded_supports(self):
        for depth in (2, 3):
            with self.subTest(depth=depth):
                cases = supports(depth)
                shape, cap, stages = next(cases)
                self.assertEqual((shape, cap), ((32, 113), 6))
                self.assertEqual(stages[0], [
                    (r * 113 + c, r * 113 + c + offset)
                    for offset in range(19) for r in range(32) for c in range(0, 113 - offset, 2)
                ])
                self.assertEqual(len(stages), depth - 1)
                if depth == 3:
                    self.assertEqual(len(stages[1]), 2528)
                    self.assertEqual(stages[1][0], (0, 52))
                self.assertEqual(sum(1 for _ in cases), 59)

    def setUp(self):
        base = PlanningTiming(100, 1, 1, 1)
        self.profile = TimeProfile("test", 4096, 16384, 3, 50, 1, base, base,
                                   1, 2, 3, 4, 5, (StageTiming(1, 2, 3),) * 2)

    def test_first_builds_have_the_same_work_as_reused_builds(self):
        reused = list(islice(measure(self.profile, 1), 2))
        with patch("subprocess.Popen", wraps=subprocess.Popen) as workers:
            fresh = list(islice(measure_fresh(self.profile, 2), 2))
        self.assertEqual(workers.call_count, 4)
        self.assertEqual([row.strategy for row in fresh], ["prefix", "joint"])
        for row, reference in zip(fresh, reused, strict=True):
            self.assertEqual(replace(row, ms=reference.ms), reference)
            self.assertGreater(row.ms, 0)
            self.assertGreater(row.work.searches, 0)

    def test_fresh_uses_median_of_worker_timings(self):
        sample = Sample("prefix", 100, 1, PlanningWork(searches=1), 8)
        responses = [json.dumps(asdict(replace(sample, ms=t))) for t in (8, 2, 30)]
        with patch("subprocess.check_output", side_effect=responses):
            self.assertEqual(next(measure_fresh(self.profile, 3)), sample)

    def test_invalid_arguments(self):
        for args in (["--mode", "unknown"], ["--mode", "fresh", "--repeats", "0"]):
            with self.subTest(args=args):
                result = subprocess.run(
                    [sys.executable, "-m", "examples.calibrate_planning", "profile.json", *args],
                    capture_output=True, text=True, cwd=Path(__file__).resolve().parents[1],
                )
                self.assertEqual(result.returncode, 2, result.stderr)
                self.assertIn(args[-2], result.stderr)


@unittest.skipUnless(find_spec("numpy"), "Fitting search rates requires NumPy")
class PlanningCalibrationTests(unittest.TestCase):
    def test_known_work_and_costs(self):
        samples = []
        for e in (5, 25, 100):
            for visited in (0, 10, 100):
                samples.append(Sample("prefix", e, 1, PlanningWork(bfs_edges=visited),
                                      1 + 2 * e + 3 * visited))
        rates = fit(samples)
        self.assertAlmostEqual(rates.prefix.fixed_ms, 1, places=5)
        self.assertAlmostEqual(rates.prefix.edge_ms, 2, places=5)
        self.assertAlmostEqual(rates.bfs_edges_ms, 3, places=5)
        self.assertEqual(rates.tree_edges_ms, 0)

    def test_counted_plan_can_use_fitted_profile_after_round_trip(self):
        base = PlanningTiming(100, 1, 1, 1)
        profile = TimeProfile("test", 4096, 16384, 2, 50, 4, base, base,
                              1, 2, 3, 4, 5, (StageTiming(1, 2, 3),))
        shape = (4, 7)
        support = [[(0, i) for i in (0, 1, 2, 3, 5, 8, 11)]]
        with patch("examples.calibrate_planning.supports", return_value=[(shape, 3, support)]):
            rows = list(measure(profile, 1))
        self.assertEqual([row.strategy for row in rows], ["prefix", "joint"])
        self.assertTrue(all(row.work.searches and row.ms > 0 for row in rows))
        enhanced = TimeProfile.from_dict(asdict(replace(profile, search=fit(rows))))
        work = PlanningWork()
        selected = optimize_joint(4096, shape, support, memory_budget=30 * 2**20,
                                  ring_dimension=16384, threads=4, work=work)
        settings = dict(strategy="joint", edges=7, layouts=rows[1].layouts)
        legacy = estimate_time(selected, profile, **settings)
        self.assertEqual(legacy, estimate_time(selected, enhanced, **settings))
        priced = estimate_time(selected, enhanced, work=work, **settings)
        self.assertGreater(priced.planning_ms, 0)
        self.assertEqual(legacy.setup_ms, priced.setup_ms)
        self.assertEqual(legacy.query_ms, priced.query_ms)
