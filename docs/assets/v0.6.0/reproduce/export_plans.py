import hashlib
import json
import os
from pathlib import Path
import struct
import sys
from time import perf_counter_ns as clock

import numpy as np

from apps import WORKLOAD_LIMITS, manual_schedule, workload
import rotkey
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
        "stages": [{"offsets": list(st.offsets), "steps": [list(s) for s in st.steps]} for st in plan.stages],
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


def measure_plan_export(app, budget, mode, out_dir):
    slots, depth, limits = WORKLOAD_LIMITS[app]
    cap = limits[budget] * 2**20
    settings = dict(depth=depth, threads=4, scale_bits=50, ring_dimension=2 * slots)
    shape, terms, inputs, ref, physical = workload(app)
    support = [pairs for pairs, _ in terms]

    t0 = clock()
    if mode == "hoisted":
        plan = optimize_hoisted(slots, shape, support, memory_budget=cap, queries=8, **settings).plan
        hoisting = True
    elif mode == "fast":
        plan = optimize_fast(slots, shape, support, memory_budget=cap, queries=8, **settings)
        hoisting = False
    else:
        raise ValueError(mode)
    t1 = clock()
    doc = pack_plan_v1(plan, hoisting=hoisting)
    payload = json.dumps(doc, separators=(",", ":"))
    plan_path = Path(out_dir) / f"{app}_{budget}_{mode}.plan.json"
    plan_path.write_text(payload + "\n", encoding="utf-8")
    t2 = clock()
    assert plan.estimate.threads == 4 and plan.estimate.rss_bytes <= cap
    return {
        "app": app,
        "budget": budget,
        "mode": mode,
        "cap": cap,
        "slots": slots,
        "depth": depth,
        "plan_ns": t1 - t0,
        "export_ns": t2 - t1,
        "keys": len(plan.keys),
        "rotations": plan.operations,
        "rss_estimate": plan.estimate.rss_bytes,
        "plan_hash": hashlib.sha256(payload.encode("utf-8")).hexdigest(),
        "input_hash": hashlib.sha256(np.ascontiguousarray(inputs, dtype="<f8").tobytes()).hexdigest(),
        "ref_hash": hashlib.sha256(np.ascontiguousarray(ref, dtype="<f8").tobytes()).hexdigest(),
    }


def prepare_all(out_dir):
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    manifest = {}
    for app, (slots, depth, limits) in WORKLOAD_LIMITS.items():
        shape, terms, inputs, ref, physical = workload(app)
        write_workload_bin(out / f"{app}.bin", slots, depth, shape, terms, inputs, ref, physical)
        for budget in ("wide", "tight"):
            layout, keys, stages = manual_schedule(app, budget)
            est = rotkey.estimate_ckks(
                rotkey.plan(slots, keys),
                depth=depth, scale_bits=50, ring_dimension=2 * slots, threads=4,
            )
            assert est.rss_bytes <= limits[budget] * 2**20, (app, budget, est.rss_bytes)
            manifest[f"{app}:{budget}:manual"] = {
                "keys": list(keys),
                "rss_estimate": est.rss_bytes,
                "rotations": sum(len(steps) for _, steps in stages),
                "plan_hash": hashlib.sha256(repr((layout, keys, stages)).encode()).hexdigest(),
                "input_hash": hashlib.sha256(np.ascontiguousarray(inputs, dtype="<f8").tobytes()).hexdigest(),
                "ref_hash": hashlib.sha256(np.ascontiguousarray(ref, dtype="<f8").tobytes()).hexdigest(),
            }
            for mode in ("hoisted", "fast"):
                info = measure_plan_export(app, budget, mode, out)
                manifest[f"{app}:{budget}:{mode}"] = info
    (out / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] == "prepare":
        prepare_all(sys.argv[2])
    elif len(sys.argv) == 6 and sys.argv[1] == "time-plan":
        if not __debug__ or len(os.sched_getaffinity(0)) != 4:
            raise RuntimeError("use four CPUs and enable assertions")
        print(json.dumps(measure_plan_export(sys.argv[2], sys.argv[3], sys.argv[4], sys.argv[5])))
    else:
        raise SystemExit("usage: export_plans.py prepare OUT | time-plan APP BUDGET MODE OUT")
