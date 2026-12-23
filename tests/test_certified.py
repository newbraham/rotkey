import math
import unittest
from fractions import Fraction

from rotkey import InfeasibleError, estimate_ckks, plan
from rotkey.certified import _rotation_bound, certify
from rotkey.memory import estimate_memory


def budget(keys, *, depth=2):
    return estimate_ckks(plan(8, range(1, keys + 1)), depth=depth, threads=1).rss_bytes


def counts(result):
    return (len(result.keys), *(value for stage in result.stages
                                for value in (len(stage.steps), len(stage.offsets))))


def fixed_plan(targets, keys, *, depth=2, **kwargs):
    return certify(8, (1, 8), [[(0, offset) for offset in stage] for stage in targets],
                   memory_budget=budget(keys, depth=depth), layouts=[range(8)],
                   threads=1, depth=depth, **kwargs)


class CertifiedTests(unittest.TestCase):
    def test_frontier_witnesses_rotate_and_use_only_their_shared_keys(self):
        targets = ((1, 3, 5), (0, 2, 4))
        result = fixed_plan(targets, 2, depth=3)
        self.assertEqual(tuple(map(counts, result.frontier)), ((1, 5, 3, 4, 3), (2, 3, 3, 2, 3)))
        self.assertEqual(result.selected, result.frontier[1])
        self.assertEqual(result.rival, result.frontier[0])
        self.assertEqual(result.radius_squared, Fraction(4))
        self.assertGreater(result.stats.strengthened_pruned, 0)
        self.assertGreater(result.stats.solved, 0)
        for witness in result.frontier:
            with self.subTest(keys=witness.keys):
                used = set()

                def rotate(value, key):
                    used.add(key)
                    shift = key % 8
                    return value[shift:] + value[:shift]

                for index, (stage, offsets) in enumerate(zip(witness.stages, targets)):
                    data = tuple(range(index * 8, (index + 1) * 8))
                    actual = tuple(stage.rotations(data, rotate))
                    self.assertCountEqual(actual, [(i, data[i:] + data[:i]) for i in offsets])
                self.assertEqual(used, set(witness.keys))
                self.assertEqual(witness.operations, sum(len(stage.steps) for stage in witness.stages))
                self.assertEqual(witness.estimate, estimate_ckks(witness, depth=3, threads=1))
                self.assertLessEqual(witness.estimate.rss_bytes, budget(2, depth=3))

    def test_frontier_plans_fit_the_evaluator_at_minimum_depth(self):
        targets = ((1, 3, 5), (0, 2, 4))
        with self.assertRaisesRegex(ValueError, "depth"):
            fixed_plan(targets, 2, depth=2)
        for witness in fixed_plan(targets, 2, depth=3).frontier:
            with self.subTest(keys=witness.keys):
                usage = estimate_memory(witness)
                self.assertEqual([s.product_level for s in usage.stages], [1, 3])
                self.assertGreater(usage.peak_bytes, 0)

    def test_tight_budget_can_select_a_key_that_is_not_a_target(self):
        result = fixed_plan(((2, 3),), 1)
        self.assertEqual(result.selected.keys, (1,))
        self.assertEqual(counts(result.selected), (1, 3, 2))
        stage = result.selected.stages[0]
        self.assertEqual(list(stage.rotations(0, lambda offset, key: (offset + key) % 8)),
                         [(2, 2), (3, 3)])

    def test_frontier_preserves_stage_tradeoffs_with_the_same_key_count(self):
        result = fixed_plan(((1,), (3,)), 2, depth=3)
        self.assertEqual(tuple(map(counts, result.frontier)),
                         ((1, 1, 1, 3, 1), (1, 3, 1, 1, 1), (2, 1, 1, 1, 1)))
        weighted = fixed_plan(((1,), (3,)), 2, depth=3, weights=(3, 1, 1, 2, 1))
        self.assertEqual(counts(weighted.selected), (1, 3, 1, 1, 1))

    def test_rational_weights_and_query_count_at_the_stability_boundary(self):
        weights = (Fraction(1, 2), Fraction(1, 2), 1)
        result = fixed_plan(((1, 3, 5),), 2, weights=iter(weights), queries=2)
        self.assertEqual(result.weights, weights)
        self.assertEqual(result.queries, 2)
        self.assertEqual(counts(result.selected), (2, 3, 3))
        self.assertEqual(result.radius_squared, Fraction(4))
        self.assertIsInstance(result.radius_squared, Fraction)
        self.assertTrue(result.stable(Fraction(2)))
        self.assertFalse(result.stable(Fraction(201, 100)))
        unbatched = fixed_plan(((1, 3, 5),), 2, weights=weights)
        self.assertEqual(unbatched.radius_squared, Fraction(2))

    def test_center_tie_is_stable_at_one_and_selects_first_count_vector(self):
        result = fixed_plan(((1, 3, 5),), 2, weights=(2, 1, 1))
        self.assertEqual(counts(result.selected), (1, 5, 3))
        self.assertEqual(counts(result.rival), (2, 3, 3))
        self.assertEqual(result.radius_squared, Fraction(1))
        self.assertTrue(result.stable(1))
        self.assertFalse(result.stable(Fraction(1001, 1000)))

    def test_padded_layout_and_universal_certificate(self):
        stages = [[(0, 3), (3, 0), (1, 4), (4, 1)]]
        result = certify(8, (2, 3), stages, memory_budget=budget(2), threads=1)
        self.assertEqual(result.selected.layout, (0, 1, 2, 4, 5, 6))
        self.assertEqual(counts(result.selected), (1, 1, 1))
        self.assertEqual(result.frontier, (result.selected,))
        self.assertEqual(result.radius_squared, math.inf)
        self.assertIsNone(result.rival)
        self.assertTrue(result.stable(10**100))

    def test_identity_requires_no_budget(self):
        result = certify(8, (1, 1), [[(0, 0)]], memory_budget=0, threads=1)
        self.assertEqual(counts(result.selected), (0, 0, 1))
        self.assertEqual(result.selected.estimate.rss_bytes, 0)
        self.assertEqual(list(result.selected.stages[0].rotations("source", self.fail)),
                         [(0, "source")])

    def test_width_pruning_accounts_for_every_key_set(self):
        result = fixed_plan(((1, 2, 3, 4),), 4)
        stats = result.stats
        total = sum(math.comb(7, width) for width in range(5))
        self.assertEqual(stats.pruned + stats.solved + stats.infeasible, total)
        self.assertGreater(stats.solved, 0)
        self.assertGreater(stats.base_pruned, 0)

    def test_empty_layouts_are_distinct_from_an_insufficient_budget(self):
        stages = [[(0, 1)]]
        for layouts in ([], iter(())):
            with self.subTest(layouts=layouts), self.assertRaisesRegex(
                ValueError, "^provide at least one layout$"
            ) as caught:
                certify(8, (1, 8), stages, layouts=layouts, memory_budget=budget(1), threads=1)
            self.assertNotIsInstance(caught.exception, InfeasibleError)
        with self.assertRaisesRegex(InfeasibleError, "^no feasible rotation plan within the memory budget$"):
            certify(8, (1, 8), stages, layouts=iter([range(8)]),
                    memory_budget=budget(1) - 1, threads=1)

    def test_invalid_inputs(self):
        defaults = dict(slots=8, shape=(1, 8), stages=[[(0, 1)]],
                        memory_budget=budget(2), threads=1)
        cases = [
            ({"slots": 32}, ValueError),
            ({"bound": "unknown"}, ValueError),
            ({"memory_budget": True}, TypeError),
            ({"memory_budget": -1}, ValueError),
            ({"shape": (0, 1)}, ValueError),
            ({"stages": []}, ValueError),
            ({"stages": [[(0, 8)]]}, ValueError),
            ({"depth": True}, TypeError),
            ({"scale_bits": 60}, ValueError),
            ({"threads": 0}, ValueError),
            ({"queries": True}, TypeError),
            ({"queries": 0}, ValueError),
            ({"weights": (1, 1)}, ValueError),
            ({"weights": (1, 0, 1)}, ValueError),
            ({"weights": (1, -1, 1)}, ValueError),
            ({"weights": (True, 1, 1)}, TypeError),
            ({"weights": (1, 1.0, 1)}, TypeError),
            ({"layouts": [(0,) * 8]}, ValueError),
        ]
        for values, error in cases:
            with self.subTest(values=values), self.assertRaises(error):
                certify(**(defaults | values))
        result = certify(**defaults)
        for factor, error in [(True, TypeError), (1.0, TypeError), (Fraction(1, 2), ValueError)]:
            with self.subTest(factor=factor), self.assertRaises(error):
                result.stable(factor)

    def test_combined_bound_prunes_more_without_changing_frontier_or_stability(self):
        problem = ((2, 6), (1, 4, 7))
        default = fixed_plan(problem, 2, depth=3, bound="path")
        combined = fixed_plan(problem, 2, depth=3, bound="combined")
        self.assertGreater(combined.stats.strengthened_pruned, default.stats.strengthened_pruned)
        self.assertEqual(combined.frontier, default.frontier)
        self.assertEqual(combined.radius_squared, default.radius_squared)

    def test_rotation_bound_uses_zero_cost_targets_and_disjoint_auxiliary_parents(self):
        self.assertEqual(_rotation_bound(8, (0, 1, 2), (1,), bound="path"), 2)
        self.assertEqual(_rotation_bound(8, (3,), (1,), bound="path"), 3)
        self.assertEqual(_rotation_bound(8, (2, 4, 6), (1, 3), bound="path"), 4)
        self.assertEqual(_rotation_bound(8, (2, 4, 6), (1, 3), bound="combined"), 5)
        self.assertEqual(_rotation_bound(8, (2, 4), (1, 3), bound="combined"), 3)
        self.assertEqual(_rotation_bound(8, (1,), (-2,), bound="path"), math.inf)

    def test_suffix_prunes_more_without_changing_frontier_or_stability(self):
        settings = dict(slots=16, shape=(1, 16), stages=[[(0, 5), (0, 12)], [(0, 2)]],
                        memory_budget=estimate_ckks(plan(16, (1, 2)), depth=3, threads=1).rss_bytes,
                        layouts=[range(16)], threads=1, depth=3, weights=(4, 2, 1, 3, 1))
        default = certify(**settings)
        combined = certify(**settings, bound="combined")
        suffix = certify(**settings, bound="suffix")
        self.assertEqual(suffix.radius_squared, Fraction(3, 2))
        for result in (default, combined):
            self.assertEqual(suffix.frontier, result.frontier)
            self.assertEqual(suffix.selected, result.selected)
            self.assertEqual(suffix.rival, result.rival)
            self.assertEqual(suffix.radius_squared, result.radius_squared)
            self.assertGreater(suffix.stats.strengthened_pruned, result.stats.strengthened_pruned)
            self.assertLess(suffix.stats.solved, result.stats.solved)

    def test_suffix_bound_strengthens_combined_for_disjoint_reverse_balls(self):
        targets = (0, 4, 12, 12)
        keys = (1, -1)
        self.assertEqual(_rotation_bound(16, targets, keys, bound="combined"), 5)
        self.assertEqual(_rotation_bound(16, targets, keys, bound="suffix"), 8)
        self.assertEqual(_rotation_bound(16, (3, 9), (1,), bound="suffix"), 9)

    def test_suffix_preserves_frontier_when_reverse_paths_overlap(self):
        settings = dict(slots=16, shape=(1, 16),
                        stages=[[(0, 5), (0, 9)], [(0, 1), (0, 3)]],
                        memory_budget=estimate_ckks(plan(16, (1, 2)), depth=3, threads=1).rss_bytes,
                        layouts=[range(16)], threads=1, depth=3)
        combined = certify(**settings, bound="combined")
        suffix = certify(**settings, bound="suffix")
        self.assertEqual(suffix.frontier, combined.frontier)

    def test_suffix_preserves_other_bounds_at_their_guards(self):
        for targets, keys, expected in [
            ((0, 0), (), 0),
            ((1, 2), (2,), math.inf),
            ((3, 3), (1,), 3),
            ((3, 5), (1, -1), 4),
            ((2, 4, 6), (1, 3), 5),
        ]:
            with self.subTest(targets=targets, keys=keys):
                self.assertEqual(_rotation_bound(8, targets, keys, bound="suffix"), expected)


if __name__ == "__main__":
    unittest.main()
