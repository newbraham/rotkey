import math
import unittest
from collections import Counter
from fractions import Fraction
from itertools import combinations
from random import Random
from types import SimpleNamespace

from examples.measure_queries import evaluate
from rotkey import PlanningWork, estimate_ckks, optimize, plan
from rotkey.certified import certify
from rotkey.cost import optimize_cost
from rotkey.joint import optimize_joint
from rotkey.memory import estimate_memory
from rotkey.timing import PlanningTiming, StageTiming, TimeEstimate, TimeProfile, estimate_time
from tests.test_memory import Trace


def budget(slots, keys, *, depth=2):
    return estimate_ckks(plan(slots, range(keys + 1)), depth=depth, threads=1).rss_bytes


def counts(joint):
    return (
        len(joint.keys),
        *(value for stage in joint.stages for value in (len(stage.steps), len(stage.offsets))),
    )


def dominates(left, right):
    return all(a <= b for a, b in zip(left, right, strict=True))


class CrossValidationTests(unittest.TestCase):
    def assert_memory_matches_evaluate_trace(self, selected):
        trace = Trace()
        pair = SimpleNamespace(publicKey=None, secretKey=None)
        tables = [dict.fromkeys(stage.offsets) for stage in selected.stages]
        evaluate(trace, pair, selected.stages, tables, SimpleNamespace(tolist=list))
        self.assertFalse(trace.live)

        usage = estimate_memory(selected)
        ring = selected.estimate.ring_dimension
        depth = selected.estimate.depth

        def size(level_counts):
            limbs = sum((depth + 2 - level) * n for level, n in level_counts.items())
            return 16 * ring * limbs

        for stage, calls in zip(usage.stages, trace.stages, strict=True):
            peak = max(calls, key=size)
            self.assertEqual(stage.peak_bytes, size(peak))
            self.assertEqual(stage.peak_live, max(c.total() for c in calls))
            self.assertEqual(stage.peak_by_level, tuple(sorted(peak.items())))
        all_calls = [call for calls in trace.stages for call in calls]
        self.assertEqual(usage.peak_bytes, max(map(size, all_calls)))
        self.assertEqual(usage.peak_live, max(c.total() for c in all_calls))
        self.assertEqual(usage.peak_by_level, tuple(sorted(max(all_calls, key=size).items())))
        return usage

    def test_optimize_never_worse_than_feasible_fixed_radices_and_respects_lower_bound(self):
        rng = Random(2026)
        for slots in (8, 16, 32, 64):
            for _ in range(12):
                offsets = [rng.randint(-slots, slots) for _ in range(rng.randint(2, 10))]
                frequencies = [rng.randint(1, 15) for _ in offsets]
                capacity = rng.randint(1, 4)
                limit = budget(slots, capacity)
                result = optimize(
                    slots, offsets, frequencies=frequencies, memory_budget=limit, threads=1,
                )
                self.assertTrue(result.feasible)
                self.assertLessEqual(len(result.plan.keys), capacity)
                self.assertLessEqual(result.estimate.rss_bytes, limit)

                merged = Counter()
                for offset, freq in zip(offsets, frequencies, strict=True):
                    shift = offset % slots
                    if shift:
                        merged[shift] += freq
                popular = sorted(merged.values(), reverse=True)
                lower_bound = sum(popular) + sum(popular[capacity:])
                self.assertGreaterEqual(result.weighted_operations, lower_bound)

                for radix in (2, 3, 4, 8):
                    fixed = plan(slots, offsets, radix=radix)
                    if estimate_ckks(fixed, threads=1).rss_bytes <= limit:
                        fixed_cost = sum(
                            freq * len(path)
                            for freq, path in zip(frequencies, fixed.paths, strict=True)
                        )
                        self.assertLessEqual(result.weighted_operations, fixed_cost)

    def test_exact_optimize_matches_independent_subset_enumeration(self):
        rng = Random(7)
        slots = 8
        all_keys = [k for k in range(1 - slots // 2, slots // 2 + 1) if k]
        for _ in range(20):
            offsets = [rng.randint(-8, 8) for _ in range(rng.randint(1, 6))]
            frequencies = [rng.randint(1, 10) for _ in offsets]
            capacity = rng.randint(1, 2)
            limit = budget(slots, capacity)
            result = optimize(slots, offsets, frequencies=frequencies, memory_budget=limit, threads=1)
            expected_method = "exact" if len(set(o % slots for o in offsets) - {0}) > capacity else "direct"
            self.assertEqual(result.method, expected_method)

            best = math.inf
            for width in range(capacity + 1):
                for keys in combinations(all_keys, width):
                    dist = {0: 0}
                    frontier = [0]
                    while frontier:
                        next_frontier = []
                        for node in frontier:
                            for key in keys:
                                nxt = (node + key) % slots
                                if nxt not in dist:
                                    dist[nxt] = dist[node] + 1
                                    next_frontier.append(nxt)
                        frontier = next_frontier
                    if all((o % slots) in dist for o in offsets):
                        cost = sum(f * dist[o % slots] for o, f in zip(offsets, frequencies, strict=True))
                        best = min(best, cost)
            self.assertEqual(result.weighted_operations, best)

    def test_joint_and_cost_never_beat_certified_pareto_frontier(self):
        rng = Random(42)
        for trial in range(30):
            slots = rng.choice((4, 8))
            rows = rng.randint(1, min(4, slots))
            cols = rng.randint(1, slots // rows)
            size = rows * cols
            stage_count = rng.randint(1, 2)
            depth = max(2, 2 * stage_count - 1)
            stages = [
                [(rng.randrange(size), rng.randrange(size)) for _ in range(rng.randint(1, 5))]
                for _ in range(stage_count)
            ]
            capacity = rng.randint(1, min(3, slots - 1))
            limit = budget(slots, capacity, depth=depth)
            fixed_layout = [range(size)] if trial % 2 else None

            path_cert = certify(
                slots, (rows, cols), stages, memory_budget=limit,
                layouts=fixed_layout, depth=depth, threads=1, bound="path",
            )
            for bound in ("combined", "suffix"):
                other = certify(
                    slots, (rows, cols), stages, memory_budget=limit,
                    layouts=fixed_layout, depth=depth, threads=1, bound=bound,
                )
                self.assertEqual(other.frontier, path_cert.frontier)
                self.assertEqual(other.selected, path_cert.selected)
                self.assertEqual(other.rival, path_cert.rival)
                self.assertEqual(other.radius_squared, path_cert.radius_squared)
                self.assertGreaterEqual(other.stats.strengthened_pruned, path_cert.stats.strengthened_pruned)

            cert_vectors = [counts(w) for w in path_cert.frontier]
            joint = optimize_joint(
                slots, (rows, cols), stages, memory_budget=limit,
                layouts=fixed_layout, depth=depth, threads=1,
            )
            self.assertTrue(any(dominates(cv, counts(joint)) for cv in cert_vectors))

            ring = joint.estimate.ring_dimension
            base = PlanningTiming(1, 0, 0, 0)
            profile = TimeProfile(
                "xval", slots, ring, depth, 50, 1, base, base,
                0, 3, 1, 0, 0, tuple(StageTiming(2, 1, 0) for _ in stages),
            )
            cost_res = optimize_cost(
                slots, (rows, cols), stages, profile=profile, queries=rng.randint(1, 6),
                memory_budget=limit, layouts=fixed_layout,
            )
            for choice in cost_res.frontier:
                self.assertTrue(any(dominates(cv, counts(choice.plan)) for cv in cert_vectors))
                usage = self.assert_memory_matches_evaluate_trace(choice.plan)
                self.assertEqual(choice.memory, usage)

    def test_certified_stability_box_matches_adversarial_corner_prices(self):
        rng = Random(99)
        for _ in range(25):
            slots = 8
            stages = [[(0, rng.randrange(slots)) for _ in range(rng.randint(2, 5))]]
            weights = tuple(Fraction(rng.randint(1, 5), rng.randint(1, 4)) for _ in range(3))
            queries = rng.randint(1, 4)
            cert = certify(
                slots, (1, slots), stages, memory_budget=budget(slots, 3),
                queries=queries, weights=weights, layouts=[range(slots)], threads=1,
            )
            if cert.rival is None:
                self.assertTrue(math.isinf(cert.radius_squared))
                self.assertTrue(cert.stable(10**9))
                continue
            num, den = cert.radius_squared.numerator, cert.radius_squared.denominator
            scale = 1000
            root = math.isqrt(num * den * scale * scale)
            inside = max(Fraction(1), Fraction(root, den * scale))
            outside = Fraction(root + 1, den * scale)
            self.assertTrue(cert.stable(inside))
            self.assertFalse(cert.stable(outside))

            effective = (weights[0], weights[1] * queries, weights[2] * queries)
            sel_vec, riv_vec = counts(cert.selected), counts(cert.rival)
            inside_gap = sum(
                (w / inside if b > a else w * inside) * (b - a)
                for w, a, b in zip(effective, sel_vec, riv_vec, strict=True)
            )
            outside_gap = sum(
                (w / outside if b > a else w * outside) * (b - a)
                for w, a, b in zip(effective, sel_vec, riv_vec, strict=True)
            )
            self.assertGreaterEqual(inside_gap, 0)
            self.assertLess(outside_gap, 0)

    def test_time_estimate_crossover_and_work_accounting(self):
        rng = Random(123)
        for _ in range(50):
            a = TimeEstimate(rng.randint(0, 8) / 2, rng.randint(0, 8) / 2, rng.randint(0, 8) / 2)
            b = TimeEstimate(rng.randint(0, 8) / 2, rng.randint(0, 8) / 2, rng.randint(0, 8) / 2)
            first = a.first_faster_than(b)
            fa = Fraction(str(a.planning_ms)) + Fraction(str(a.setup_ms))
            fb = Fraction(str(b.planning_ms)) + Fraction(str(b.setup_ms))
            qa, qb = Fraction(str(a.query_ms)), Fraction(str(b.query_ms))
            if first is None:
                self.assertGreaterEqual(fa + qa, fb + qb)
                self.assertGreaterEqual(qa, qb)
            else:
                self.assertLess(fa + first * qa, fb + first * qb)
                if first > 1:
                    self.assertGreaterEqual(fa + (first - 1) * qa, fb + (first - 1) * qb)

        work = PlanningWork()
        joint = optimize_joint(
            8, (2, 3), [[(0, 3), (3, 0), (1, 4), (4, 1)]],
            memory_budget=budget(8, 2), threads=1, work=work,
        )
        base = PlanningTiming(1, 0, 0, 0)
        profile = TimeProfile(
            "xval", 8, joint.estimate.ring_dimension, 2, 50, 1, base, base,
            1, 2, 1, 0, 1, (StageTiming(1, 1, 0),),
        )
        estimate = estimate_time(joint, profile, strategy="joint", edges=4, work=work)
        self.assertGreater(estimate.total_ms(1), 0)
        self.assertLessEqual(estimate.average_ms(4), estimate.total_ms(1))


if __name__ == "__main__":
    unittest.main()
