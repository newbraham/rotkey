import unittest
from itertools import combinations
from random import Random

from rotkey import estimate_ckks, optimize, plan
from rotkey._search import _radices


def exact_cost(slots, offsets, frequencies, capacity):
    best = float("inf")
    for keys in combinations(range(1, slots), capacity):
        distance = {0: 0}
        for depth in range(1, slots):
            reached = {(x + k) % slots for x in distance for k in keys}
            for x in reached:
                distance.setdefault(x, depth)
        if all(x % slots in distance for x in offsets):
            best = min(best, sum(distance[x % slots] * w for x, w in zip(offsets, frequencies)))
    return best


class OptimizationTests(unittest.TestCase):
    def assert_valid(self, result, slots, offsets, frequencies):
        self.assertTrue(result.feasible)
        p = result.plan
        self.assertEqual(p.offsets, tuple(offsets))
        self.assertEqual(result.frequencies, tuple(frequencies))
        self.assertEqual(len(p.paths), len(offsets))
        for offset, steps in zip(offsets, p.paths):
            self.assertEqual(sum(steps) % slots, offset % slots)
            if offset % slots == 0:
                self.assertEqual(steps, ())
        self.assertEqual(p.keys, tuple(sorted({k for steps in p.paths for k in steps})))
        self.assertTrue(all(0 < abs(k) <= slots // 2 for k in p.keys))
        self.assertEqual(p.operations, sum(map(len, p.paths)))
        self.assertEqual(result.weighted_operations, sum(w * len(s) for w, s in zip(frequencies, p.paths)))
        self.assertGreaterEqual(result.margin_bytes, 0)
        self.assertEqual(result.margin_bytes, result.memory_budget - result.estimate.rss_bytes)
        self.assertEqual(result.shortfall_bytes, 0)

    def test_exact_matches_independent_enumeration(self):
        offsets = [0, -3, 1, 9, -1, 3, 4, 8, 1]
        frequencies = [5, 3, 17, 7, 1, 2, 4, 9, 11]
        for capacity in range(1, 6):
            budget = estimate_ckks(plan(8, range(1, capacity + 1)), threads=1).rss_bytes
            result = optimize(8, iter(offsets), frequencies=iter(frequencies), memory_budget=budget, threads=1)
            self.assert_valid(result, 8, offsets, frequencies)
            self.assertEqual(result.estimate, estimate_ckks(result.plan, threads=1))
            self.assertEqual(result.weighted_operations, exact_cost(8, offsets, frequencies, capacity))
            self.assertEqual(result.plan.paths[2], result.plan.paths[3])
            self.assertLessEqual(len(result.plan.keys), capacity)

    def test_sixteen_slots_matches_independent_enumeration(self):
        offsets = [-5, 4, 2, 13, 1, 6, 3]
        frequencies = [6, 9, 12, 2, 1, 3, 5]
        result = optimize(16, offsets, frequencies=frequencies, memory_budget=11 << 20, threads=1)
        self.assert_valid(result, 16, offsets, frequencies)
        self.assertEqual(result.method, "exact")
        self.assertEqual(result.weighted_operations, exact_cost(16, offsets, frequencies, 3))

    def test_exact_search_depends_on_capacity_as_well_as_slots(self):
        offsets = [2, 3, -8, 13, 14]
        small = optimize(32, offsets, memory_budget=8 << 20, threads=1)
        self.assertEqual(small.method, "exact")
        self.assertEqual(small.weighted_operations, exact_cost(32, offsets, [1] * 5, 2))
        large = optimize(32, offsets, memory_budget=14 << 20, threads=1)
        self.assertEqual(large.method, "heuristic")
        self.assert_valid(large, 32, offsets, [1] * 5)

    def test_frequency_changes_selected_keys_without_expanding_requests(self):
        for hot in [1, -1]:
            result = optimize(8, [hot, -hot], frequencies=[10**12, 1], memory_budget=5 << 20, threads=1)
            self.assertEqual(result.plan.keys, (hot,))
            self.assertEqual(result.weighted_operations, 10**12 + 7)
            self.assertEqual(result.margin_bytes, 0)

    def test_direct_and_identity(self):
        result = optimize(16, [0, 16], memory_budget=0)
        self.assert_valid(result, 16, [0, 16], [1, 1])
        self.assertEqual(result.plan.keys, ())
        offsets = [5, -11, -2, 0]
        result = optimize(16, offsets, memory_budget=100 << 20, depth=4, scale_bits=48, threads=2)
        self.assertEqual(result.plan, plan(16, offsets))
        self.assertEqual(result.estimate, estimate_ckks(result.plan, depth=4, scale_bits=48, threads=2))

    def test_infeasible_reports_the_one_key_minimum(self):
        minimum = estimate_ckks(plan(16, [1]), threads=4).rss_bytes
        result = optimize(16, [-3, 2], memory_budget=minimum - 1, threads=4)
        self.assertFalse(result.feasible)
        self.assertIsNone(result.plan)
        self.assertIsNone(result.weighted_operations)
        self.assertEqual(result.estimate.rss_bytes, minimum)
        self.assertEqual(result.shortfall_bytes, 1)
        self.assertEqual(result.margin_bytes, -1)

    def test_large_workload_beats_or_matches_viable_fixed_bases(self):
        d = 128
        offsets = [x for i in range(1, d) for x in (i, i - d, d * i)]
        freq = [30 if x == -7 else 1 for x in offsets]
        settings = dict(threads=4, ring_dimension=32768)
        budget = estimate_ckks(plan(d * d, offsets, radix=2), **settings).rss_bytes
        result = optimize(d * d, offsets, frequencies=freq, memory_budget=budget, **settings)
        self.assert_valid(result, d * d, offsets, freq)
        self.assertEqual(result.method, "heuristic")
        self.assertEqual(result.estimate, estimate_ckks(result.plan, **settings))
        for radix in range(2, 17):
            fixed = plan(d * d, offsets, radix=radix)
            if estimate_ckks(fixed, **settings).rss_bytes <= budget:
                self.assertLessEqual(result.weighted_operations, sum(f * len(p) for f, p in zip(freq, fixed.paths)))

    def test_matrix_rotations_across_the_slot_boundary(self):
        side = 173
        slots = 32768
        offsets = [s for i in range(1, side) for s in (i, i - side, i * side)]
        settings = dict(threads=4, ring_dimension=2 * slots)
        budget = estimate_ckks(plan(slots, range(1, 63)), **settings).rss_bytes
        result = optimize(slots, offsets, memory_budget=budget, **settings)
        self.assert_valid(result, slots, offsets, [1] * len(offsets))
        self.assertEqual(result.weighted_operations, 62 + 2 * (len(offsets) - 62))

    def test_sparse_weighted_shifts_improve_on_popular_keys(self):
        slots = 16384
        rng = Random(407111 + slots)
        offsets = rng.sample(range(1, slots), 413)
        order = list(range(1, len(offsets) + 1))
        rng.shuffle(order)
        frequencies = [12 if i <= 6 else 1 for i in order]
        settings = dict(threads=4, ring_dimension=2 * slots)
        budget = estimate_ckks(plan(slots, range(1, 27)), **settings).rss_bytes
        result = optimize(slots, offsets, frequencies=frequencies, memory_budget=budget, **settings)
        self.assert_valid(result, slots, offsets, frequencies)
        self.assertLess(result.weighted_operations, 1707)
        reverse = optimize(slots, reversed(offsets), frequencies=reversed(frequencies),
                           memory_budget=budget, **settings)
        self.assertEqual(reverse.plan.paths, result.plan.paths[::-1])

    def test_wide_stencil_matches_best_fixed_cost(self):
        slots = 65536
        offsets = [256 * i + j for i in range(-3, 4) for j in range(-3, 4) if i or j]
        settings = dict(threads=4, ring_dimension=2 * slots)
        budget = estimate_ckks(plan(slots, offsets, radix=256), **settings).rss_bytes
        result = optimize(slots, offsets, memory_budget=budget, **settings)
        self.assert_valid(result, slots, offsets, [1] * len(offsets))
        self.assertEqual(result.weighted_operations, 78)

    def test_clustered_shifts_bound_the_large_capacity_scan(self):
        offsets = range(31744, 32769)
        candidates = set(_radices(offsets, 1024))
        self.assertEqual(max(candidates), 1024)

    def test_sparse_large_shifts_with_common_remainders(self):
        slots = 2**28
        radix = 65537
        offsets = [i * radix + j for i in (2, 3, 4) for j in (23, 19000, 53000)]
        settings = dict(threads=1, ring_dimension=2 * slots)
        fixed = plan(slots, offsets, radix=radix)
        budget = estimate_ckks(fixed, **settings).rss_bytes
        result = optimize(slots, offsets, memory_budget=budget, **settings)
        self.assert_valid(result, slots, offsets, [1] * len(offsets))
        self.assertLessEqual(result.weighted_operations, fixed.operations)

    def test_fixed_radices_above_sixteen_with_dilation_and_aliases(self):
        slots = 65536
        settings = dict(threads=4, ring_dimension=2 * slots)
        for width, dilation in [(256, 1), (112, 2), (61, 5)]:
            with self.subTest(width=width, dilation=dilation):
                offsets = [
                    dilation * (row * width + col)
                    for row in range(-3, 4) for col in range(-3, 4)
                    if row or col
                ]
                offsets += [0, slots + offsets[1], offsets[3] - slots]
                weights = [1] * 48 + [8, 15, 3]
                fixed = plan(slots, offsets, radix=width * dilation)
                budget = estimate_ckks(fixed, **settings).rss_bytes
                result = optimize(slots, offsets, frequencies=weights, memory_budget=budget, **settings)
                self.assert_valid(result, slots, offsets, weights)
                self.assertLessEqual(result.weighted_operations, sum(
                    w * len(p) for w, p in zip(weights, fixed.paths)
                ))

    def test_large_slots_short_paths_across_wraparound(self):
        slots = 131072
        settings = dict(ring_dimension=2 * slots, threads=4)
        keys = [1, -3, 7, -25, 103, -394, 1907, slots // 2]
        offsets = keys + [i + j for i, j in combinations(keys, 2)]
        frequencies = [100] * len(keys) + [1] * (len(offsets) - len(keys))
        budget = estimate_ckks(plan(slots, keys), **settings).rss_bytes
        result = optimize(slots, offsets, frequencies=frequencies, memory_budget=budget, **settings)
        self.assert_valid(result, slots, offsets, frequencies)
        self.assertEqual(result.weighted_operations, 100 * len(keys) + 2 * (len(offsets) - len(keys)))

    def test_tight_budget_and_common_factor(self):
        offsets = [4, -4, 8, -20]
        result = optimize(64, offsets, memory_budget=5 << 20, threads=1)
        self.assert_valid(result, 64, offsets, [1] * 4)
        self.assertEqual(len(result.plan.keys), 1)
        self.assertEqual(result, optimize(64, offsets, memory_budget=5 << 20, threads=1))

    def test_prefers_a_representable_route_to_an_oversized_one(self):
        offsets = [1, *range(-128, 0)]
        freq = [10**9] + [1] * 128
        result = optimize(8192, offsets, frequencies=freq, memory_budget=5 << 20, threads=1)
        self.assert_valid(result, 8192, offsets, freq)
        self.assertEqual(len(result.plan.keys), 1)
        self.assertLessEqual(result.plan.operations, 1_000_000)
        self.assertLessEqual(result.weighted_operations, 8191 * 10**9 + sum(range(1, 129)))

    def test_exact_improves_over_binary_and_preserves_aliases(self):
        offsets = [1, 2, 3, -1, 19, 16]
        freq = [5, 3, 40, 2, 1, 8]
        result = optimize(16, offsets, frequencies=freq, memory_budget=11 << 20, threads=1)
        self.assert_valid(result, 16, offsets, freq)
        self.assertEqual(result.method, "exact")
        self.assertEqual(result.plan.paths[2], result.plan.paths[4])
        self.assertEqual(result.weighted_operations, 54)
        self.assertEqual(result.plan.keys, (-1, 1, 3))

    def test_invalid_inputs(self):
        for freq in ([1], [1, 0], [True, 1], [-1, 1], [1.5, 2], [1, 2, 3]):
            with self.subTest(freq=freq), self.assertRaises((TypeError, ValueError)):
                optimize(16, [1, 2], frequencies=freq, memory_budget=0)
        for budget in (-1, True, 1.5, "8MiB"):
            with self.subTest(budget=budget), self.assertRaises((TypeError, ValueError)):
                optimize(16, [1], memory_budget=budget)
        with self.assertRaises(ValueError):
            optimize(16, [], memory_budget=0)
        with self.assertRaises(ValueError):
            optimize(16, [0], memory_budget=0, scale_bits=1)
