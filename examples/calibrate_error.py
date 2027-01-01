"""Fit a calibrated ErrorProfile from observed CKKS errors or v0.7 summary CSV."""

from __future__ import annotations

import argparse
from collections.abc import Iterable
import csv
from dataclasses import replace
import json
import math
from pathlib import Path

from rotkey._ckks import _estimate_for_keys
from rotkey.joint import JointPlan, Stage
from rotkey.precision import (
    ErrorProfile,
    StageSignal,
    default_error_profile,
    estimate_error,
)


def _synthetic_plan(slots: int, depth: int, scale_bits: int, stage_count: int, key_count: int, rot_count: int) -> JointPlan:
    estimate = _estimate_for_keys(slots, key_count, depth, scale_bits, 2 * slots, 1)
    per_stage = max(1, rot_count // stage_count)
    stages = []
    used_keys: list[int] = []
    for idx in range(stage_count):
        count = per_stage if idx < stage_count - 1 else max(1, rot_count - per_stage * (stage_count - 1))
        offsets = tuple(range(1, count + 1))
        steps = tuple((k, 0, k) for k in offsets)
        used_keys.extend(offsets)
        stages.append(Stage(offsets, steps))
    return JointPlan(slots, (0,), tuple(sorted(set(used_keys))), estimate, sum(len(s.steps) for s in stages), tuple(stages))


def fit_error_profile(
    backend: str,
    observations: Iterable[dict],
    *,
    safety_factor: float = 2.0,
) -> ErrorProfile:
    """Scale backend noise coefficients so predictions envelope all observations."""
    obs_list = list(observations)
    if not obs_list:
        raise ValueError("provide at least one observation")
    if isinstance(safety_factor, bool) or not isinstance(safety_factor, (int, float)) or not math.isfinite(safety_factor) or safety_factor < 1.0:
        raise ValueError("safety_factor must be finite and at least 1.0")

    base = replace(default_error_profile(backend), safety_factor=1.0)
    worst_ratio = 0.0
    for item in obs_list:
        observed = float(item["observed_error"])
        if not math.isfinite(observed) or observed < 0.0:
            raise ValueError("observed_error must be finite and nonnegative")
        if "plan" in item:
            plan = item["plan"]
        else:
            plan = _synthetic_plan(
                int(item["slots"]),
                int(item["depth"]),
                int(item["scale_bits"]),
                int(item.get("stage_count", 1)),
                int(item.get("keys", 1)),
                int(item.get("rotations", 1)),
            )
        pred = estimate_error(
            plan,
            schedule=item.get("schedule"),
            profile=base,
            input_bound=float(item.get("input_bound", 1.0)),
            stage_signals=item.get("stage_signals"),
            hoisted=bool(item.get("hoisted", False)),
        )
        if pred.max_error > 0.0:
            worst_ratio = max(worst_ratio, observed / pred.max_error)

    scale = max(worst_ratio, 1e-6)
    return ErrorProfile(
        backend=base.backend,
        key_switch=base.key_switch,
        scaling_mode=base.scaling_mode,
        encoding_coeff=base.encoding_coeff * scale,
        rotation_coeff=base.rotation_coeff * scale,
        mask_coeff=base.mask_coeff * scale,
        rescale_coeff=base.rescale_coeff * scale,
        relin_coeff=base.relin_coeff * scale,
        scale_drift_coeff=base.scale_drift_coeff * scale,
        safety_factor=float(safety_factor),
    )


def observations_from_summary_csv(path: str | Path, backend: str) -> list[dict]:
    """Build representative observation entries from a v0.7 summary.csv file."""
    target = backend.strip().lower()
    rows: list[dict] = []
    with Path(path).open(newline="", encoding="utf-8") as handle:
        for row in csv.DictReader(handle):
            if row["backend"].strip().lower() != target:
                continue
            app = row["app"].strip().lower()
            if app == "moon":
                slots, depth, stage_count, input_bound = 8192, 2, 1, 1.0
                signals = (StageSignal(mask_l1_norm=1.0),)
            elif app == "energy":
                slots, depth, stage_count, input_bound = 16384, 3, 2, 2.0
                signals = (
                    StageSignal(mask_l1_norm=2.0, max_output_abs=2.5),
                    StageSignal(mask_l1_norm=1.0, max_output_abs=2.0),
                )
            else:
                continue
            rows.append({
                "slots": slots,
                "depth": depth,
                "scale_bits": 50,
                "stage_count": stage_count,
                "keys": int(float(row["keys"])),
                "rotations": int(float(row["rotations"])),
                "input_bound": input_bound,
                "stage_signals": signals,
                "hoisted": row["mode"].strip().lower() == "hoisted",
                "observed_error": float(row["max_error"]),
            })
    if not rows:
        raise ValueError(f"no observations found for backend {backend!r} in {path}")
    return rows


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Fit a calibrated CKKS ErrorProfile.")
    parser.add_argument("--backend", required=True, help="openfhe, seal, lattigo, or analytical")
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--from-observations", type=Path, help="JSON array of observation objects")
    source.add_argument("--from-summary-csv", type=Path, help="v0.7 summary.csv file")
    parser.add_argument("--safety-factor", type=float, default=2.0)
    parser.add_argument("--out", type=Path, default=None, help="Output JSON file (defaults to stdout)")
    args = parser.parse_args(argv)

    if args.from_summary_csv is not None:
        obs = observations_from_summary_csv(args.from_summary_csv, args.backend)
    else:
        obs = json.loads(args.from_observations.read_text(encoding="utf-8"))

    profile = fit_error_profile(args.backend, obs, safety_factor=args.safety_factor)
    payload = json.dumps(profile.to_dict(), indent=2) + "\n"
    if args.out is not None:
        args.out.write_text(payload, encoding="utf-8")
    else:
        print(payload, end="")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
