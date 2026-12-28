#!/usr/bin/env python3
"""Benchmark pure-Python vs native C++17 rotkey::planner across profile_planner cases."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import random
import subprocess
import sys
import time


def _worker_run(block: int, backend: str, out_path: Path, repo_root: Path) -> None:
    sys.path.insert(0, str(repo_root))
    import examples.profile_planner as pp  # noqa: E402
    from rotkey._native import _load_library  # noqa: E402
    from rotkey.joint import JointPlan  # noqa: E402

    env_mode = os.environ.get("ROTKEY_PLANNER", "").strip().lower()
    if env_mode != backend:
        raise RuntimeError(f"expected ROTKEY_PLANNER={backend!r}, got {env_mode!r}")
    lib = _load_library()
    if backend == "native" and lib is None:
        raise RuntimeError("requested native planner, but _load_library() returned None")
    if backend == "python" and lib is not None:
        raise RuntimeError("requested python planner, but _load_library() returned a library")

    workloads = pp.build_workloads()
    cases = [(spec, mode) for spec in workloads for mode in spec.modes]
    rng = random.Random(20261228 + block // 2)
    rng.shuffle(cases)
    if block % 2 == 1:
        cases.reverse()

    rows = []
    for spec, mode in cases:
        t0 = time.perf_counter_ns()
        result, work = pp._execute_case(spec, mode, threads=4)
        elapsed_ns = time.perf_counter_ns() - t0
        selected_keys, operations = pp._verify_case_result(spec, mode, result)
        work_map = pp._work_dict(work) if mode in ("optimize", "joint", "cost") else pp._zero_work()

        if isinstance(result, JointPlan):
            canonical = json.dumps(
                pp.plan_to_v1_dict(result, hoisting=(mode == "hoisted")),
                sort_keys=True,
                separators=(",", ":"),
            )
        else:
            opt_plan = result.plan
            assert opt_plan is not None
            canonical = json.dumps(
                {
                    "keys": list(opt_plan.keys),
                    "offsets": list(opt_plan.offsets),
                    "paths": [list(p) for p in opt_plan.paths],
                },
                sort_keys=True,
                separators=(",", ":"),
            )

        rows.append({
            "block": block,
            "backend": backend,
            "workload": spec.name,
            "mode": mode,
            "slots": spec.slots,
            "stage_count": len(spec.stages),
            "edge_count": sum(len(s) for s in spec.stages),
            "target_count": pp._target_count(spec),
            "budget_keys": spec.budget_keys,
            "selected_keys": selected_keys,
            "operations": operations,
            "elapsed_ns": elapsed_ns,
            "work": work_map,
            "plan_sha256": hashlib.sha256(canonical.encode("utf-8")).hexdigest(),
        })

    tmp = out_path.with_suffix(".tmp")
    tmp.write_text(
        "".join(json.dumps(r, separators=(",", ":")) + "\n" for r in rows),
        encoding="utf-8",
    )
    tmp.replace(out_path)


def _orchestrate(args: argparse.Namespace) -> None:
    repo_root = args.repo_root.resolve()
    work_dir = args.work_dir.resolve()
    work_dir.mkdir(parents=True, exist_ok=True)
    out_jsonl = args.out.resolve()
    out_jsonl.parent.mkdir(parents=True, exist_ok=True)

    python_exe = args.python or sys.executable
    for block in range(args.blocks):
        backends = ["python", "native"] if block % 2 == 0 else ["native", "python"]
        for backend in backends:
            target = work_dir / f"planner_{backend}_b{block}.jsonl"
            if target.exists():
                continue
            env = dict(os.environ)
            env.pop("OMP_THREAD_LIMIT", None)
            env["OMP_NUM_THREADS"] = "4"
            env["ROTKEY_PLANNER"] = backend
            env["PYTHONDONTWRITEBYTECODE"] = "1"
            cmd = [
                python_exe,
                str(Path(__file__).resolve()),
                "--worker",
                "--block", str(block),
                "--backend", backend,
                "--out", str(target),
                "--repo-root", str(repo_root),
            ]
            subprocess.run(cmd, env=env, check=True)
        print(f"Completed planner block {block}/{args.blocks - 1}", flush=True)

    all_rows = []
    by_key = {}
    for block in range(args.blocks):
        for backend in ("python", "native"):
            path = work_dir / f"planner_{backend}_b{block}.jsonl"
            for line in path.read_text(encoding="utf-8").splitlines():
                if not line.strip():
                    continue
                row = json.loads(line)
                all_rows.append(row)
                by_key[(block, row["workload"], row["mode"], backend)] = row

    expected_cases = len(all_rows) // (2 * args.blocks)
    if expected_cases != 23:
        raise RuntimeError(f"expected 23 planner cases per (block, backend), got {expected_cases}")

    for block in range(args.blocks):
        keys = {(w, m) for (b, w, m, _) in by_key if b == block}
        for workload, mode in sorted(keys):
            py_row = by_key[(block, workload, mode, "python")]
            nat_row = by_key[(block, workload, mode, "native")]
            if py_row["plan_sha256"] != nat_row["plan_sha256"]:
                raise RuntimeError(
                    f"plan mismatch at block={block} {workload}/{mode}: "
                    f"python={py_row['plan_sha256']} native={nat_row['plan_sha256']}"
                )
            if py_row["work"] != nat_row["work"]:
                raise RuntimeError(
                    f"PlanningWork mismatch at block={block} {workload}/{mode}: "
                    f"python={py_row['work']} native={nat_row['work']}"
                )

    tmp = out_jsonl.with_suffix(".tmp")
    tmp.write_text(
        "".join(json.dumps(r, separators=(",", ":")) + "\n" for r in all_rows),
        encoding="utf-8",
    )
    tmp.replace(out_jsonl)
    print(f"Wrote {len(all_rows)} verified planner rows to {out_jsonl}", flush=True)


def main() -> None:
    parser = argparse.ArgumentParser(description="Benchmark Python vs native C++17 rotkey::planner.")
    parser.add_argument("--worker", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--block", type=int, default=0)
    parser.add_argument("--backend", choices=("python", "native"), default="python")
    parser.add_argument("--blocks", type=int, default=8)
    parser.add_argument("--python", type=str, default=None)
    parser.add_argument("--repo-root", type=Path, default=Path(__file__).resolve().parents[4])
    parser.add_argument("--work-dir", type=Path, default=Path("planner_results"))
    parser.add_argument("--out", type=Path, default=Path("planner_runs.jsonl"))
    args = parser.parse_args()

    if args.worker:
        _worker_run(args.block, args.backend, args.out, args.repo_root.resolve())
    else:
        _orchestrate(args)


if __name__ == "__main__":
    main()
