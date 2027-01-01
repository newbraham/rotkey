import json
import subprocess
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from rotkey import estimate_ckks, plan


class JointCommandTests(unittest.TestCase):
    def run_cli(self, path, *args, budget="8MiB", slots=8):
        return subprocess.run(
            [sys.executable, "-m", "rotkey", "joint", "--slots", str(slots), "--threads", "1",
             "--memory-budget", budget, "--workload", str(path), *args],
            text=True, capture_output=True,
        )

    def test_hoisted_session_cost_and_prices(self):
        example = Path(__file__).resolve().parents[1] / "examples" / "hoist.json"
        proc = self.run_cli(example, "--hoisted", "--queries", "8", "--json",
                            slots=16, budget="64MiB")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        data = json.loads(proc.stdout)
        self.assertEqual(len(data["plan"]["keys"]), 4)
        self.assertEqual(data["queries"], 8)
        self.assertEqual((data["setup"], data["query"], data["total"]), ("4", "17/2", "72"))
        proc = self.run_cli(example, "--hoisted", "--hoist-prices", "4,1,1/4,3/4,1/4",
                            slots=16, budget="64MiB")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("Total (Q=1): 14", proc.stdout)
        self.assertIn("Operations: 8", proc.stdout)

    def test_hoisted_rejects_conflicting_options(self):
        example = Path(__file__).resolve().parents[1] / "examples" / "hoist.json"
        for args in [("--fast", "--hoisted"), ("--hoisted", "--profile", "x"),
                     ("--level-weighted",), ("--fast", "--level-weighted"),
                     ("--hoist-prices", "1,1,1,1,1"), ("--hoisted", "--hoist-prices", "1"),
                     ("--hoisted", "--hoist-prices", "1,1,0.25,3/4,1/4"),
                     ("--hoisted", "--hoist-prices", "1,0,1,1,1"), ("--hoisted", "--queries", "0")]:
            with self.subTest(args=args):
                proc = self.run_cli(example, *args, slots=16)
                self.assertEqual(proc.returncode, 2)
                self.assertIn("rotkey joint: error:", proc.stderr)
                self.assertNotIn("Traceback", proc.stderr)

    def test_hoisted_level_weighted_cli_and_plan_json(self):
        workload = {
            "shape": [1, 32],
            "stages": [
                [[0, 5], [0, 11]],
                [[0, 1], [0, 2]],
                [[0, 1], [0, 2], [0, 3], [0, 4], [0, 5], [0, 6], [0, 8], [0, 10]],
            ],
            "layouts": [list(range(32))],
        }
        budget = str(estimate_ckks(plan(32, range(1, 3)), depth=5, threads=1).rss_bytes)
        with TemporaryDirectory() as tmp:
            path = Path(tmp, "ms.json")
            path.write_text(json.dumps(workload), encoding="utf-8")
            proc = self.run_cli(
                path, "--hoisted", "--level-weighted", "--depth", "5",
                "--queries", "20", "--json", slots=32, budget=budget,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            report = json.loads(proc.stdout)
            self.assertEqual(report["plan"]["keys"], [1, 5])

            exported = self.run_cli(
                path, "--hoisted", "--level-weighted", "--depth", "5",
                "--queries", "20", "--plan-json", slots=32, budget=budget,
            )
            self.assertEqual(exported.returncode, 0, exported.stderr)
            plan_doc = json.loads(exported.stdout)
            self.assertEqual(plan_doc["format"], "rotkey.plan")
            self.assertIs(plan_doc["hoisting"], True)
            self.assertEqual(plan_doc["keys"], [1, 5])

    def test_fast_uses_joint_json_and_accepts_queries_without_a_profile(self):
        example = Path(__file__).resolve().parents[1] / "examples" / "joint.json"
        proc = self.run_cli(example, "--fast", "--queries", "4", "--json")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        result = json.loads(proc.stdout)
        self.assertEqual(result["keys"], [4])
        self.assertEqual(result["operations"], 1)
        self.assertEqual(result["stages"][0]["steps"], [[4, 0, 4]])

    def test_fast_rejects_invalid_queries_and_profile_options(self):
        example = Path(__file__).resolve().parents[1] / "examples" / "joint.json"
        for flag, value in [("--queries", "0"), ("--profile", "profile.json"),
                            ("--intermediate-budget", "1MiB"), ("--max-candidates", "2")]:
            with self.subTest(flag=flag):
                proc = self.run_cli(example, "--fast", flag, value)
                self.assertEqual(proc.returncode, 2)
                self.assertIn("rotkey joint: error:", proc.stderr)
                self.assertNotIn("Traceback", proc.stderr)

    def test_fast_step_limit_exits_with_status_one(self):
        slots = 1 << 26
        cap = estimate_ckks(plan(slots, [1]), ring_dimension=2 * slots, threads=1)
        workload = {"shape": [1, 3], "stages": [[[0, 1], [0, 2]]], "layouts": [[0, 1, slots // 2]]}
        with TemporaryDirectory() as tmp:
            path = Path(tmp, "joint.json")
            path.write_text(json.dumps(workload), encoding="utf-8")
            proc = self.run_cli(path, "--fast", "--json", "--ring-dimension", str(2 * slots),
                                slots=slots, budget=str(cap.rss_bytes))
        self.assertEqual(proc.returncode, 1, proc.stderr)
        self.assertIn("step limit", proc.stderr)
        self.assertNotIn("Traceback", proc.stderr)
        self.assertEqual(proc.stdout, "")

    def test_example_text_output(self):
        example = Path(__file__).resolve().parents[1] / "examples" / "joint.json"
        proc = self.run_cli(example)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("Layout:", proc.stdout)
        self.assertIn("Keys: 4", proc.stdout)
        self.assertIn("Operations: 1", proc.stdout)
        self.assertIn("Stage 1 offsets: 4", proc.stdout)
        self.assertIn("0 -> 4 using key 4", proc.stdout)

    def test_json_output_with_explicit_layout(self):
        layout = [0, 2, 4, 1, 3, 5]
        workload = {"shape": [2, 3], "stages": [[[0, 3], [1, 4]], [[2, 2]]], "layouts": [layout]}
        with TemporaryDirectory() as tmp:
            path = Path(tmp, "joint.json")
            path.write_text(json.dumps(workload), encoding="utf-8")
            proc = self.run_cli(path, "--json")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        result = json.loads(proc.stdout)
        self.assertEqual(result["layout"], layout)
        self.assertEqual(result["keys"], [1])
        self.assertEqual(result["operations"], 1)
        self.assertLessEqual(result["estimate"]["rss_bytes"], 8 * 1024**2)
        self.assertEqual(result["stages"], [
            {"offsets": [1], "steps": [[1, 0, 1]]},
            {"offsets": [0], "steps": []},
        ])

    def test_invalid_workload_or_budget(self):
        workload = {"shape": [2, 3], "stages": [[[0, 3]]]}
        cases = [
            ("invalid JSON", "{", "8MiB"),
            ("missing shape", json.dumps({"stages": workload["stages"]}), "8MiB"),
            ("unknown field", json.dumps(dict(workload, extra=0)), "8MiB"),
            ("invalid shape", json.dumps(dict(workload, shape="23")), "8MiB"),
            ("empty stage", json.dumps(dict(workload, stages=[[]])), "8MiB"),
            ("invalid edge", json.dumps(dict(workload, stages=[[[0, 3, 5]]])), "8MiB"),
            ("out of range index", json.dumps(dict(workload, stages=[[[0, 6]]])), "8MiB"),
            ("null layouts", json.dumps(dict(workload, layouts=None)), "8MiB"),
            ("empty layouts", json.dumps(dict(workload, layouts=[])), "8MiB"),
            ("invalid layout", json.dumps(dict(workload, layouts=[[0, 0, 2, 3, 4, 5]])), "8MiB"),
            ("invalid budget unit", json.dumps(workload), "8MB"),
        ]
        with TemporaryDirectory() as tmp:
            path = Path(tmp, "joint.json")
            for name, data, budget in cases:
                with self.subTest(name=name):
                    path.write_text(data, encoding="utf-8")
                    proc = self.run_cli(path, "--json", budget=budget)
                    self.assertEqual(proc.returncode, 2, proc.stderr)
                    self.assertIn("rotkey joint: error:", proc.stderr)
                    self.assertNotIn("Traceback", proc.stderr)
                    self.assertEqual(proc.stdout, "")

    def test_infeasible_budget_exits_with_status_one(self):
        workload = {"shape": [2, 3], "stages": [[[0, 3]]]}
        with TemporaryDirectory() as tmp:
            path = Path(tmp, "joint.json")
            path.write_text(json.dumps(workload), encoding="utf-8")
            for flags in ((), ("--fast",)):
                with self.subTest(flags=flags):
                    proc = self.run_cli(path, *flags, "--json", budget="1MiB")
                    self.assertEqual(proc.returncode, 1, proc.stderr)
                    self.assertIn("rotkey joint:", proc.stderr)
                    self.assertNotIn("Traceback", proc.stderr)
                    self.assertEqual(proc.stdout, "")
