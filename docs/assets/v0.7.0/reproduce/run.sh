#!/usr/bin/env bash
set -euo pipefail
umask 077

exec 9>.run.lock
flock -n 9 || { echo "run.sh is already running in this directory" >&2; exit 1; }

: "${PYTHON:?set PYTHON to the interpreter with rotkey and numpy}"
ROTKEY_CPU="${ROTKEY_CPU:-18}"
BLOCKS="${BLOCKS:-8}"
REPO_ROOT="${REPO_ROOT:-$(cd ../../../.. && pwd)}"
OPENFHE_BIN="${OPENFHE_BIN:-./build/openfhe_client}"
SEAL_BIN="${SEAL_BIN:-./build/seal_client}"
LATTIGO_BIN="${LATTIGO_BIN:-./build/lattigo_client}"

export OMP_NUM_THREADS=1
export OPENBLAS_NUM_THREADS=1
export OMP_THREAD_LIMIT=1
export GOMAXPROCS=1
export PYTHONDONTWRITEBYTECODE=1

mkdir -p cases results planner_results
if [ ! -f cases/manifest.json ]; then
    PYTHONPATH="$REPO_ROOT:${PYTHONPATH:-}" "$PYTHON" export_plans.py cases
fi

if [ ! -x "$LATTIGO_BIN" ]; then
    mkdir -p "$(dirname "$LATTIGO_BIN")"
    (cd lattigo_client && go build -o "$(cd .. && pwd)/${LATTIGO_BIN#./}" .)
fi

ROTKEY_CPU="$ROTKEY_CPU" BLOCKS="$BLOCKS" \
OPENFHE_BIN="$OPENFHE_BIN" SEAL_BIN="$SEAL_BIN" LATTIGO_BIN="$LATTIGO_BIN" \
"$PYTHON" - <<'PY'
import json
import os
from pathlib import Path
import random
import subprocess

cpu = os.environ["ROTKEY_CPU"]
blocks = int(os.environ["BLOCKS"])
bins = {
    "openfhe": os.environ["OPENFHE_BIN"],
    "seal": os.environ["SEAL_BIN"],
    "lattigo": os.environ["LATTIGO_BIN"],
}
manifest = json.loads(Path("cases/manifest.json").read_text(encoding="utf-8"))
cases = [("moon", "wide"), ("moon", "tight"), ("energy", "wide"), ("energy", "tight")]
backends = ["openfhe", "seal", "lattigo"]
modes = ["hoisted", "fast"]

for block in range(blocks):
    rng = random.Random(20261228 + block // 2)
    case_order = list(cases)
    backend_order = list(backends)
    mode_order = list(modes)
    rng.shuffle(case_order)
    rng.shuffle(backend_order)
    rng.shuffle(mode_order)
    if block % 2 == 1:
        case_order.reverse()
        backend_order.reverse()
        mode_order.reverse()

    for app, budget in case_order:
        for backend in backend_order:
            for mode in mode_order:
                target = Path(f"results/{app}_{budget}_{backend}_{mode}_b{block}.json")
                if target.exists():
                    continue
                meta = manifest[f"{app}:{budget}:{mode}"]
                cmd = [
                    "taskset", "-c", cpu,
                    bins[backend],
                    "--app", app,
                    "--plan", f"cases/{app}_{budget}_{mode}.plan.json",
                    "--data", f"cases/{app}.bin",
                    "--block", str(block),
                    "--budget", budget,
                    "--mode", mode,
                    "--out", str(target),
                ]
                subprocess.run(cmd, check=True)
                rec = json.loads(target.read_text(encoding="utf-8"))
                if rec["plan_hash"] != meta["plan_hash"]:
                    raise RuntimeError(f"plan_hash mismatch in {target}: {rec['plan_hash']} != {meta['plan_hash']}")
    print(f"Completed backend block {block}/{blocks - 1}", flush=True)

records = []
for p in sorted(Path("results").glob("*.json")):
    records.append(json.loads(p.read_text(encoding="utf-8")))
tmp = Path("sessions.jsonl.tmp")
tmp.write_text("".join(json.dumps(r, separators=(",", ":")) + "\n" for r in records), encoding="utf-8")
tmp.replace(Path("sessions.jsonl"))
print(f"Wrote {len(records)} session rows to sessions.jsonl", flush=True)
PY

env -u OMP_THREAD_LIMIT OMP_NUM_THREADS=4 taskset -c "$ROTKEY_CPU" "$PYTHON" bench_planner.py \
    --blocks "$BLOCKS" \
    --python "$PYTHON" \
    --repo-root "$REPO_ROOT" \
    --work-dir planner_results \
    --out planner_runs.jsonl
