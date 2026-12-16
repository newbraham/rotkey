import json
import unittest
from dataclasses import FrozenInstanceError, asdict, replace
from math import inf, nan, nextafter

from rotkey import estimate_ckks, plan
from rotkey.joint import optimize_joint
from rotkey.timing import (
    PlanningTiming, PlanningWork, SearchTiming, StageTiming, TimeEstimate, TimeProfile,
    estimate_time,
)


class TimingTests(unittest.TestCase):
    def setUp(self):
        self.profile = TimeProfile(
            "test", 8, 16384, 3, 50, 1,
            prefix=PlanningTiming(1, 2, 3, 4), joint=PlanningTiming(5, 6, 7, 8),
            setup_base_ms=10, key_ms=20, mask_ms=30, mask_edge_ms=40, query_base_ms=50,
            stages=(StageTiming(2, 3, 5),),
        )
        self.search = SearchTiming(
            PlanningTiming(0, 0, 0, 0), PlanningTiming(2, 3, 4, 5),
            0.1, 0.2, 0.3, 0.4, 0.5, 0.6, 0.7,
        )
        self.identity = optimize_joint(
            8, (1, 2), [[(0, 0), (1, 1)]], memory_budget=0, depth=3, threads=1,
        )

    def test_prefix_identity_pays_for_one_mask_but_no_rotations_or_additions(self):
        cost = estimate_time(self.identity, self.profile, strategy="prefix", edges=2)
        self.assertEqual(cost, TimeEstimate(16, 120, 53))
        self.assertEqual(cost.fixed_ms, 136)
        self.assertEqual(cost.total_ms(1), 189)
        self.assertEqual(cost.total_ms(4), 348)
        self.assertEqual(cost.average_ms(4), 87)

    def test_joint_shares_keys_across_stages_and_intermediates_within_a_stage(self):
        support = [[(0, 0), (0, 1), (1, 2), (0, 3)], [(0, 1), (1, 2)]]
        budget = estimate_ckks(plan(8, [1]), depth=3, threads=1).rss_bytes
        selected = optimize_joint(
            8, (1, 4), support, depth=3, threads=1, memory_budget=budget,
            layouts=[range(4), range(1, 5), range(2, 6)],
        )
        profile = replace(self.profile, stages=(*self.profile.stages, StageTiming(7, 11, 13)))
        cost = estimate_time(
            selected, profile, strategy="joint", edges=6, layouts=3, extra_planning_ms=4,
        )
        self.assertEqual(cost, TimeEstimate(210, 390, 93))
        with self.assertRaises(ValueError):
            estimate_time(selected, profile, strategy="joint", edges=3)

    def test_key_generation_counts_distinct_keys(self):
        budget = estimate_ckks(plan(8, [1, 2]), depth=3, threads=1).rss_bytes
        selected = optimize_joint(
            8, (1, 4), [[(0, 1), (0, 2)]], depth=3, threads=1, memory_budget=budget,
        )
        cost = estimate_time(selected, self.profile, strategy="joint", edges=2)
        self.assertEqual(cost.setup_ms, 190)

    def test_counted_search_replaces_only_planning_rates(self):
        profile = replace(self.profile, search=self.search)
        work = PlanningWork(searches=1, targets=2, radix_trials=3, swap_layers=4,
                            bfs_edges=5, tree_edges=6, tree_visits=7)
        for strategy, layouts, expected in [("prefix", 1, 14.25), ("joint", 3, 64.25)]:
            with self.subTest(strategy=strategy):
                cost = estimate_time(
                    self.identity, profile, strategy=strategy, edges=2, layouts=layouts,
                    extra_planning_ms=0.25, work=work,
                )
                self.assertEqual(cost, TimeEstimate(expected, 120, 53))

    def test_counted_search_rounds_once(self):
        profile = replace(self.profile, search=self.search)
        cost = estimate_time(self.identity, profile, strategy="prefix", edges=2,
                             work=PlanningWork(searches=3))
        self.assertEqual(cost.planning_ms, 0.3)

    def test_search_requires_both_counts_and_rates(self):
        profile = replace(self.profile, search=self.search)
        for rates, work, expected in [
            (self.profile, PlanningWork(searches=3), 17),
            (profile, None, 17),
            (profile, PlanningWork(), 1),
        ]:
            with self.subTest(work=work):
                cost = estimate_time(self.identity, rates, strategy="prefix", edges=2,
                                     work=work, extra_planning_ms=1)
                self.assertEqual(cost, TimeEstimate(expected, 120, 53))

    def test_profile_round_trip(self):
        data = json.loads(json.dumps(asdict(self.profile)))
        self.assertEqual(TimeProfile.from_dict(data), self.profile)
        del data["search"]
        self.assertEqual(TimeProfile.from_dict(data), self.profile)
        self.assertIsInstance(data["prefix"], dict)
        profile = replace(self.profile, search=self.search)
        data = json.loads(json.dumps(asdict(profile)))
        self.assertEqual(TimeProfile.from_dict(data), profile)
        self.assertIsInstance(data["search"]["joint"], dict)
        with self.assertRaises(FrozenInstanceError):
            self.search.targets_ms = 0
        with self.assertRaises(FrozenInstanceError):
            self.profile.stages[0].rotation_ms = 0

    def test_profile_must_match_the_plan(self):
        for name, value in [
            ("slots", 16), ("ring_dimension", 32768), ("depth", 2), ("scale_bits", 49),
            ("threads", 2), ("stages", self.profile.stages * 2),
        ]:
            profile = replace(self.profile, **{name: value})
            with self.subTest(name=name), self.assertRaises(ValueError):
                estimate_time(self.identity, profile, strategy="joint", edges=2)

    def test_invalid_profile(self):
        for name, value, error in [
            ("environment", "  ", ValueError), ("environment", None, TypeError),
            ("slots", 3, ValueError), ("ring_dimension", 8, ValueError),
            ("ring_dimension", None, TypeError), ("threads", 0, ValueError),
            ("scale_bits", 60, ValueError), ("depth", -1, ValueError),
            ("stages", (), ValueError), ("stages", (None,), TypeError),
            ("prefix", {}, TypeError), ("joint", None, TypeError), ("search", {}, TypeError),
        ]:
            with self.subTest(name=name, value=value), self.assertRaises(error):
                replace(self.profile, **{name: value})

    def test_invalid_costs(self):
        for value, error in [(-1, ValueError), (inf, ValueError), (nan, ValueError),
                             (False, TypeError), ("1", TypeError)]:
            with self.subTest(value=value):
                with self.assertRaises(error):
                    StageTiming(0, value, 0)
                with self.assertRaises(error):
                    PlanningTiming(0, 0, 0, value)
                with self.assertRaises(error):
                    replace(self.search, bfs_edges_ms=value)
                with self.assertRaises(error):
                    replace(self.profile, mask_edge_ms=value)
                with self.assertRaises(error):
                    TimeEstimate(value, 0, 0)
                with self.assertRaises(error):
                    estimate_time(self.identity, self.profile, strategy="joint", edges=2,
                                  extra_planning_ms=value)

    def test_invalid_search_rates_and_counts(self):
        for name in ("prefix", "joint"):
            with self.subTest(name=name), self.assertRaises(TypeError):
                replace(self.search, **{name: None})
        profile = replace(self.profile, search=self.search)
        with self.assertRaises(TypeError):
            estimate_time(self.identity, profile, strategy="joint", edges=2, work={})
        work = PlanningWork()
        for count, error in [(-1, ValueError), (True, TypeError), (1.0, TypeError),
                             (inf, TypeError), (nan, TypeError), ("1", TypeError)]:
            work.tree_visits = count
            with self.subTest(count=count), self.assertRaises(error):
                estimate_time(self.identity, profile, strategy="joint", edges=2, work=work)

    def test_invalid_search_arguments(self):
        for name, value, error in [
            ("edges", 0, ValueError), ("edges", True, TypeError),
            ("layouts", 0, ValueError), ("layouts", 1.0, TypeError),
            ("layouts", 2, ValueError), ("strategy", "other", ValueError),
        ]:
            options = dict(strategy="prefix", edges=2)
            options[name] = value
            with self.subTest(name=name, value=value), self.assertRaises(error):
                estimate_time(self.identity, self.profile, **options)
        shifted = replace(self.identity, layout=(1, 2))
        with self.assertRaises(ValueError):
            estimate_time(shifted, self.profile, strategy="prefix", edges=2)
        empty = replace(self.identity.stages[0], offsets=())
        with self.assertRaises(ValueError):
            estimate_time(replace(self.identity, stages=(empty,)), self.profile,
                          strategy="joint", edges=2)

    def test_invalid_query_counts(self):
        cost = TimeEstimate(1, 2, 3)
        for queries, error in [(0, ValueError), (-1, ValueError), (True, TypeError),
                               (1.0, TypeError)]:
            with self.subTest(queries=queries):
                with self.assertRaises(error):
                    cost.total_ms(queries)
                with self.assertRaises(error):
                    cost.average_ms(queries)

    def test_first_strict_win(self):
        other = TimeEstimate(2, 3, 3)
        for fixed, query, expected in [
            (4, 3, 1), (5, 3, None), (6, 3, None),
            (3, 4, 1), (4, 4, None), (5, 4, None),
            (5, 2, 1), (6, 2, 2), (10, 1, 3), (11, 1, 4),
        ]:
            with self.subTest(fixed=fixed, query=query):
                self.assertEqual(TimeEstimate(0, fixed, query).first_faster_than(other), expected)

    def test_decimal_ties_and_close_wins(self):
        profile = replace(self.profile, joint=PlanningTiming(0, 0.1, 0, 0))
        cost = estimate_time(self.identity, profile, strategy="joint", edges=3)
        self.assertEqual(cost.planning_ms, 0.3)
        other = TimeEstimate(0, cost.setup_ms, cost.query_ms + 0.1)
        self.assertEqual(cost.total_ms(3), other.total_ms(3))
        self.assertEqual(cost.first_faster_than(other), 4)
        self.assertEqual(replace(cost, planning_ms=nextafter(0.3, 0)).first_faster_than(other), 3)
        self.assertIsNone(TimeEstimate(0.1, 0.2, 0).first_faster_than(TimeEstimate(0, 0.3, 0)))

    def test_strict_win_beyond_float_precision(self):
        tiny = TimeEstimate(0, 0, 1e-20)
        self.assertEqual(TimeEstimate(1, 0, 0).first_faster_than(tiny), 10**20 + 1)
