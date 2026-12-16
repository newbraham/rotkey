import json
import os
import subprocess
import sys
import unittest
from importlib.util import find_spec
from pathlib import Path

from examples.measure_queries import SLOTS, check_output, prefix_plan
from rotkey import estimate_ckks, plan


def run_example(case, strategy, queries, seed):
    return subprocess.run(
        [sys.executable, "-m", "examples.measure_queries", "--case", case,
         "--strategy", strategy, "--queries", str(queries), "--seed", str(seed)],
        cwd=Path(__file__).resolve().parents[1],
        capture_output=True, text=True, timeout=120,
    )


class QueryTests(unittest.TestCase):
    def test_prefix_counts_each_diagonal_once_per_stage(self):
        support = [[(0, 0), (0, 1), (0, 2), (1, 3), (2, 4), (0, 4)], [(0, 4)]]
        budget = estimate_ckks(plan(SLOTS, [1, 2]), threads=4).rss_bytes
        result = prefix_plan((1, 5), support, memory_budget=budget, threads=4)
        self.assertEqual(result.layout, (0, 1, 2, 3, 4))
        self.assertEqual(result.keys, (1, 4))
        self.assertEqual(result.operations, 4)
        first, second = result.stages
        self.assertEqual(dict(first.rotations(0, int.__add__)), {0: 0, 1: 1, 2: 2, 4: 4})
        self.assertEqual(dict(second.rotations(10, int.__add__)), {4: 14})

    def test_rejects_nonpositive_query_count_before_loading_bindings(self):
        for queries in (0, -1):
            result = run_example("ring", "prefix", queries, 42)
            self.assertEqual(result.returncode, 2)
            self.assertIn("--queries must be positive", result.stderr)
            self.assertEqual(result.stdout, "")

    @unittest.skipUnless(find_spec("numpy"), "Requires NumPy")
    def test_rejects_invalid_padding_even_when_logical_results_match(self):
        import numpy as np

        layout = np.array([2])
        decoded = np.zeros(SLOTS)
        decoded[layout] = 1
        logical = decoded[layout]
        expected = np.ones(1)
        self.assertEqual(check_output(decoded, logical, layout, expected), 0)
        for bad in (1.0, np.nan, np.inf):
            decoded[-1] = bad
            with self.subTest(bad=bad), self.assertRaises(RuntimeError):
                check_output(decoded, logical, layout, expected)

    def native_hashes(self, case, cap, depth, strategy):
        result = run_example(case, strategy, 2, 42)
        self.assertEqual(result.returncode, 0, result.stderr)
        row = json.loads(result.stdout)
        self.assertEqual((row["case"], row["strategy"]), (case, strategy))
        self.assertEqual((row["queries"], row["seed"]), (2, 42))
        self.assertEqual((row["slots"], row["threads"], row["depth"]), (4096, 4, depth))
        limit = estimate_ckks(plan(SLOTS, range(1, cap + 1)), depth=depth, threads=4)
        self.assertEqual(row["budget_bytes"], limit.rss_bytes + 2**20)
        self.assertLessEqual(row["estimated_key_bytes"], row["budget_bytes"])
        self.assertLessEqual(len(row["keys"]), cap)
        self.assertGreater(row["rotations"], 0)
        self.assertGreater(row["planning_ms"], 0)
        self.assertGreater(row["setup_ms"], 0)
        total = row["planning_ms"] + row["setup_ms"]
        self.assertEqual(len(row["samples"]), 2)
        hashes = []
        for sample in row["samples"]:
            self.assertLess(sample["max_error"], 1e-5)
            self.assertGreater(sample["query_ms"], 0)
            total += sample["query_ms"]
            self.assertAlmostEqual(sample["cumulative_ms"], total)
            self.assertRegex(sample["input_sha256"], "^[0-9a-f]{64}$")
            hashes.append(sample["input_sha256"])
        self.assertNotEqual(*hashes)
        return hashes

    @unittest.skipUnless(os.environ.get("ROTKEY_TEST_OPENFHE") == "1", "OpenFHE tests are opt-in")
    @unittest.skipUnless(find_spec("numpy") and find_spec("openfhe"), "Requires NumPy and OpenFHE")
    def test_native_queries_match_across_strategies(self):
        for case, cap, depth in (("ring", 6, 2), ("fir", 7, 3)):
            with self.subTest(case=case):
                prefix = self.native_hashes(case, cap, depth, "prefix")
                joint = self.native_hashes(case, cap, depth, "joint")
                self.assertEqual(prefix, joint)
