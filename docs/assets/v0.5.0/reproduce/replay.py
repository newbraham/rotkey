import csv
import hashlib
import json
from pathlib import Path
import subprocess
import sys

sys.path.insert(0, str(Path("v05").resolve()))
from rotkey.calibration import calibrate
from rotkey.joint import JointPlan, Stage
from rotkey import estimate_ckks, plan

EXPORT_PLAN = """
from session import APP, choose, workload, json
shape, terms, *_ = workload(APP)
p = choose(shape, [pairs for pairs, _ in terms], {})
print(json.dumps([p.slots, p.layout, p.keys, p.operations,
                  [(s.offsets, s.steps) for s in p.stages]]))
"""


def restore(app, budget, method, sample):
    cmd = [sys.executable, "-B", "-c", EXPORT_PLAN, app, budget, method, "0"]
    n, layout, keys, operations, rows = json.loads(subprocess.check_output(cmd))
    stages = tuple(Stage(tuple(offsets), tuple(map(tuple, steps))) for offsets, steps in rows)
    memory = estimate_ckks(plan(n, keys), depth=sample["depth"], threads=4, ring_dimension=2*n)
    p = JointPlan(n, tuple(layout), tuple(keys), memory, operations, stages)
    digest = hashlib.sha256(repr((p.layout, p.stages, p.keys)).encode()).hexdigest()
    assert digest == sample["plan_hash"] and memory.rss_bytes <= sample["cap"]
    return p


def costs(r):
    yield r["context_ns"] + r["keygen_ns"] + r["masks_ns"]
    for i, q in enumerate(r["queries"]):
        yield q["enc_ns"] + q["eval_ns"] + q["dec_ns"] + (r["post_ns"] if i == 7 else 0)


def compare(app, budget):
    plans = {}
    seen = set()
    for block in range(8):
        rows = {}
        overhead = 0
        for method in ("hoisted", "fast", "adaptive", "direct", "joint", "cost"):
            r = json.loads(Path("results", f"{app}-{budget}-{method}-{block}.json").read_text())
            overhead += r["plan_ns"]
            if r["reason"] == "over_budget":
                continue
            if block == 0:
                key = r["plan_hash"], method in ("direct", "hoisted")
                if key not in seen:
                    plans[method] = restore(app, budget, method, r)
                    seen.add(key)
            if method in plans:
                rows[method] = list(costs(r))
        labels = {id(p): method for method, p in plans.items()}
        charged = []
        def measure(p):
            for part in rows[labels[id(p)]]:
                charged.append(part)
                yield part
        result = calibrate(plans.values(), measure)
        best = min(rows, key=lambda m: sum(rows[m]))
        assert result.selected is plans[best] and result.total == sum(rows[best])
        yield dict(app=app, budget=budget, block=block, order=" ".join(rows), winner=best,
                   plans=len(plans), parts=result.parts, full_parts=9*len(plans),
                   planning_ms=overhead/1e6, best_ms=result.total/1e6,
                   full_ms=(overhead+sum(map(sum, rows.values())))/1e6,
                   selective_ms=(overhead+sum(charged))/1e6)


if __name__ == "__main__":
    if not __debug__:
        raise RuntimeError("run with assertions enabled")
    rows = [r for app in ("field", "turbine") for budget in ("wide", "tight")
            for r in compare(app, budget)]
    with open("replay.csv", "w", newline="") as f:
        out = csv.DictWriter(f, fieldnames=rows[0], lineterminator="\n")
        out.writeheader()
        out.writerows(rows)
