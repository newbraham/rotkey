import csv
import json
import subprocess
import sys
import unittest
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory

from examples.profile_planner import (
    WorkloadSpec,
    build_workloads,
    plan_to_v1_dict,
    run_profile,
    verify_optimization,
    verify_plan,
)
from rotkey import Optimization, estimate_ckks, optimize, plan
from rotkey.joint import JointPlan, Stage, optimize_joint


def _small_workload(*, modes=("optimize", "joint", "fast", "hoisted", "cost", "adaptive")) -> WorkloadSpec:
    # 64 slots, 1x64 shape, 10 distinct irregular shifts so budget_keys=3 forces search work.
    shifts = (3, 5, 7, 9, 11, 13, 15, 17, 19, 21)
    edges = tuple((i, i + shift) for i, shift in enumerate(shifts))
    return WorkloadSpec(
        name="small_64",
        description="small deterministic workload for profiling tests",
        slots=64,
        shape=(1, 64),
        stages=(edges,),
        budget_keys=3,
        depth=2,
        queries=4,
        modes=modes,
    )


class ProfilePlannerTests(unittest.TestCase):
    def test_build_workloads_is_deterministic_and_in_bounds(self):
        first = build_workloads()
        second = build_workloads()
        self.assertEqual(first, second)
        names = [spec.name for spec in first]
        self.assertEqual(
            names,
            [
                "sparse_matrix_8k",
                "stencil_2d_16k",
                "irregular_multistage_16k",
                "irregular_offsets_32k",
                "wide_irregular_65k",
                "adaptive_irregular_8k",
            ],
        )
        for spec in first:
            rows, cols = spec.shape
            size = rows * cols
            self.assertLessEqual(size, spec.slots)
            self.assertGreater(len(spec.stages), 0)
            for stage in spec.stages:
                self.assertGreater(len(stage), 0)
                for dest, src in stage:
                    self.assertTrue(0 <= dest < size)
                    self.assertTrue(0 <= src < size)
                targets = {(src - dest) % spec.slots for dest, src in stage} - {0}
                self.assertGreater(len(targets), 0)

    def test_run_profile_end_to_end_and_export(self):
        spec = _small_workload()
        with TemporaryDirectory() as tmp:
            export_dir = Path(tmp) / "plans"
            measurements = run_profile([spec], rounds=2, threads=1, export_dir=export_dir)
            self.assertEqual(len(measurements), len(spec.modes))

            by_mode = {m.mode: m for m in measurements}
            for mode, m in by_mode.items():
                with self.subTest(mode=mode):
                    self.assertTrue(m.plan_valid)
                    self.assertGreater(m.median_ms, 0.0)
                    self.assertEqual(len(m.rounds_ms), 2)
                    self.assertGreater(len(m.top_functions), 0)
                    for stat in m.top_functions:
                        self.assertTrue(stat.file.startswith("rotkey/"))
                        self.assertTrue(stat.function.startswith("rotkey/"))
                    if mode in ("optimize", "joint", "cost"):
                        self.assertGreater(sum(m.work.values()), 0)

            for mode in ("joint", "fast", "hoisted", "cost", "adaptive"):
                plan_path = export_dir / f"{spec.name}__{mode}.plan.json"
                self.assertTrue(plan_path.exists(), f"missing {plan_path}")
                payload = json.loads(plan_path.read_text(encoding="utf-8"))
                self.assertEqual(payload["format"], "rotkey.plan")
                self.assertEqual(payload["version"], 1)
                self.assertIs(payload["hoisting"], mode == "hoisted")
                self.assertIsInstance(payload["layout"], list)
                self.assertIsInstance(payload["keys"], list)
                self.assertIsInstance(payload["stages"], list)

    def test_cli_outputs_json_and_csv(self):
        with TemporaryDirectory() as tmp:
            json_path = Path(tmp) / "report.json"
            csv_path = Path(tmp) / "report.csv"
            export_dir = Path(tmp) / "exports"
            proc = subprocess.run(
                [
                    sys.executable,
                    "-m",
                    "examples.profile_planner",
                    "--cases",
                    "adaptive_irregular_8k",
                    "--rounds",
                    "2",
                    "--threads",
                    "1",
                    "--json",
                    str(json_path),
                    "--csv",
                    str(csv_path),
                    "--export-dir",
                    str(export_dir),
                ],
                capture_output=True,
                text=True,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertTrue(json_path.exists())
            self.assertTrue(csv_path.exists())

            report = json.loads(json_path.read_text(encoding="utf-8"))
            self.assertEqual(len(report["measurements"]), 1)
            self.assertTrue(report["measurements"][0]["plan_valid"])

            with csv_path.open(encoding="utf-8", newline="") as handle:
                rows = list(csv.DictReader(handle))
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0]["workload"], "adaptive_irregular_8k")
            self.assertEqual(rows[0]["mode"], "adaptive")
            self.assertEqual(rows[0]["plan_valid"], "True")

            exported = export_dir / "adaptive_irregular_8k__adaptive.plan.json"
            self.assertTrue(exported.exists())

    def test_verify_plan_rejects_invalid_plans(self):
        spec = WorkloadSpec(
            name="tiny",
            description="tiny",
            slots=16,
            shape=(1, 4),
            stages=(((0, 2), (0, 3)),),
            budget_keys=2,
            depth=2,
            queries=1,
            modes=("joint",),
        )
        budget = estimate_ckks(plan(16, range(spec.budget_keys + 1)), depth=2, threads=1).rss_bytes
        valid = optimize_joint(16, spec.shape, spec.stages, memory_budget=budget, depth=2, threads=1)
        verify_plan(spec, valid)

        # Wrong (parent + key) % slots
        bad_step_stage = Stage(
            offsets=valid.stages[0].offsets,
            steps=((99 % 16, valid.stages[0].steps[0][1], valid.stages[0].steps[0][2]), *valid.stages[0].steps[1:]),
        )
        with self.assertRaises(ValueError):
            verify_plan(spec, replace(valid, stages=(bad_step_stage,)))

        # Missing required offset
        missing_offset_stage = Stage(
            offsets=valid.stages[0].offsets[:-1],
            steps=valid.stages[0].steps,
        )
        with self.assertRaises(ValueError):
            verify_plan(spec, replace(valid, stages=(missing_offset_stage,)))

        # Unused key in plan.keys
        unused_key = next(k for k in range(1, 8) if k not in valid.keys)
        with self.assertRaises(ValueError):
            verify_plan(replace(spec, budget_keys=3), replace(valid, keys=tuple(sorted((*valid.keys, unused_key)))))

        # Exceeds budget_keys
        with self.assertRaises(ValueError):
            verify_plan(replace(spec, budget_keys=len(valid.keys) - 1), valid)

    def test_verify_optimization_rejects_invalid_results(self):
        spec = WorkloadSpec(
            name="tiny_opt",
            description="tiny_opt",
            slots=16,
            shape=(1, 4),
            stages=(((0, 2), (0, 3)),),
            budget_keys=2,
            depth=2,
            queries=1,
            modes=("optimize",),
        )
        offsets = (2, 3)
        budget = estimate_ckks(plan(16, range(spec.budget_keys + 1)), depth=2, threads=1).rss_bytes
        valid = optimize(16, offsets, memory_budget=budget, depth=2, threads=1)
        verify_optimization(spec, offsets, valid)
        assert valid.plan is not None

        # Wrong path sum
        bad_paths = ((valid.plan.keys[0],), (valid.plan.keys[0],))
        bad_plan = replace(valid.plan, paths=bad_paths)
        with self.assertRaises(ValueError):
            verify_optimization(spec, offsets, replace(valid, plan=bad_plan))

        # Missing required offset
        with self.assertRaises(ValueError):
            verify_optimization(spec, (2, 3, 5), valid)

        # Unused key in plan.keys
        unused_key = next(k for k in range(1, 8) if k not in valid.plan.keys)
        with self.assertRaises(ValueError):
            verify_optimization(
                replace(spec, budget_keys=3),
                offsets,
                replace(valid, plan=replace(valid.plan, keys=tuple(sorted((*valid.plan.keys, unused_key))))),
            )

        # Exceeds budget_keys
        with self.assertRaises(ValueError):
            verify_optimization(replace(spec, budget_keys=len(valid.plan.keys) - 1), offsets, valid)

        # Infeasible optimization
        infeasible = Optimization(
            plan=None,
            frequencies=(1, 1),
            weighted_operations=None,
            estimate=valid.estimate,
            memory_budget=0,
            method="infeasible",
        )
        with self.assertRaises(ValueError):
            verify_optimization(spec, offsets, infeasible)

    def test_plan_to_v1_dict_contract(self):
        est = estimate_ckks(plan(16, (1, 2)), depth=2, threads=1)
        joint_plan = JointPlan(
            slots=16,
            layout=(0, 1, 2),
            keys=(1, 2),
            estimate=est,
            operations=2,
            stages=(Stage(offsets=(1, 2), steps=((1, 0, 1), (2, 0, 2))),),
        )
        data = plan_to_v1_dict(joint_plan, hoisting=True)
        self.assertEqual(data["format"], "rotkey.plan")
        self.assertEqual(data["version"], 1)
        self.assertIs(data["hoisting"], True)
        self.assertEqual(data["slots"], 16)
        self.assertIsInstance(data["layout"], list)
        self.assertIsInstance(data["keys"], list)
        self.assertIsInstance(data["stages"], list)
        self.assertEqual(data["layout"], [0, 1, 2])
        self.assertEqual(data["keys"], [1, 2])
        self.assertEqual(data["stages"], [{"offsets": [1, 2], "steps": [[1, 0, 1], [2, 0, 2]]}])


if __name__ == "__main__":
    unittest.main()
