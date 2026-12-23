import unittest
from fractions import Fraction

from rotkey import InfeasibleError, StepLimitError, estimate_ckks, plan
from rotkey.certified import certify
from rotkey.fast import optimize_fast
from rotkey.memory import estimate_memory


def budget(slots, count, depth=2):
    return estimate_ckks(plan(slots, range(1, count + 1)), depth=depth, threads=1).rss_bytes


class FastTests(unittest.TestCase):
    def test_identity_needs_no_keys_and_includes_the_zero_mask(self):
        result = optimize_fast(8, (1, 2), [[(1, 1), (1, 1)]], memory_budget=0)
        self.assertEqual(result.keys, ())
        self.assertEqual(result.operations, 0)
        self.assertEqual(result.estimate.rss_bytes, 0)
        self.assertEqual(result.stages[0].offsets, (0,))
        self.assertEqual(list(result.stages[0].rotations(5, lambda *_: self.fail())), [(0, 5)])

    def test_padded_layout_reuses_a_single_key(self):
        stages = [[(0, 3), (3, 0), (1, 4), (4, 1)]]
        result = optimize_fast(8, (2, 3), stages, threads=1, memory_budget=budget(8, 1))
        self.assertEqual(result.operations, 1)
        self.assertEqual(result.keys, (4,))
        self.assertEqual(result.stages[0].offsets, (4,))

    def test_padding_separates_equal_linear_shifts_across_a_row_boundary(self):
        edges = [(0, 1), (1, 2), (2, 3), (0, 3), (3, 0)]
        result = optimize_fast(8, (2, 3), map(iter, [edges]), threads=1,
                               memory_budget=budget(8, 1))
        self.assertEqual(result.layout, (0, 1, 2, 4, 5, 6))
        self.assertEqual(result.stages[0].offsets, (1, 2, 4))

    def test_repeated_shift_still_validates_late_indices(self):
        for edge, error in [((False, 1), TypeError), ((1, 2.0), TypeError),
                            ((-1, 0), ValueError), ((2, 3), ValueError)]:
            with self.subTest(edge=edge), self.assertRaises(error):
                edges = iter([(0, 1), (1, 2), edge])
                optimize_fast(8, (1, 3), [edges], memory_budget=10**8)

    def test_irregular_layout_and_shared_keys_produce_the_requested_values(self):
        layout = (31, 0, 6, 2, 9, 16)
        stages = [[(0, 1), (2, 0), (3, 4), (5, 5)], [(4, 5), (5, 4), (1, 2)]]
        limit = budget(32, 2, depth=3)
        result = optimize_fast(32, (2, 3), map(iter, stages), layouts=iter([iter(layout)]),
                               threads=1, depth=3, memory_budget=limit)
        self.assertEqual(result.layout, layout)
        self.assertLessEqual(result.estimate.rss_bytes, limit)
        self.assertEqual(result.estimate, estimate_ckks(plan(32, result.keys), depth=3, threads=1))
        self.assertEqual(len(estimate_memory(result).stages), 2)
        data = list(range(32))
        calls = []

        def rotate(values, shift):
            calls.append(shift)
            return values[shift:] + values[:shift]

        for tree, edges in zip(result.stages, stages, strict=True):
            outputs = dict(tree.rotations(data, rotate))
            offsets = {(layout[s] - layout[d]) % 32 for d, s in edges}
            self.assertEqual(set(outputs), offsets)
            for d, s in edges:
                self.assertEqual(outputs[(layout[s] - layout[d]) % 32][layout[d]], layout[s])
        self.assertEqual(len(calls), result.operations)
        self.assertEqual(tuple(sorted(set(calls))), result.keys)

    def test_invalid_settings(self):
        for options, error in [
            (dict(memory_budget=-1), ValueError), (dict(memory_budget=True), TypeError),
            (dict(queries=0), ValueError), (dict(queries=False), TypeError),
            (dict(weights=(1, 2)), ValueError), (dict(weights=(1, 0, 1)), ValueError),
            (dict(weights=(1, False, 1)), TypeError), (dict(weights=(1, 1.5, 1)), TypeError),
            (dict(layouts=iter(())), ValueError), (dict(layouts=[(0, 1), (1, 1)]), ValueError),
            (dict(threads=0), ValueError), (dict(depth=0), ValueError),
        ]:
            with self.subTest(options=options), self.assertRaises(error):
                optimize_fast(8, (1, 2), [[(0, 0)]], **(dict(memory_budget=0) | options))
        with self.assertRaises(InfeasibleError) as caught:
            optimize_fast(8, (1, 2), [[(0, 1)]], memory_budget=budget(8, 1) - 1, threads=1)
        self.assertNotIsInstance(caught.exception, StepLimitError)

    def test_queries_amortize_key_price_and_reuse_a_shared_prefix(self):
        args = dict(slots=8, shape=(1, 8), stages=[[(0, 1), (0, 3)]], layouts=[range(8)],
                    weights=(2, Fraction(3, 2), 1), threads=1, memory_budget=budget(8, 2))
        for queries, keys, calls in [(1, 1, 3), (4, 2, 2)]:
            with self.subTest(queries=queries):
                fast = optimize_fast(**args, queries=queries)
                self.assertEqual((len(fast.keys), fast.operations), (keys, calls))
                optimum = certify(**args, queries=queries).selected
                self.assertEqual((keys, calls), (len(optimum.keys), optimum.operations))

    def test_two_keys_allow_large_offsets_without_walking_the_whole_period(self):
        n = 4096
        edges = [(0, 1), (0, 2048), (0, 2049)]
        result = optimize_fast(n, (1, n), [edges], memory_budget=budget(n, 2), threads=1)
        self.assertLessEqual(len(result.keys), 2)
        self.assertLess(result.operations, 128)
        self.assertEqual(dict(result.stages[0].rotations(0, lambda a, k: (a + k) % n)),
                         {1: 1, 2048: 2048, 2049: 2049})

    def test_negative_chain_produces_each_parent_before_its_children(self):
        edges = [(0, i % 32) for i in range(-4, 5)]
        result = optimize_fast(32, (1, 32), [edges], layouts=[range(32)], threads=1,
                               memory_budget=budget(32, 2))
        self.assertEqual(result.keys, (-1, 1))
        self.assertEqual(result.operations, 8)
        outputs = dict(result.stages[0].rotations(0, lambda a, k: (a + k) % 32))
        self.assertEqual(outputs, {i: i for _, i in edges})

    def test_shared_steps_count_once_toward_the_expansion_limit(self):
        edges = [(0, i) for i in range(1, 1501)]
        result = optimize_fast(2048, (1, 1501), [edges], layouts=[range(1501)],
                               threads=1, memory_budget=budget(2048, 1))
        self.assertEqual(result.operations, 1500)
        outputs = dict(result.stages[0].rotations(0, lambda a, k: (a + k) % 2048))
        self.assertEqual(outputs, {i: i for _, i in edges})

    def test_long_single_key_walk_is_rejected_before_expansion(self):
        slots = 1 << 26
        cap = estimate_ckks(plan(slots, [1]), ring_dimension=2 * slots, threads=1)
        with self.assertRaisesRegex(StepLimitError, "step limit"):
            optimize_fast(slots, (1, 3), [[(0, 1), (0, 2)]], layouts=[(0, 1, slots // 2)],
                          ring_dimension=2 * slots, threads=1, memory_budget=cap.rss_bytes)

    def test_stage_mask_prices_change_the_preferred_layout(self):
        layouts = [(0, 1, 2, 3), (0, 1, 3, 2)]
        stages = [[(0, 1), (1, 2)], [(0, 1), (1, 3)]]
        for layout, weights in zip(layouts, [(1, 1, 8, 1, 1), (1, 1, 1, 1, 8)]):
            with self.subTest(weights=weights):
                result = optimize_fast(8, (1, 4), stages, layouts=layouts, depth=3,
                                       weights=weights, memory_budget=budget(8, 3, 3), threads=1)
                self.assertEqual(result.layout, layout)
                self.assertEqual(sorted(len(t.offsets) for t in result.stages), [1, 2])
