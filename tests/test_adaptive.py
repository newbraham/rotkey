import json
import subprocess
import sys
import unittest
from fractions import Fraction
from pathlib import Path

from rotkey import InfeasibleError, estimate_ckks, plan
from rotkey.adaptive import optimize_adaptive
from rotkey.certified import certify


def workload(slots=8, shifts=(1, 3, 5), **options):
    return dict(slots=slots, shape=(1, slots), stages=[[(0, s) for s in shifts]],
                layouts=[range(slots)], memory_budget=48 * 1024**2, threads=1,
                queries=2, factor=2) | options


class AdaptiveTests(unittest.TestCase):
    def test_tie_at_boundary_and_strict_loss_just_outside(self):
        tied = optimize_adaptive(**workload())
        self.assertTrue(tied.stable)
        self.assertEqual(tied.reason, "stable")
        self.assertIsNone(tied.rival)
        self.assertIsNone(tied.radius_squared)
        self.assertEqual((len(tied.selected.keys), tied.selected.operations), (2, 3))

        outside = optimize_adaptive(**workload(factor=2 + Fraction(1, 10**30)))
        self.assertIs(outside.stable, False)
        self.assertEqual(outside.reason, "weight_uncertainty")
        self.assertEqual(outside.radius_squared, 4)
        self.assertEqual((len(outside.rival.keys), outside.rival.operations), (1, 5))

    def test_zero_budget_for_search_still_checks_whole_layout_bounds(self):
        for slots in (8, 4096):
            with self.subTest(slots=slots):
                result = optimize_adaptive(**workload(slots, (0, 1, 2), max_candidates=0))
                self.assertEqual(result.reason, "stable")
                self.assertEqual(result.examined, 0)
                self.assertEqual(result.selected.operations, 2)
        identity = optimize_adaptive(**workload(8, (0,), memory_budget=0, max_candidates=0))
        self.assertTrue(identity.stable)
        self.assertEqual(identity.selected.keys, ())

    def test_zero_limit_still_checks_later_layouts_in_a_one_shot_input(self):
        layouts = [(0, 1, 3), (0, 1, 3), (0, 1, 2)]
        options = workload(shape=(1, 3), shifts=(1, 2), factor=1, max_candidates=0)
        result = optimize_adaptive(**(options | dict(layouts=map(iter, layouts))))
        self.assertEqual(result.selected.layout, (0, 1, 2))
        self.assertTrue(result.stable)
        self.assertEqual(result.examined, 0)
        with self.assertRaises(ValueError):
            optimize_adaptive(**(options | dict(layouts=iter([*layouts, (0, 1, 1)]))))

    def test_search_limit_is_not_weight_uncertainty(self):
        for limit in (0, 1):
            with self.subTest(limit=limit):
                result = optimize_adaptive(**workload(factor=3, max_candidates=limit))
                self.assertIsNone(result.stable)
                self.assertEqual(result.reason, "candidate_limit")
                self.assertEqual(result.examined, limit)
                self.assertIsNone(result.rival)
                self.assertIsNone(result.radius_squared)
                self.assertLessEqual(result.selected.estimate.rss_bytes, 48 * 1024**2)

    def test_large_period_with_one_key_and_unresolved_second_key(self):
        cap = estimate_ckks(plan(64, [1]), threads=1).rss_bytes
        one = optimize_adaptive(**workload(64, (2, 6), memory_budget=cap))
        self.assertTrue(one.stable)
        self.assertEqual(one.selected.operations, 3)
        tradeoff = optimize_adaptive(**workload(64, (2, 6), factor=3))
        self.assertIs(tradeoff.stable, False)
        self.assertEqual(tradeoff.radius_squared, 2)
        self.assertEqual(tradeoff.rival.operations, 3)
        unknown = optimize_adaptive(**workload(64, (1, 4, 11), factor=3))
        self.assertIsNone(unknown.stable)
        self.assertEqual(unknown.reason, "slot_limit")

    def test_multiple_stages_and_custom_iterators_match_exact_search(self):
        stages = [[(0, 5), (0, 3)], [(0, 2), (0, 0)]]
        layouts = [range(8), (0, 2, 1, 3, 4, 6, 5, 7)]
        weights = [4, Fraction(1, 2), 1, 3, 1]
        options = dict(memory_budget=12 * 1024**2, threads=1, queries=3, depth=3)
        exact = certify(8, (1, 8), stages, weights=weights, layouts=layouts, **options)
        for bound in ("path", "combined", "suffix"):
            with self.subTest(bound=bound):
                result = optimize_adaptive(
                    8, (1, 8), (iter(s) for s in stages), layouts=map(iter, layouts),
                    weights=iter(weights), factor=5, bound=bound, **options,
                )
                self.assertIs(result.stable, exact.stable(5))
                self.assertEqual(result.radius_squared, exact.radius_squared)
                self.assertEqual(result.selected.operations, exact.selected.operations)

    def test_center_tie_is_stable_only_for_fixed_prices(self):
        options = workload(queries=1, weights=[2, 1, 1], factor=1)
        self.assertTrue(optimize_adaptive(**options).stable)
        result = optimize_adaptive(**(options | {"factor": Fraction(1001, 1000)}))
        self.assertIs(result.stable, False)
        self.assertEqual(result.radius_squared, 1)

    def test_search_finds_a_cheaper_plan_than_the_initial_choice(self):
        options = workload(shifts=(1, 3, 7))
        initial = optimize_adaptive(**options, max_candidates=0)
        result = optimize_adaptive(**options)
        self.assertIsNone(initial.stable)
        self.assertEqual(len(initial.selected.keys), 3)
        self.assertTrue(result.stable)
        self.assertEqual(len(result.selected.keys), 2)
        self.assertEqual(result.selected.operations, 3)

    def test_one_key_walk_can_exclude_the_remaining_distances_at_the_limit(self):
        result = optimize_adaptive(
            4096, (1, 3), [[(0, 1), (0, 2)]], layouts=[(0, 3, 9)], threads=1,
            factor=2, queries=2, memory_budget=48 * 1024**2, max_candidates=1,
        )
        self.assertEqual(result.examined, 1)
        self.assertEqual(result.radius_squared, 2)
        self.assertEqual(result.rival.keys, (3,))
        self.assertEqual(dict(result.rival.stages[0].rotations(0, int.__add__)), {3: 3, 9: 9})

    def test_opposite_targets_use_the_shortest_two_sided_walk(self):
        cap = estimate_ckks(plan(4096, [1]), threads=1).rss_bytes
        result = optimize_adaptive(
            4096, (1, 3), [[(0, 1), (0, 2)]], layouts=[(0, 3, 4093)],
            threads=1, factor=2, memory_budget=cap, max_candidates=1,
        )
        self.assertTrue(result.stable)
        self.assertEqual(result.selected.operations, 2049)

    def test_invalid_inputs_and_unaffordable_key(self):
        for options, error in [
            (dict(factor=True), TypeError), (dict(factor=1.5), TypeError),
            (dict(factor=Fraction(1, 2)), ValueError), (dict(max_candidates=-1), ValueError),
            (dict(max_candidates=True), TypeError), (dict(layouts=[]), ValueError),
            (dict(bound="unknown"), ValueError), (dict(weights=[1, 2]), ValueError),
            (dict(memory_budget=0), InfeasibleError),
        ]:
            with self.subTest(options=options), self.assertRaises(error):
                optimize_adaptive(**workload(**options))


class AdaptiveCommandTests(unittest.TestCase):
    def run_cli(self, *options):
        path = Path(__file__).resolve().parents[1] / "examples" / "cost.json"
        return subprocess.run(
            [sys.executable, "-m", "rotkey", "adaptive", "--slots", "8", "--threads", "1",
             "--memory-budget", "48MiB", "--workload", str(path), "--queries", "4", *options],
            capture_output=True, text=True,
        )

    def test_json_distinguishes_all_three_answers(self):
        for factor, limit, stable, reason in [
            ("2", "64", True, "stable"), ("5/2", "64", False, "weight_uncertainty"),
            ("5/2", "0", None, "candidate_limit"),
        ]:
            proc = self.run_cli("--factor", factor, "--max-candidates", limit, "--json")
            self.assertEqual(proc.returncode, 0, proc.stderr)
            result = json.loads(proc.stdout)
            self.assertIs(result["stable"], stable)
            self.assertEqual(result["reason"], reason)
            self.assertEqual(result["factor"], factor)
            self.assertEqual(result["radius_squared"], "4" if stable is False else None)
            self.assertEqual(result["rival"] is not None, stable is False)

    def test_text_and_errors(self):
        text = self.run_cli("--factor", "3", "--bound", "suffix", "--weights", "1,1,1")
        self.assertEqual(text.returncode, 0, text.stderr)
        self.assertIn("weight_uncertainty", text.stdout)
        self.assertIn("Rival", text.stdout)
        for args, status in [((), 2), (("--factor", "1/0"), 2), (("--factor", "0"), 2),
                             (("--factor", "2", "--memory-budget", "0"), 1)]:
            proc = self.run_cli(*args)
            self.assertEqual(proc.returncode, status, proc.stderr)
            self.assertEqual(proc.stdout, "")
            self.assertNotIn("Traceback", proc.stderr)
