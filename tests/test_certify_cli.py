import json
import subprocess
import sys
import unittest
from fractions import Fraction
from pathlib import Path
from tempfile import TemporaryDirectory


class CertifyCommandTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)

    def write_workload(self, data, name="workload.json"):
        path = self.folder / name
        path.write_text(data if isinstance(data, str) else json.dumps(data), encoding="utf-8")
        return path

    def run_cli(self, path, *args, slots="8", budget="48MiB"):
        return subprocess.run(
            [sys.executable, "-m", "rotkey", "certify", "--slots", slots, "--threads", "1",
             "--memory-budget", budget, "--workload", str(path), *args],
            text=True, capture_output=True,
        )

    def test_json_output_with_weights_queries_and_combined_bound(self):
        path = self.write_workload({
            "shape": [1, 8],
            "stages": [[[0, 1], [0, 3], [0, 5]]],
            "layouts": [list(range(8))],
        })
        proc = self.run_cli(
            path, "--queries", "2", "--weights", "1/2,1/2,1", "--bound", "combined", "--json",
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        result = json.loads(proc.stdout)
        self.assertEqual(result["queries"], 2)
        self.assertEqual(result["bound"], "combined")
        self.assertEqual([Fraction(w) for w in result["weights"]], [Fraction(1, 2), Fraction(1, 2), Fraction(1)])
        self.assertFalse(result["universal"])
        self.assertEqual(Fraction(result["radius_squared"]), Fraction(4))
        self.assertEqual(len(result["selected"]["keys"]), 2)
        self.assertEqual(result["selected"]["operations"], 3)
        self.assertEqual(len(result["rival"]["keys"]), 1)
        self.assertEqual(result["rival"]["operations"], 5)
        self.assertEqual(len(result["frontier"]), 2)
        self.assertIn(result["selected"], result["frontier"])
        self.assertIn(result["rival"], result["frontier"])
        stats = result["stats"]
        self.assertEqual(stats["pruned"], stats["base_pruned"] + stats["strengthened_pruned"])

    def test_suffix_prunes_more_key_sets_and_preserves_the_frontier(self):
        path = self.write_workload({
            "shape": [1, 16],
            "stages": [[[0, 5], [0, 12]], [[0, 2]]],
            "layouts": [list(range(16))],
        })

        def certificate(bound):
            proc = self.run_cli(path, "--depth", "3", "--weights", "4,2,1,3,1",
                                "--bound", bound, "--json", slots="16", budget="12MiB")
            self.assertEqual(proc.returncode, 0, proc.stderr)
            return json.loads(proc.stdout)

        combined = certificate("combined")
        suffix = certificate("suffix")
        self.assertEqual(suffix["bound"], "suffix")
        self.assertEqual(suffix["frontier"], combined["frontier"])
        self.assertEqual(suffix["radius_squared"], "3/2")
        self.assertLess(suffix["stats"]["solved"], combined["stats"]["solved"])
        self.assertGreater(suffix["stats"]["strengthened_pruned"],
                           combined["stats"]["strengthened_pruned"])

    def test_universal_certificate_text_and_json(self):
        example = Path(__file__).resolve().parents[1] / "examples" / "joint.json"
        text = self.run_cli(example)
        self.assertEqual(text.returncode, 0, text.stderr)
        self.assertIn("Stability radius^2: inf (universal)", text.stdout)
        self.assertIn("Rival: none", text.stdout)
        self.assertIn("Layout: 0, 1, 2, 4, 5, 6", text.stdout)
        self.assertIn("Keys: 4", text.stdout)

        raw = self.run_cli(example, "--json")
        self.assertEqual(raw.returncode, 0, raw.stderr)
        result = json.loads(raw.stdout)
        self.assertTrue(result["universal"])
        self.assertIsNone(result["radius_squared"])
        self.assertIsNone(result["rival"])
        self.assertEqual(result["selected"]["layout"], [0, 1, 2, 4, 5, 6])
        self.assertEqual(result["frontier"], [result["selected"]])

    def test_finite_text_output_and_huge_weights_do_not_overflow(self):
        path = self.write_workload({
            "shape": [1, 8],
            "stages": [[[0, 1], [0, 3], [0, 5]]],
            "layouts": [list(range(8))],
        })
        proc = self.run_cli(path, "--queries", "2")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("Bound: path", proc.stdout)
        self.assertIn("Stability radius^2: 4 (max factor: 2.0000)", proc.stdout)
        self.assertIn("Rival: keys=1, operations=5", proc.stdout)
        self.assertIn("Search stats:", proc.stdout)

        huge = "1" + "0" * 400
        for extra in (("--weights", f"{huge},1,1"), ("--weights", f"{huge},1,1", "--json")):
            with self.subTest(extra=extra):
                over = self.run_cli(path, *extra)
                self.assertEqual(over.returncode, 0, over.stderr)
                self.assertNotIn("Traceback", over.stderr)

    @unittest.skipUnless(hasattr(sys, "get_int_max_str_digits"), "no decimal conversion limit")
    def test_unprintable_radius_exits_without_partial_output(self):
        path = self.write_workload({
            "shape": [1, 8],
            "stages": [[[0, 1], [0, 3], [0, 5]]],
            "layouts": [list(range(8))],
        })
        huge = "1" + "0" * 400
        for extra in ((), ("--json",)):
            with self.subTest(extra=extra):
                proc = subprocess.run(
                    [sys.executable, "-X", "int_max_str_digits=640", "-m", "rotkey", "certify",
                     "--slots", "8", "--threads", "1", "--memory-budget", "48MiB",
                     "--workload", str(path), "--weights", f"{huge},1/{huge},1", *extra],
                    text=True, capture_output=True,
                )
                self.assertEqual(proc.returncode, 2)
                self.assertEqual(proc.stdout, "")
                self.assertIn("stability radius", proc.stderr)
                self.assertNotIn("Traceback", proc.stderr)

    def test_infeasible_budget_exits_with_status_one(self):
        path = self.write_workload({"shape": [1, 4], "stages": [[[0, 1]]]})
        proc = self.run_cli(path, "--json", budget="1MiB")
        self.assertEqual(proc.returncode, 1, proc.stderr)
        self.assertEqual(proc.stdout, "")
        self.assertIn("rotkey certify:", proc.stderr)
        self.assertNotIn("Traceback", proc.stderr)

    def test_invalid_inputs_exit_with_status_two(self):
        valid = {"shape": [1, 4], "stages": [[[0, 1], [0, 3]]], "layouts": [[0, 1, 2, 3]]}
        two_stage = {"shape": [1, 4], "stages": [[[0, 1]], [[0, 2]]]}
        cases = [
            ("invalid JSON", "{", ()),
            ("missing shape", {"stages": valid["stages"]}, ()),
            ("unknown field", dict(valid, extra=0), ()),
            ("empty layouts", dict(valid, layouts=[]), ()),
            ("slots too large", valid, ("--slots", "32")),
            ("insufficient depth", two_stage, ("--depth", "2")),
            ("bad bound", valid, ("--bound", "unknown")),
            ("nonpositive queries", valid, ("--queries", "0")),
            ("wrong weight count", valid, ("--weights", "1,1")),
            ("nonpositive weight", valid, ("--weights", "0,1,1")),
            ("float weight", valid, ("--weights", "0.5,1,1")),
            ("zero denominator", valid, ("--weights", "1/0,1,1")),
            ("empty weight", valid, ("--weights", "")),
            ("bad budget unit", valid, ("--memory-budget", "8MB")),
        ]
        for name, data, extra in cases:
            with self.subTest(name=name):
                path = self.write_workload(data)
                argv = [sys.executable, "-m", "rotkey", "certify", "--slots", "8", "--threads", "1",
                        "--memory-budget", "48MiB", "--workload", str(path), *extra]
                proc = subprocess.run(argv, text=True, capture_output=True)
                self.assertEqual(proc.returncode, 2, proc.stderr)
                self.assertEqual(proc.stdout, "")
                self.assertIn("rotkey certify: error:", proc.stderr)
                self.assertNotIn("Traceback", proc.stderr)


if __name__ == "__main__":
    unittest.main()
