import json
import unittest
from unittest.mock import patch
from dataclasses import FrozenInstanceError, asdict, replace

from rotkey import InfeasibleError, estimate_ckks, plan
from rotkey.cost import optimize_cost
from rotkey.joint import JointPlan, Stage
from rotkey.memory import estimate_memory
from rotkey.timing import PlanningTiming, SearchTiming, StageTiming, TimeProfile


def profile(slots=8, rotations=(1,)):
    return TimeProfile(
        "test", slots, 16384, 3, 50, 1,
        prefix=PlanningTiming(1, 0, 0, 0), joint=PlanningTiming(2, 1, 3, 0),
        setup_base_ms=0, key_ms=3, mask_ms=0, mask_edge_ms=0, query_base_ms=0,
        stages=tuple(StageTiming(r, 1, 0) for r in rotations),
    )


def estimate(slots, keys):
    return estimate_ckks(plan(slots, keys or (0,)), depth=3, threads=1, ring_dimension=16384)


def metrics(choice, queries):
    return (choice.time.total_ms(queries), choice.plan.estimate.rss_bytes, choice.memory.peak_bytes)


def all_trees(slots, targets, visited=(0,), steps=()):
    if set(targets).issubset(visited):
        keys = tuple(sorted({k for _, _, k in steps}))
        yield JointPlan(slots, tuple(range(slots)), keys, estimate(slots, keys),
                        len(steps), (Stage(targets, steps),))
        return
    for child in range(1, slots):
        if child in visited:
            continue
        for parent in visited:
            key = (child - parent) % slots
            if key > slots // 2:
                key -= slots
            step = (child, parent, key)
            yield from all_trees(slots, targets, visited + (child,), steps + (step,))


class CostTests(unittest.TestCase):
    def test_frontier_matches_exhaustive_four_slot_trees(self):
        for targets in ((0,), (1,), (0, 1, 2), (1, 3), (1, 2, 3)):
            plans = list(all_trees(4, targets))
            for queries in (1, 4):
                result = optimize_cost(4, (1, 4), [[(0, t) for t in targets]],
                                       profile=profile(4), queries=queries,
                                       memory_budget=10**8, layouts=[range(4)])
                points = {
                    (result.planning_ms + 3 * len(p.keys) + queries * (p.operations + len(targets)),
                     p.estimate.rss_bytes, estimate_memory(p).peak_bytes)
                    for p in plans
                }
                expected = {p for p in points if not any(
                    q != p and all(a <= b for a, b in zip(q, p)) for q in points
                )}
                self.assertCountEqual([metrics(c, queries) for c in result.frontier], expected)
                self.assertEqual(metrics(result.selected, queries), min(expected))

    def test_query_count_changes_the_winner(self):
        for queries, keys, operations in [(1, 1, 3), (3, 1, 3), (4, 2, 2)]:
            result = optimize_cost(8, (1, 4), [[(0, 1), (0, 3)]], profile=profile(),
                                   queries=queries, memory_budget=10**8, layouts=[range(4)])
            self.assertEqual(len(result.selected.plan.keys), keys)
            self.assertEqual(result.selected.plan.operations, operations)
            self.assertEqual({len(c.plan.keys) for c in result.frontier}, {1, 2})
            self.assertEqual(result.selected, result.frontier[0])
            json.dumps(asdict(result))
            with self.assertRaises(FrozenInstanceError):
                result.selected.strategy = "joint"

    def test_prefix_stops_before_other_layouts(self):
        def layouts():
            yield range(6)
            self.fail("consumed a second layout")

        result = optimize_cost(8, (2, 3), [[(0, 3), (3, 0)]], profile=profile(),
                               queries=10, memory_budget=10**8, layouts=layouts(), max_candidates=1)
        self.assertEqual(result.selected.strategy, "prefix")
        self.assertEqual(result.planning_ms, 1)
        self.assertEqual(result.selected.plan.operations, 2)
        self.assertEqual(len(result.frontier), 1)

    def test_common_charge_for_discarded_work(self):
        rates = PlanningTiming(2, 1, 3, 0)
        search = SearchTiming(rates, rates, 1, 0, 0, 0, 0, 1, 0)
        support = [[(0, 1), (0, 3), (0, 1)]]
        options = dict(profile=replace(profile(), search=search), queries=4, memory_budget=10**8)
        result = optimize_cost(8, (1, 4), (iter(s) for s in support),
                               layouts=(iter(range(i, i + 4)) for i in (0, 0, 1)), **options)
        single = optimize_cost(8, (1, 4), support, layouts=[range(4)], **options)
        work = single.planning_ms - (2 + 3 + 3)
        self.assertGreater(work, 0)
        self.assertEqual(result.planning_ms, 2 + 3 + 2 * 3 + 2 * work)
        for choice in result.frontier:
            self.assertEqual(choice.time.planning_ms, result.planning_ms)
        self.assertEqual(result, optimize_cost(8, (1, 4), support,
                                               layouts=[range(4), range(1, 5)], **options))

    def test_row_and_column_scan_each_stride_once(self):
        edges = [[(0, 2), (2, 0), (0, 2)]]
        options = dict(profile=profile(), queries=4, memory_budget=10**8)
        expected = optimize_cost(8, (1, 3), edges, layouts=[range(3), (0, 2, 4)], **options)
        for shape in [(1, 3), (3, 1)]:
            with self.subTest(shape=shape):
                self.assertEqual(optimize_cost(8, shape, map(iter, edges), **options), expected)

    def test_repeated_displacements_keep_full_edge_cost_and_destination_fan_in(self):
        rates = replace(profile(16), joint=PlanningTiming(0, 1, 1, 0),
                        prefix=PlanningTiming(0, 1, 0, 0), mask_edge_ms=2)
        edges = [(1, 2), (0, 1), (0, 2), (0, 2), (1, 1)]
        for limit, planning, setup in [(None, 6, 13), (1, 5, 16)]:
            with self.subTest(limit=limit):
                result = optimize_cost(16, (2, 3), [iter(edges)], profile=rates, queries=1,
                                       memory_budget=10**8, max_candidates=limit)
                self.assertEqual(result.planning_ms, planning)
                self.assertEqual(result.selected.time.setup_ms, setup)
                self.assertEqual(result.selected.plan.stages[0].offsets, (0, 1, 2))

    def test_custom_layouts_replace_defaults(self):
        support = [[(0, 3), (3, 0)]]
        options = dict(profile=profile(), queries=4, memory_budget=10**8)
        result = optimize_cost(8, (2, 3), support, **options)
        self.assertEqual(result.selected.plan.layout, (0, 1, 2, 4, 5, 6))
        custom = optimize_cost(8, (2, 3), support, layouts=[range(1, 7)], **options)
        self.assertEqual(custom.selected.plan.layout, tuple(range(1, 7)))
        self.assertEqual(custom.selected.strategy, "joint")
        self.assertEqual(custom.planning_ms, 2 + 2 + 3)

    def test_separate_budgets(self):
        key_bytes = estimate(8, (1,)).rss_bytes
        args = (8, (1, 4), [[(0, 1), (0, 3)]])
        options = dict(profile=profile(), queries=8, layouts=[range(4)])
        result = optimize_cost(*args, memory_budget=key_bytes, **options)
        self.assertEqual(len(result.selected.plan.keys), 1)
        peak = result.selected.memory.peak_bytes
        self.assertEqual(result, optimize_cost(*args, memory_budget=key_bytes,
                                               intermediate_budget=peak, **options))
        for keys, limit in ((key_bytes - 1, peak), (key_bytes, peak - 1)):
            with self.assertRaises(InfeasibleError):
                optimize_cost(*args, memory_budget=keys, intermediate_budget=limit, **options)
        identity = optimize_cost(8, (1, 1), [[(0, 0)]], profile=profile(), queries=1,
                                 memory_budget=0)
        self.assertEqual(identity.selected.plan.keys, ())

    def test_invalid_inputs(self):
        options = dict(slots=8, shape=(1, 4), stages=[[(0, 1)]], profile=profile(),
                       queries=1, memory_budget=10**8)
        for field, value, error in (
            ("slots", 4, ValueError), ("shape", (1, True), TypeError),
            ("shape", (9, 1), ValueError), ("stages", [[]], ValueError),
            ("stages", [[(0, 4)]], ValueError), ("stages", [[(0, False)]], TypeError),
            ("queries", 0, ValueError), ("queries", True, TypeError),
            ("profile", None, TypeError), ("profile", profile(rotations=(1, 2)), ValueError),
            ("profile", replace(profile(), depth=0), ValueError),
            ("memory_budget", -1, ValueError), ("memory_budget", False, TypeError),
            ("intermediate_budget", -1, ValueError), ("intermediate_budget", 1.5, TypeError),
            ("layouts", [], ValueError), ("layouts", [range(4), [0, 0, 1, 2]], ValueError),
            ("max_candidates", 0, ValueError), ("max_candidates", False, TypeError),
        ):
            with self.subTest(field=field, value=value), self.assertRaises(error):
                optimize_cost(**{**options, field: value})

        for layouts in ([], iter(())):
            with self.subTest(layouts=layouts), self.assertRaisesRegex(
                ValueError, "^provide at least one layout$"
            ) as caught:
                optimize_cost(**{**options, "layouts": layouts})
            self.assertNotIsInstance(caught.exception, InfeasibleError)

    def test_stage_costs_can_favor_more_rotations(self):
        args = (8, (1, 8), [[(0, 1)], [(0, 6)]])
        options = dict(queries=4, memory_budget=estimate(8, (1,)).rss_bytes, layouts=[range(8)])
        uniform = optimize_cost(*args, profile=profile(rotations=(1, 1)), **options)
        weighted = optimize_cost(*args, profile=profile(rotations=(20, 1)), **options)
        self.assertEqual(uniform.selected.plan.operations, 5)
        self.assertEqual(weighted.selected.plan.operations, 7)
        self.assertEqual(weighted.selected.plan.keys, (1,))
        self.assertEqual(weighted.selected.time.query_ms, 20 + 6 + 2)

    def test_intermediate_budget_can_select_more_keys(self):
        args = (8, (1, 4), [[(0, 1), (0, 3)]])
        options = dict(queries=1, memory_budget=10**8, layouts=[range(4)], profile=profile())
        result = optimize_cost(*args, **options)
        limit = result.selected.memory.peak_bytes - 1
        limited = optimize_cost(*args, intermediate_budget=limit, **options)
        self.assertEqual(len(result.selected.plan.keys), 1)
        self.assertEqual(len(limited.selected.plan.keys), 2)
        self.assertLessEqual(limited.selected.memory.peak_bytes, limit)
        self.assertEqual(limited.planning_ms, result.planning_ms)

    def test_stride_chain_reuses_one_key_even_when_all_direct_keys_fit(self):
        args = (64, (1, 12), [[(0, t) for t in (2, 4, 6, 8)]])
        result = optimize_cost(*args, queries=1, memory_budget=10**8, profile=profile(64))
        self.assertEqual(result.selected.plan.keys, (2,))
        stage, = result.selected.plan.stages
        self.assertEqual(list(stage.rotations(0, lambda i, k: (i + k) % 64)),
                         [(2, 2), (4, 4), (6, 6), (8, 8)])

    def test_layout_cost_can_stop_a_short_session(self):
        rates = replace(profile(16), joint=PlanningTiming(0, 0, 7, 0))

        def pick(q):
            return optimize_cost(16, (2, 3), [[(0, 3), (3, 0)]], profile=rates,
                                 queries=q, memory_budget=10**8)

        short, long = pick(1), pick(8)
        self.assertEqual(short.planning_ms, 7)
        self.assertEqual(short.selected.plan.operations, 2)
        self.assertGreater(long.planning_ms, short.planning_ms)
        self.assertEqual(long.selected.plan.operations, 1)

    @patch.dict("os.environ", OMP_THREAD_LIMIT="1")
    def test_respects_profile_thread_limit(self):
        for budget_bytes in (10**8, 0):
            with self.subTest(budget_bytes=budget_bytes), self.assertRaisesRegex(
                ValueError, "OMP_THREAD_LIMIT"
            ) as caught:
                optimize_cost(8, (1, 2), [[(0, 1)]], queries=1, memory_budget=budget_bytes,
                              profile=replace(profile(), threads=4))
            self.assertNotIsInstance(caught.exception, InfeasibleError)
