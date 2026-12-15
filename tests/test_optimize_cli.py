import json
import subprocess
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory


class OptimizeCommandTests(unittest.TestCase):
    def run_cli(self, data, *args):
        with TemporaryDirectory() as tmp:
            path = Path(tmp, "input.json")
            path.write_text(data, encoding="utf-8")
            return subprocess.run(
                [sys.executable, "-m", "rotkey", "optimize", "--slots", "16", "--threads", "1",
                 "--workload", str(path), "--memory-budget", *args],
                text=True, capture_output=True,
            )

    def test_json_budget_and_rows(self):
        data = '[{"offset":1,"frequency":20},{"offset":-1,"frequency":1},{"offset":17,"frequency":3}]'
        proc = self.run_cli(data, "5MiB", "--json")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        result = json.loads(proc.stdout)
        self.assertEqual(result["plan"]["keys"], [1])
        self.assertEqual(result["plan"]["offsets"], [1, -1, 17])
        self.assertEqual(result["frequencies"], [20, 1, 3])
        self.assertEqual(result["weighted_operations"], 38)
        self.assertEqual(result["margin_bytes"], 0)
        self.assertTrue(result["feasible"])

    def test_infeasible_is_not_an_invalid_request(self):
        proc = self.run_cli('[{"offset":1,"frequency":1}]', "5242879", "--json")
        self.assertEqual(proc.returncode, 1, proc.stderr)
        result = json.loads(proc.stdout)
        self.assertFalse(result["feasible"])
        self.assertIsNone(result["plan"])
        self.assertEqual(result["shortfall_bytes"], 1)
        self.assertEqual(result["estimate"]["rss_bytes"], 5242880)

    def test_invalid_budget_and_workload(self):
        for data, budget in [
            ("bad json", "1GiB"), ("{}", "1MiB"), ("[]", "2KiB"),
            ('[{"offset":1,"frequency":true}]', "1MiB"),
            ('[{"offset":1,"frequency":3,"extra":0}]', "1GiB"),
            ('[{"offset":1}]', "1GiB"), ('[{"offset":1,"frequency":1}]', "1MB"),
        ]:
            with self.subTest(data=data, budget=budget):
                proc = self.run_cli(data, budget)
                self.assertEqual(proc.returncode, 2)
                self.assertNotIn("Traceback", proc.stderr)
                self.assertIn("error:", proc.stderr)

    def test_repeated_rows_do_not_expand_into_unbounded_json(self):
        rows = [{"offset": x, "frequency": 1} for x in [1, -1] * 124]
        proc = self.run_cli(json.dumps(rows), "5MiB", "--slots", "8192", "--json")
        self.assertEqual(proc.returncode, 2)
        self.assertIn("steps", proc.stderr)
        self.assertEqual(proc.stdout, "")

    def test_text_output(self):
        proc = self.run_cli('[{"offset":2,"frequency":7}]', "1GiB")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("Weighted operations: 7", proc.stdout)
        self.assertIn("RSS", proc.stdout)
