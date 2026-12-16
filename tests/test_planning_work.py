import unittest

from examples.measure_queries import prefix_plan
from rotkey import PlanningWork, estimate_ckks, optimize, plan
from rotkey.joint import optimize_joint


def budget(slots, keys):
    return estimate_ckks(plan(slots, range(1, keys + 1)), threads=1).rss_bytes


class PlanningWorkTests(unittest.TestCase):
    def test_direct_and_infeasible_skip_search(self):
        work = PlanningWork()
        for limit in (0, budget(4, 2)):
            result = optimize(4, [1, 2], memory_budget=limit, threads=1, work=work)
            self.assertEqual(result, optimize(4, [1, 2], memory_budget=limit, threads=1))
        self.assertEqual(work, PlanningWork())

    def test_counts_discarded_keys_and_layouts(self):
        work = PlanningWork()
        args = (4, (1, 3), [[(0, 1), (0, 2)]])
        settings = dict(memory_budget=budget(4, 1), threads=1, layouts=[(0, 1, 2), (0, 3, 2)])
        result = optimize_joint(*args, **settings, work=work)
        self.assertEqual(result, optimize_joint(*args, **settings))
        self.assertEqual(result.layout, (0, 1, 2))
        self.assertEqual(work, PlanningWork(
            searches=2, targets=4, bfs_edges=2 * (2 + 3 + 2),
            tree_edges=2 * 6, tree_visits=2 * 8,
        ))

    def test_prefix_heuristic_repeats_the_same_work(self):
        args = ((1, 58), [[(0, i) for i in range(26, 58)]])
        settings = dict(memory_budget=budget(4096, 6), threads=1)
        work = PlanningWork()
        result = prefix_plan(*args, **settings, work=work)
        self.assertEqual(result, prefix_plan(*args, **settings))
        self.assertEqual(work.searches, 1)
        self.assertEqual(work.targets, 32)
        self.assertEqual(work.radix_trials, 16)
        self.assertGreater(work.swap_layers, 0)
        self.assertGreater(work.bfs_edges, 0)
        self.assertEqual((work.tree_edges, work.tree_visits), (0, 0))
        repeated = PlanningWork()
        prefix_plan(*args, **settings, work=repeated)
        self.assertEqual(repeated, work)
