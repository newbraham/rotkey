#!/usr/bin/env python3
import hashlib
import json
from pathlib import Path
import struct
import sys

import numpy as np

from apps import WORKLOAD_LIMITS, workload
from rotkey.fast import optimize_fast
from rotkey.hoist import optimize_hoisted


def pack_plan_v1(plan, *, hoisting):
    return {
        "format": "rotkey.plan",
        "version": 1,
        "hoisting": hoisting,
        "slots": plan.slots,
        "layout": list(plan.layout),
        "keys": list(plan.keys),
        "stages": [
            {"offsets": list(st.offsets), "steps": [list(s) for s in st.steps]}
            for st in plan.stages
        ],
    }


def write_workload_bin(path, slots, depth, shape, terms, inputs, ref, physical):
    items = shape[0] * shape[1]
    with Path(path).open("wb") as out:
        out.write(struct.pack("<5Q", slots, items, depth, len(inputs), len(terms)))
        for pairs, coeff in terms:
            arr_pairs = np.asarray(pairs, dtype="<u8")
            arr_coeff = np.asarray(coeff, dtype="<f8")
            assert arr_pairs.shape == (len(arr_coeff), 2)
            out.write(struct.pack("<Q", len(arr_coeff)))
            out.write(arr_pairs.tobytes())
            out.write(arr_coeff.tobytes())
        out.write(np.ascontiguousarray(inputs, dtype="<f8").tobytes())
        out.write(np.ascontiguousarray(ref, dtype="<f8").tobytes())
        if physical is not None:
            y_wh, y_mean, y_std = physical
            out.write(struct.pack("<Q2d", len(y_wh), y_mean, y_std))
            out.write(np.ascontiguousarray(y_wh, dtype="<f8").tobytes())
        else:
            out.write(struct.pack("<Q2d", 0, 0.0, 0.0))


def export_one(app, budget, mode, out_dir):
    slots, depth, limits = WORKLOAD_LIMITS[app]
    cap = limits[budget] * 2**20
    settings = dict(depth=depth, threads=4, scale_bits=50, ring_dimension=2 * slots)
    shape, terms, inputs, ref, _ = workload(app)
    support = [pairs for pairs, _ in terms]

    if mode == "hoisted":
        plan = optimize_hoisted(slots, shape, support, memory_budget=cap, queries=8, **settings).plan
        hoisting = True
    elif mode == "fast":
        plan = optimize_fast(slots, shape, support, memory_budget=cap, queries=8, **settings)
        hoisting = False
    else:
        raise ValueError(f"unknown mode: {mode}")

    assert plan.estimate.threads == 4 and plan.estimate.rss_bytes <= cap
    doc = pack_plan_v1(plan, hoisting=hoisting)
    raw = (json.dumps(doc, separators=(",", ":")) + "\n").encode("utf-8")
    plan_path = Path(out_dir) / f"{app}_{budget}_{mode}.plan.json"
    plan_path.write_bytes(raw)
    plan_hash = hashlib.sha256(raw).hexdigest()
    return {
        "app": app,
        "budget": budget,
        "mode": mode,
        "cap": cap,
        "slots": slots,
        "depth": depth,
        "keys": len(plan.keys),
        "rotations": plan.operations,
        "rss_estimate": plan.estimate.rss_bytes,
        "plan_file": str(plan_path),
        "plan_hash": plan_hash,
        "input_hash": hashlib.sha256(np.ascontiguousarray(inputs, dtype="<f8").tobytes()).hexdigest(),
        "ref_hash": hashlib.sha256(np.ascontiguousarray(ref, dtype="<f8").tobytes()).hexdigest(),
    }


def prepare_all(out_dir):
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    manifest = {}
    for app, (slots, depth, _limits) in WORKLOAD_LIMITS.items():
        shape, terms, inputs, ref, physical = workload(app)
        write_workload_bin(out / f"{app}.bin", slots, depth, shape, terms, inputs, ref, physical)
        for budget in ("wide", "tight"):
            for mode in ("hoisted", "fast"):
                info = export_one(app, budget, mode, out)
                manifest[f"{app}:{budget}:{mode}"] = info
                print(f"{app}:{budget}:{mode}  keys={info['keys']}  rot={info['rotations']}  sha256={info['plan_hash']}")
    (out / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    if len(sys.argv) != 2:
        raise SystemExit("usage: export_plans.py OUT_DIR")
    prepare_all(sys.argv[1])
