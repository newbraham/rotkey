#!/usr/bin/env bash
set -euo pipefail
umask 077

exec 9>.run.lock
flock -n 9 || { echo "run.sh is already running in this directory" >&2; exit 1; }

: "${PYTHON:?set PYTHON to the interpreter with openfhe and numpy}"
: "${ROTKEY_CPUS:?set ROTKEY_CPUS to four CPU ids, e.g. 10,12,14,16}"

export OMP_NUM_THREADS=4
export OPENBLAS_NUM_THREADS=1
export OMP_THREAD_LIMIT=4
export PYTHONDONTWRITEBYTECODE=1

mkdir -p cases results plans_timed
"$PYTHON" export_plans.py prepare cases

"$PYTHON" - <<'PY'
import json
import os
from pathlib import Path
import random
import subprocess

py = os.environ["PYTHON"]
cpus = os.environ["ROTKEY_CPUS"]
manifest = json.loads(Path("cases/manifest.json").read_text(encoding="utf-8"))
cases = [("moon", "wide"), ("moon", "tight"), ("energy", "wide"), ("energy", "tight")]
variants = ["manual-cpp", "rotkey-py-hoisted", "rotkey-cpp-hoisted", "rotkey-py-fast", "rotkey-cpp-fast"]

def run_pinned(cmd):
    return subprocess.run(["taskset", "-c", cpus, *cmd], capture_output=True, text=True, check=True)

for block in range(8):
    rng = random.Random(20261224 + block // 2)
    case_order = list(cases)
    var_order = list(variants)
    rng.shuffle(case_order)
    rng.shuffle(var_order)
    if block % 2 == 1:
        case_order.reverse()
        var_order.reverse()

    for app, budget in case_order:
        for mode in ("hoisted", "fast"):
            plan_out = Path(f"plans_timed/{app}_{budget}_{mode}_b{block}.json")
            if not plan_out.exists():
                proc = run_pinned([py, "export_plans.py", "time-plan", app, budget, mode, "cases"])
                plan_out.write_text(proc.stdout, encoding="utf-8")

        for variant in var_order:
            target = Path(f"results/{app}_{budget}_{variant}_b{block}.json")
            if target.exists():
                continue
            if variant == "manual-cpp":
                meta = manifest[f"{app}:{budget}:manual"]
                cap = manifest[f"{app}:{budget}:hoisted"]["cap"]
                cmd = [
                    "./build/manual_client", app, budget, str(block), str(cap),
                    f"cases/{app}.bin", meta["plan_hash"],
                    f"{meta['input_hash']}:{meta['ref_hash']}",
                ]
                proc = run_pinned(cmd)
                record = json.loads(proc.stdout)
                record["plan_ns"] = 0
                record["export_ns"] = 0
                record["rss_estimate"] = meta["rss_estimate"]
            else:
                _, engine, mode = variant.split("-")
                meta = manifest[f"{app}:{budget}:{mode}"]
                plan_timing = json.loads(Path(f"plans_timed/{app}_{budget}_{mode}_b{block}.json").read_text(encoding="utf-8"))
                plan_file = f"cases/{app}_{budget}_{mode}.plan.json"
                if engine == "py":
                    cmd = [py, "session_py.py", app, budget, mode, str(block), plan_file]
                else:
                    cmd = [
                        "./build/rotkey_client", app, budget, mode, str(block), str(meta["cap"]),
                        f"cases/{app}.bin", plan_file, meta["plan_hash"],
                        f"{meta['input_hash']}:{meta['ref_hash']}",
                    ]
                proc = run_pinned(cmd)
                record = json.loads(proc.stdout)
                record["plan_ns"] = plan_timing["plan_ns"]
                record["export_ns"] = plan_timing["export_ns"]
                record["rss_estimate"] = meta["rss_estimate"]

            tmp = target.with_suffix(".tmp")
            tmp.write_text(json.dumps(record, separators=(",", ":")) + "\n", encoding="utf-8")
            tmp.replace(target)
    print(f"Completed block {block}/7", flush=True)
PY
