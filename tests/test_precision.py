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
from rotkey.precision import (
    ErrorProfile,
    StageSignal,
    default_error_profile,
    estimate_error,
    stage_tree_depths,
)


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
