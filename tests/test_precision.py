import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

from examples.calibrate_error import fit_error_profile, observations_from_summary_csv
from rotkey._ckks import _estimate_for_keys
from rotkey.joint import JointPlan, Stage
from rotkey.levels import ChainModel, CircuitStage, Transition, default_circuit, schedule_levels
from rotkey.memory import estimate_memory
from rotkey.precision import (
    ErrorProfile,
    PrecisionResult,
    StageSignal,
    default_error_profile,
    estimate_error,
    optimize_precision,
    stage_tree_depths,
)
from tests._helpers import dominates


def _make_plan(slots: int, depth: int, scale_bits: int, stages: tuple[Stage, ...]) -> JointPlan:
    keys = tuple(sorted({k for st in stages for _, _, k in st.steps}))
    ops = sum(len(st.steps) for st in stages)
    est = _estimate_for_keys(slots, len(keys), depth, scale_bits, 2 * slots if slots >= 8192 else None, 1)
    return JointPlan(slots, (0,), keys, est, ops, stages)


class PrecisionTests(unittest.TestCase):
    def test_error_profile_defaults_and_round_trip(self):
        for backend in ("openfhe", "analytical", "lattigo", "seal"):
            with self.subTest(backend=backend):
                prof = default_error_profile(backend)
                self.assertEqual(ErrorProfile.from_dict(prof.to_dict()), prof)
                self.assertGreaterEqual(prof.safety_factor, 1.0)

        with self.assertRaises(ValueError):
            default_error_profile("unknown")
        with self.assertRaises(TypeError):
            default_error_profile(123)  # type: ignore[arg-type]
        with self.assertRaises(ValueError):
            ErrorProfile(backend="openfhe", safety_factor=0.5)
        with self.assertRaises(ValueError):
            ErrorProfile(backend="openfhe", key_switch="invalid")
        with self.assertRaises(ValueError):
            ErrorProfile(backend="openfhe", encoding_coeff=-1.0)

    def test_stage_tree_depths_and_validation(self):
        tree = Stage((1, 2, 3), ((1, 0, 1), (2, 1, 1), (3, 0, 3)))
        self.assertEqual(stage_tree_depths(tree, 8), {0: 0, 1: 1, 2: 2, 3: 1})

        bad_parent = Stage((2,), ((2, 1, 1),))
        with self.assertRaises(ValueError):
            stage_tree_depths(bad_parent, 8)
        missing_offset = Stage((2,), ((1, 0, 1),))
        with self.assertRaises(ValueError):
            stage_tree_depths(missing_offset, 8)

    def test_monotonicity_scale_depth_norm_and_transition(self):
        shallow = Stage((1, 2, 3), ((1, 0, 1), (2, 0, 2), (3, 0, 3)))
        deep = Stage((1, 2, 3), ((1, 0, 1), (2, 1, 1), (3, 2, 1)))

        errs_by_scale = [
            estimate_error(_make_plan(16, 2, s, (shallow,)))
            for s in (35, 40, 45, 50)
        ]
        for low, high in zip(errs_by_scale, errs_by_scale[1:]):
            self.assertLess(high.max_error, low.max_error)
            self.assertGreater(high.effective_bits, low.effective_bits)

        e_shallow = estimate_error(_make_plan(16, 2, 50, (shallow,)))
        e_deep = estimate_error(_make_plan(16, 2, 50, (deep,)))
        self.assertGreater(e_deep.rotation_error, e_shallow.rotation_error)
        self.assertGreater(e_deep.max_error, e_shallow.max_error)

        e_low_bound = estimate_error(_make_plan(16, 2, 50, (shallow,)), input_bound=1.0)
        e_high_bound = estimate_error(_make_plan(16, 2, 50, (shallow,)), input_bound=4.0)
        self.assertGreater(e_high_bound.max_error, e_low_bound.max_error)

        e_low_l1 = estimate_error(_make_plan(16, 2, 50, (shallow,)), stage_signals=(StageSignal(mask_l1_norm=1.0),))
        e_high_l1 = estimate_error(_make_plan(16, 2, 50, (shallow,)), stage_signals=(StageSignal(mask_l1_norm=3.0),))
        self.assertGreater(e_high_l1.max_error, e_low_l1.max_error)

        two = _make_plan(16, 3, 50, (shallow, shallow))
        e_none = estimate_error(
            two,
            schedule=schedule_levels(ChainModel(depth=3, scale_bits=50), (CircuitStage(Transition.none()), CircuitStage(Transition.none()))),
        )
        e_sq = estimate_error(two, schedule=schedule_levels(ChainModel(depth=3, scale_bits=50), default_circuit(2)))
        self.assertGreater(e_sq.max_error, e_none.max_error)

        e_hoisted = estimate_error(_make_plan(16, 2, 50, (shallow,)), hoisted=True)
        self.assertLessEqual(e_hoisted.max_error, e_shallow.max_error)

    def test_offset_norms_weight_deep_offsets_more(self):
        tree = Stage((1, 2, 3), ((1, 0, 1), (2, 1, 1), (3, 2, 1)))
        plan = _make_plan(16, 2, 50, (tree,))
        on_shallow = estimate_error(
            plan, stage_signals=(StageSignal(offset_norms=((1, 4.0), (2, 0.1), (3, 0.1))),),
        )
        on_deep = estimate_error(
            plan, stage_signals=(StageSignal(offset_norms=((1, 0.1), (2, 0.1), (3, 4.0))),),
        )
        self.assertGreater(on_deep.max_error, on_shallow.max_error)

    def test_infeasibility_diagnostics(self):
        stage = Stage((1,), ((1, 0, 1),))
        plan = _make_plan(16, 1, 50, (stage, stage))
        depth_est = estimate_error(plan)
        self.assertFalse(depth_est.feasible)
        self.assertEqual(depth_est.infeasibility_reason, "depth_exceeded")

        bad_chain = ChainModel(depth=1, scale_bits=50, first_mod_bits=50)
        headroom_est = estimate_error(
            _make_plan(16, 1, 50, (stage,)),
            schedule=schedule_levels(bad_chain, default_circuit(1)),
        )
        self.assertFalse(headroom_est.feasible)
        self.assertEqual(headroom_est.infeasibility_reason, "integer_headroom")

        overflow_est = estimate_error(_make_plan(16, 1, 50, (stage,)), input_bound=1024.0)
        self.assertFalse(overflow_est.feasible)
        self.assertEqual(overflow_est.infeasibility_reason, "integer_headroom")

    def test_v07_summary_sanity_bounds(self):
        summary = Path(__file__).resolve().parents[1] / "docs" / "assets" / "v0.7.0" / "summary.csv"
        for backend in ("openfhe", "lattigo", "seal"):
            prof = default_error_profile(backend)
            for item in observations_from_summary_csv(summary, backend):
                with self.subTest(backend=backend, slots=item["slots"], hoisted=item["hoisted"]):
                    obs = item["observed_error"]
                    plan = _make_plan(
                        item["slots"],
                        item["depth"],
                        item["scale_bits"],
                        tuple(
                            Stage(tuple(range(1, 5)), tuple((k, 0, k) for k in range(1, 5)))
                            for _ in range(item["stage_count"])
                        ),
                    )
                    est = estimate_error(
                        plan,
                        profile=prof,
                        input_bound=item["input_bound"],
                        stage_signals=item["stage_signals"],
                        hoisted=item["hoisted"],
                    )
                    self.assertTrue(est.feasible)
                    self.assertGreaterEqual(est.max_error, obs)

        # Verify SEAL 40-bit scale on energy predicts error above 1e-5.
        seal_40 = estimate_error(
            _make_plan(
                16384, 3, 40,
                (
                    Stage((1, 2, 3, 4), ((1, 0, 1), (2, 0, 2), (3, 0, 3), (4, 0, 4))),
                    Stage((1, 2, 3, 4), ((1, 0, 1), (2, 0, 2), (3, 0, 3), (4, 0, 4))),
                ),
            ),
            profile=default_error_profile("seal"),
            input_bound=2.0,
            stage_signals=(
                StageSignal(mask_l1_norm=2.0, max_output_abs=2.5),
                StageSignal(mask_l1_norm=1.0, max_output_abs=2.0),
            ),
        )
        self.assertGreater(seal_40.max_error, 1e-5)

    def test_calibrate_error_fit_and_cli(self):
        summary = Path(__file__).resolve().parents[1] / "docs" / "assets" / "v0.7.0" / "summary.csv"
        obs = observations_from_summary_csv(summary, "seal")
        fitted = fit_error_profile("seal", obs, safety_factor=2.0)
        self.assertEqual(fitted.backend, "seal")
        self.assertEqual(fitted.key_switch, "single_prime")
        self.assertEqual(ErrorProfile.from_dict(fitted.to_dict()), fitted)

        with TemporaryDirectory() as tmp:
            out = Path(tmp) / "seal-error.json"
            proc = subprocess.run(
                [
                    sys.executable, "-m", "examples.calibrate_error",
                    "--backend", "seal",
                    "--from-summary-csv", str(summary),
                    "--safety-factor", "2.5",
                    "--out", str(out),
                ],
                capture_output=True,
                text=True,
                check=True,
            )
            self.assertEqual(proc.returncode, 0)
            loaded = ErrorProfile.from_dict(json.loads(out.read_text(encoding="utf-8")))
            self.assertEqual(loaded.backend, "seal")
            self.assertEqual(loaded.safety_factor, 2.5)


class OptimizePrecisionTests(unittest.TestCase):
    def _verify_choice(self, result: PrecisionResult, stages, memory_budget: int, intermediate_budget=None):
        self.assertTrue(result.feasible)
        self.assertIsNotNone(result.selected)
        self.assertIsNone(result.diagnostics)
        self.assertEqual(result.selected, result.frontier[0])
        points = []
        for choice in result.frontier:
            self.assertLessEqual(choice.plan.estimate.rss_bytes, memory_budget)
            self.assertLessEqual(choice.precision.max_error, result.max_error)
            self.assertTrue(choice.precision.feasible)
            self.assertEqual(choice.scale_bits, choice.plan.estimate.scale_bits)
            mem = estimate_memory(choice.plan, schedule=choice.precision.schedule)
            self.assertEqual(choice.memory, mem)
            if intermediate_budget is not None:
                self.assertLessEqual(mem.peak_bytes, intermediate_budget)
            slots = choice.plan.slots
            layout = choice.plan.layout
            def rotate(values, key):
                shift = key % slots
                return values[shift:] + values[:shift]
            for stage, edges in zip(choice.plan.stages, stages, strict=True):
                expected = {(layout[src] - layout[dst]) % slots for dst, src in edges}
                for shift, values in stage.rotations(tuple(range(slots)), rotate):
                    expected.remove(shift)
                    self.assertEqual(values, tuple((i + shift) % slots for i in range(slots)))
                self.assertFalse(expected)
            points.append((
                choice.total_cost,
                choice.plan.estimate.rss_bytes,
                choice.memory.peak_bytes,
                choice.precision.max_error,
            ))
        self.assertEqual(points, sorted(points))
        for i, left in enumerate(points):
            for j, right in enumerate(points):
                if i != j:
                    self.assertFalse(dominates(left, right))

        encoded = json.dumps(result.to_dict(), allow_nan=False)
        parsed = json.loads(encoded)
        self.assertTrue(parsed["feasible"])
        self.assertEqual(parsed["selected"]["scale_bits"], result.selected.scale_bits)

    def test_automatic_scale_reduction_ring_p_limbs_and_headroom(self):
        stages = [[(0, 1), (0, 3)]]
        # 1. Lower scale_bits shrinks ring dimension from 32768 to 16384 at depth 5.
        ring_res = optimize_precision(
            16, (1, 4), stages,
            memory_budget=256 * 1024**2, max_error=1e-4,
            depth=5, scale_range=(30, 50), threads=1,
        )
        self._verify_choice(ring_res, stages, 256 * 1024**2)
        self.assertEqual(ring_res.selected.scale_bits, 35)
        self.assertEqual(ring_res.selected.plan.estimate.ring_dimension, 16384)
        self.assertIn(50, {c.scale_bits for c in ring_res.frontier})

        # 2. Lower scale_bits reduces p_limbs from 3 to 2 at depth 3.
        plimb_res = optimize_precision(
            16, (1, 4), stages,
            memory_budget=256 * 1024**2, max_error=1e-2,
            depth=3, scale_range=(25, 50), threads=1,
        )
        self._verify_choice(plimb_res, stages, 256 * 1024**2)
        self.assertLessEqual(plimb_res.selected.scale_bits, 27)
        self.assertEqual(plimb_res.selected.plan.estimate.p_limbs, 2)

        # 3. High input magnitude rejects scale_bits=50 and picks a lower headroom-safe scale.
        one_edge = [[(0, 1)]]
        headroom_res = optimize_precision(
            16, (1, 4), one_edge,
            memory_budget=256 * 1024**2, max_error=1e-3,
            depth=2, scale_range=(35, 50), input_bound=200.0,
            stage_signals=(StageSignal(mask_l1_norm=4.0),), threads=1,
        )
        self._verify_choice(headroom_res, one_edge, 256 * 1024**2)
        self.assertLess(headroom_res.selected.scale_bits, 50)

    def test_precision_upgrades_tree_on_cost_example(self):
        cost_path = Path(__file__).resolve().parents[1] / "examples" / "cost.json"
        cost = json.loads(cost_path.read_text(encoding="utf-8"))
        loose = optimize_precision(
            8, tuple(cost["shape"]), cost["stages"], layouts=cost["layouts"],
            memory_budget=64 * 1024**2, max_error=1e-6, scale_bits=50, queries=1, threads=1,
        )
        self._verify_choice(loose, cost["stages"], 64 * 1024**2)
        self.assertEqual(loose.selected.plan.keys, (1,))
        self.assertEqual(loose.selected.plan.operations, 3)

        tight = optimize_precision(
            8, tuple(cost["shape"]), cost["stages"], layouts=cost["layouts"],
            memory_budget=64 * 1024**2, max_error=3.5e-11, scale_bits=50, queries=1, threads=1,
        )
        self._verify_choice(tight, cost["stages"], 64 * 1024**2)
        self.assertEqual(tight.selected.plan.keys, (1, 3))
        self.assertEqual(tight.selected.plan.operations, 2)

    def test_infeasibility_diagnostics_all_reasons(self):
        stages = [[(0, 1), (0, 3)]]
        err_res = optimize_precision(
            8, (1, 4), stages,
            memory_budget=64 * 1024**2, max_error=1e-20, scale_bits=50, threads=1,
        )
        self.assertFalse(err_res.feasible)
        self.assertIsNone(err_res.selected)
        self.assertEqual(err_res.frontier, ())
        self.assertEqual(err_res.diagnostics.reason, "max_error_exceeded")
        self.assertIsNotNone(err_res.diagnostics.best_achievable_error)
        self.assertEqual(err_res.diagnostics.best_scale_bits, 50)
        self.assertGreater(err_res.diagnostics.bit_shortfall, 0.0)
        json.dumps(err_res.to_dict(), allow_nan=False)

        two_stage = [[(0, 1)], [(0, 1)]]
        depth_res = optimize_precision(
            8, (1, 4), two_stage,
            memory_budget=64 * 1024**2, max_error=1.0, depth=1, scale_bits=50, threads=1,
        )
        self.assertFalse(depth_res.feasible)
        self.assertEqual(depth_res.diagnostics.reason, "depth_exceeded")

        head_res = optimize_precision(
            8, (1, 4), stages,
            memory_budget=64 * 1024**2, max_error=1.0, depth=2,
            scale_bits=50, first_mod_bits=50, threads=1,
        )
        self.assertFalse(head_res.feasible)
        self.assertEqual(head_res.diagnostics.reason, "integer_headroom")

        mem_res = optimize_precision(
            8, (1, 4), stages,
            memory_budget=1024, max_error=1.0, depth=2, scale_bits=50, threads=1,
        )
        self.assertFalse(mem_res.feasible)
        self.assertEqual(mem_res.diagnostics.reason, "memory_budget")

        int_res = optimize_precision(
            8, (1, 4), stages,
            memory_budget=64 * 1024**2, intermediate_budget=1,
            max_error=1.0, depth=2, scale_bits=50, threads=1,
        )
        self.assertFalse(int_res.feasible)
        self.assertEqual(int_res.diagnostics.reason, "intermediate_budget")

    def test_hoisted_identity_and_custom_poly_circuit(self):
        stages = [[(0, 1), (0, 3)]]
        for mode in (None, True, False):
            with self.subTest(hoisted=mode):
                res = optimize_precision(
                    8, (1, 4), stages,
                    memory_budget=64 * 1024**2, max_error=1e-6,
                    scale_bits=50, hoisted=mode, threads=1,
                )
                self._verify_choice(res, stages, 64 * 1024**2)
                if mode is not None:
                    self.assertIs(res.selected.hoisted, mode)

        ident = optimize_precision(
            8, (1, 4), [[(0, 0)]],
            memory_budget=0, max_error=1e-6, scale_bits=50, threads=1,
        )
        self._verify_choice(ident, [[(0, 0)]], 0)
        self.assertEqual(ident.selected.plan.keys, ())
        self.assertEqual(ident.selected.plan.operations, 0)

        poly_stages = [[(0, 1)], [(0, 1)]]
        poly_res = optimize_precision(
            16, (1, 4), poly_stages,
            memory_budget=128 * 1024**2, max_error=1e-4,
            scale_bits=50,
            circuit=(CircuitStage(after=Transition.poly(3)), CircuitStage(after=Transition.none())),
            stage_signals=(StageSignal(mask_l1_norm=1.0, poly_lipschitz=3.0), StageSignal(mask_l1_norm=1.0)),
            threads=1,
        )
        self._verify_choice(poly_res, poly_stages, 128 * 1024**2)
        self.assertEqual(poly_res.selected.precision.schedule.total_levels, 4)

    def test_validation_errors(self):
        stages = [[(0, 1)]]
        with self.assertRaises(ValueError):
            optimize_precision(8, (1, 4), stages, memory_budget=64 * 1024**2, max_error=1e-6, scale_bits=50, scale_range=(30, 50))
        with self.assertRaises(ValueError):
            optimize_precision(8, (1, 4), stages, memory_budget=64 * 1024**2, max_error=1e-6, backend="openfhe", profile=default_error_profile("openfhe"))
        with self.assertRaises(ValueError):
            optimize_precision(8, (1, 4), stages, memory_budget=64 * 1024**2, max_error=0.0)
        with self.assertRaises(ValueError):
            optimize_precision(8, (1, 4), stages, memory_budget=64 * 1024**2, max_error=1e-6, scale_range=(50, 30))

    def test_cli_json_text_plan_json_profile_and_exit_codes(self):
        workload = Path(__file__).resolve().parents[1] / "examples" / "cost.json"
        base_cmd = [
            sys.executable, "-m", "rotkey", "precision",
            "--slots", "8", "--threads", "1",
            "--memory-budget", "64MiB", "--workload", str(workload),
        ]

        ok_json = subprocess.run([*base_cmd, "--max-error", "1e-6", "--json"], capture_output=True, text=True)
        self.assertEqual(ok_json.returncode, 0, ok_json.stderr)
        payload = json.loads(ok_json.stdout)
        self.assertTrue(payload["feasible"])
        self.assertIn("selected", payload)

        ok_text = subprocess.run([*base_cmd, "--max-error", "1e-6"], capture_output=True, text=True)
        self.assertEqual(ok_text.returncode, 0, ok_text.stderr)
        for label in ("Scale bits:", "Ring dimension:", "Predicted max error:", "Frontier:"):
            self.assertIn(label, ok_text.stdout)

        ok_plan = subprocess.run([*base_cmd, "--max-error", "1e-6", "--plan-json"], capture_output=True, text=True)
        self.assertEqual(ok_plan.returncode, 0, ok_plan.stderr)
        exported = json.loads(ok_plan.stdout)
        self.assertEqual(exported["format"], "rotkey.plan")
        self.assertEqual(exported["version"], 1)

        with TemporaryDirectory() as tmp:
            prof_path = Path(tmp) / "profile.json"
            prof_path.write_text(json.dumps(default_error_profile("seal").to_dict()), encoding="utf-8")
            with_prof = subprocess.run(
                [*base_cmd, "--max-error", "1e-4", "--error-profile", str(prof_path), "--json"],
                capture_output=True, text=True,
            )
            self.assertEqual(with_prof.returncode, 0, with_prof.stderr)
            self.assertEqual(json.loads(with_prof.stdout)["profile"]["backend"], "seal")

        infeas_json = subprocess.run([*base_cmd, "--max-error", "1e-30", "--json"], capture_output=True, text=True)
        self.assertEqual(infeas_json.returncode, 1)
        self.assertNotIn("Traceback", infeas_json.stderr)
        self.assertEqual(json.loads(infeas_json.stdout)["diagnostics"]["reason"], "max_error_exceeded")

        infeas_plan = subprocess.run([*base_cmd, "--max-error", "1e-30", "--plan-json"], capture_output=True, text=True)
        self.assertEqual(infeas_plan.returncode, 1)
        self.assertEqual(infeas_plan.stdout, "")
        self.assertIn("rotkey precision:", infeas_plan.stderr)

        for bad_args in (
            ("--max-error", "1e-6", "--scale-bits", "50", "--scale-range", "30:50"),
            ("--max-error", "0"),
            ("--max-error", "1e-6", "--scale-range", "50:30"),
        ):
            with self.subTest(bad_args=bad_args):
                bad = subprocess.run([*base_cmd, *bad_args], capture_output=True, text=True)
                self.assertEqual(bad.returncode, 2, bad.stderr)
                self.assertNotIn("Traceback", bad.stderr)

    def test_2d_stencil_cardinal_tree_and_multistage_weighting(self):
        stride, slots = 16, 256
        edges_3x3 = [(0, (r * stride + c) % slots) for r in (-1, 0, 1) for c in (-1, 0, 1)]
        cap4 = _estimate_for_keys(slots, 4, 2, 50, None, 1).rss_bytes
        res = optimize_precision(
            slots, (stride, stride), [edges_3x3], layouts=[range(slots)],
            memory_budget=cap4, max_error=1e-6, scale_bits=50, queries=10, threads=1,
        )
        self._verify_choice(res, [edges_3x3], cap4)
        self.assertEqual(res.selected.plan.keys, (-stride, -1, 1, stride))
        self.assertEqual(res.selected.plan.operations, 8)
        self.assertTrue(res.selected.hoisted)
        self.assertEqual(max(stage_tree_depths(res.selected.plan.stages[0], slots).values()), 2)

        ms_stages = [
            [(0, 5), (0, 11)],
            [(0, 1), (0, 2)],
            [(0, 1), (0, 2), (0, 3), (0, 4), (0, 5), (0, 6), (0, 8), (0, 10)],
        ]
        cap2 = _estimate_for_keys(32, 2, 5, 50, None, 1).rss_bytes
        ms_res = optimize_precision(
            32, (1, 32), ms_stages, layouts=[range(32)],
            memory_budget=cap2, max_error=1e-4, depth=5, scale_bits=50, queries=20, threads=1,
        )
        self._verify_choice(ms_res, ms_stages, cap2)
        self.assertEqual(ms_res.selected.plan.keys, (1, 5))
