import json
import subprocess
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory


EXAMPLES = Path(__file__).resolve().parents[1] / "examples"


class PlanJsonTests(unittest.TestCase):
    def run_cli(self, *args, workload=EXAMPLES / "cost.json", budget="64MiB"):
        return subprocess.run(
            [sys.executable, "-m", "rotkey", *args, "--slots", "8", "--threads", "1",
             "--memory-budget", budget, "--workload", str(workload)],
            capture_output=True, text=True,
        )

    def test_all_modes_export_the_selected_plan(self):
        modes = [
            (("joint",), ()),
            (("joint", "--fast"), ()),
            (("joint", "--hoisted"), ("plan",)),
            (("joint", "--profile", str(EXAMPLES / "time-profile.json"), "--queries", "1"), ("selected", "plan")),
            (("precision", "--max-error", "1e-6"), ("selected", "plan")),
            (("precision", "--max-error", "1e-6", "--hoisted"), ("selected", "plan")),
            (("precision", "--max-error", "1e-6", "--no-hoisted"), ("selected", "plan")),
            (("adaptive", "--factor", "2"), ("selected",)),
            (("certify",), ("selected",)),
        ]
        for args, path in modes:
            with self.subTest(args=args):
                report = self.run_cli(*args, "--json")
                self.assertEqual(report.returncode, 0, report.stderr)
                parsed = json.loads(report.stdout)
                selected = parsed
                for field in path:
                    selected = selected[field]
                self.assertIn("estimate", selected)
                self.assertIn("operations", selected)
                expected_hoisting = (
                    parsed["selected"]["hoisted"]
                    if args[0] == "precision"
                    else ("--hoisted" in args)
                )

                proc = self.run_cli(*args, "--plan-json")
                self.assertEqual(proc.returncode, 0, proc.stderr)
                plan = json.loads(proc.stdout)
                self.assertIs(plan["hoisting"], expected_hoisting)
                self.assertEqual(plan, {
                    "format": "rotkey.plan",
                    "version": 1,
                    "hoisting": expected_hoisting,
                    "slots": selected["slots"],
                    "layout": selected["layout"],
                    "keys": selected["keys"],
                    "stages": selected["stages"],
                })

    def test_negative_key_and_identity_stage(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp, "workload.json")
            path.write_text(json.dumps({
                "shape": [1, 2], "stages": [[[1, 0]], [[0, 0]]], "layouts": [[0, 1]],
            }), encoding="utf-8")
            proc = self.run_cli("joint", "--depth", "3", "--plan-json", workload=path)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        plan = json.loads(proc.stdout)
        self.assertEqual(plan["keys"], [-1])
        self.assertEqual(plan["stages"], [
            {"offsets": [7], "steps": [[7, 0, -1]]},
            {"offsets": [0], "steps": []},
        ])

    def test_json_options_are_mutually_exclusive(self):
        for args in [("joint",), ("precision", "--max-error", "1e-6"), ("adaptive", "--factor", "2"), ("certify",)]:
            with self.subTest(args=args):
                proc = self.run_cli(*args, "--json", "--plan-json")
                self.assertEqual(proc.returncode, 2, proc.stderr)
                self.assertEqual(proc.stdout, "")
                self.assertIn("--plan-json", proc.stderr)

    def test_infeasible_budget_emits_no_plan(self):
        for args in [("joint",), ("precision", "--max-error", "1e-6")]:
            with self.subTest(args=args):
                proc = self.run_cli(*args, "--plan-json", budget="1MiB")
                self.assertEqual(proc.returncode, 1, proc.stderr)
                self.assertEqual(proc.stdout, "")
