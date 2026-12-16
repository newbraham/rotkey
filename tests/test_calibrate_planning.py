import unittest
from dataclasses import asdict, replace
from importlib.util import find_spec
from unittest.mock import patch

from examples.calibrate_planning import Sample, fit, measure
from rotkey.timing import PlanningTiming, PlanningWork, StageTiming, TimeProfile, estimate_time
from rotkey.joint import optimize_joint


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
