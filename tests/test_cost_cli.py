import json
import subprocess
import sys
import unittest
from dataclasses import asdict
from pathlib import Path
from tempfile import TemporaryDirectory

from rotkey.timing import PlanningTiming, StageTiming, TimeProfile


class CostCommandTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.rates = Path(folder.name, "rates.json")
        self.workload = Path(folder.name, "pairs.json")
        self.workload.write_text(json.dumps({
            "shape": [1, 4], "stages": [[[0, 1], [0, 3]]], "layouts": [[0, 1, 2, 3]],
        }))
        base = PlanningTiming(1, 0, 0, 0)
        profile = TimeProfile("local", 8, 16384, 2, 50, 1, base, base,
                              0, 3, 0, 0, 0, (StageTiming(1, 1, 0),))
        self.rates.write_text(json.dumps(asdict(profile)))

    def invoke(self, *args):
        return subprocess.run(
            [sys.executable, "-m", "rotkey", "joint", "--slots", "8",
             "--workload", self.workload, "--memory-budget", "48MiB", *args],
            text=True, capture_output=True,
        )

    def test_json_horizon_and_limits(self):
        for queries, keys in ((1, 1), (4, 2)):
            proc = self.invoke("--profile", self.rates, "--queries", str(queries),
                               "--intermediate-budget", "16MiB", "--json")
            self.assertEqual(proc.returncode, 0, proc.stderr)
            result = json.loads(proc.stdout)
            self.assertEqual(result["queries"], queries)
            self.assertEqual(result["environment"], "local")
            self.assertEqual(result["selected"], result["frontier"][0])
            self.assertEqual(len(result["selected"]["plan"]["keys"]), keys)
            self.assertLessEqual(result["selected"]["memory"]["peak_bytes"], 16 * 2**20)
            self.assertGreater(result["planning_ms"], 0)
            costs = result["selected"]["time"]
            self.assertEqual(result["total_ms"], result["planning_ms"] + costs["setup_ms"]
                             + queries * costs["query_ms"])
            self.assertEqual(result["average_ms"], result["total_ms"] / queries)

    def test_text_and_early_stop(self):
        proc = self.invoke("--profile", self.rates, "--queries", "2", "--max-candidates", "1")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        for label in ("Total", "Average", "Frontier: 1", "Keys:", "Stage 1", "Peak"):
            self.assertIn(label, proc.stdout)

    def test_cost_options_fail_cleanly(self):
        pair = ("--profile", self.rates, "--queries", "1")
        for args in (("--queries", "1"), ("--profile", self.rates),
                     ("--intermediate-budget", "8MiB"), ("--max-candidates", "2"),
                     (*pair, "--depth", "3"), (*pair, "--threads", "2"),
                     (*pair, "--queries", "1" + "0" * 400),
                     (*pair, "--queries", "0")):
            with self.subTest(args=args):
                proc = self.invoke(*args)
                self.assertEqual(proc.returncode, 2, proc.stderr)
                self.assertNotIn("Traceback", proc.stderr)
                self.assertFalse(proc.stdout)
        self.rates.write_text("{}")
        proc = self.invoke(*pair)
        self.assertEqual(proc.returncode, 2)
        self.assertNotIn("Traceback", proc.stderr)

    def test_infeasible_budgets_exit_with_status_one(self):
        pair = ("--profile", self.rates, "--queries", "1", "--json")
        for extra in (("--intermediate-budget", "1"), ("--memory-budget", "1MiB")):
            with self.subTest(extra=extra):
                proc = self.invoke(*pair, *extra)
                self.assertEqual(proc.returncode, 1, proc.stderr)
                self.assertIn("rotkey joint:", proc.stderr)
                self.assertNotIn("Traceback", proc.stderr)
                self.assertEqual(proc.stdout, "")
