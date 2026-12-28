#!/usr/bin/env python3
"""Deterministic analyzer for v0.7.0 planner and cross-backend benchmark outputs."""

from __future__ import annotations

import csv
from collections import defaultdict
import json
from pathlib import Path
from statistics import median

BACKENDS = ("openfhe", "seal", "lattigo")
APPS = ("moon", "energy")
BUDGETS = ("wide", "tight")
MODES = ("hoisted", "fast")


def save_csv(path: str | Path, rows: list[dict]) -> None:
    if not rows:
        raise ValueError(f"no rows to write for {path}")
    with Path(path).open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(rows[0].keys()), lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)


def analyze_planner(path: Path) -> None:
    raw = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
    groups = defaultdict(list)
    for row in raw:
        groups[(row["workload"], row["mode"], row["backend"])].append(row)

    cases = sorted({(row["workload"], row["mode"]) for row in raw})
    assert len(cases) == 23, f"expected 23 planner cases, got {len(cases)}"

    summary_rows = []
    for workload, mode in cases:
        py_rows = sorted(groups[(workload, mode, "python")], key=lambda r: r["block"])
        nat_rows = sorted(groups[(workload, mode, "native")], key=lambda r: r["block"])
        assert len(py_rows) == len(nat_rows) and len(py_rows) >= 1
        assert [r["block"] for r in py_rows] == [r["block"] for r in nat_rows]
        assert len({r["plan_sha256"] for r in py_rows + nat_rows}) == 1
        for p, n in zip(py_rows, nat_rows, strict=True):
            assert p["work"] == n["work"]

        py_ms = [r["elapsed_ns"] / 1e6 for r in py_rows]
        nat_ms = [r["elapsed_ns"] / 1e6 for r in nat_rows]
        speedups = [p / n for p, n in zip(py_ms, nat_ms, strict=True)]
        reductions = [100.0 * (1.0 - n / p) for p, n in zip(py_ms, nat_ms, strict=True)]

        ref = py_rows[0]
        summary_rows.append({
            "workload": workload,
            "mode": mode,
            "blocks": len(py_rows),
            "slots": ref["slots"],
            "stage_count": ref["stage_count"],
            "edge_count": ref["edge_count"],
            "target_count": ref["target_count"],
            "budget_keys": ref["budget_keys"],
            "selected_keys": ref["selected_keys"],
            "operations": ref["operations"],
            "python_median_ms": median(py_ms),
            "python_min_ms": min(py_ms),
            "python_max_ms": max(py_ms),
            "native_median_ms": median(nat_ms),
            "native_min_ms": min(nat_ms),
            "native_max_ms": max(nat_ms),
            "speedup_median": median(speedups),
            "speedup_min": min(speedups),
            "speedup_max": max(speedups),
            "reduction_pct_median": median(reductions),
            "plan_sha256": ref["plan_sha256"],
            "parity_ok": 1,
        })

    save_csv("planner_summary.csv", summary_rows)


def session_metrics(row: dict) -> dict:
    assert row["queries"] == 8
    assert row["max_abs_error"] < 1e-5
    assert row["peak_kib"] > 0 and row["key_bytes"] > 0
    expected_total = (
        row["read_ns"] + row["context_ns"] + row["keygen_ns"] + row["mask_ns"]
        + row["enc_ns"] + row["eval_ns"] + row["dec_ns"]
    )
    assert row["total_ns"] == expected_total, (row["backend"], row["app"], row["budget"], row["mode"], row["block"])
    return {
        "total_ms": row["total_ns"] / 1e6,
        "q1_ms": row["q1_ns"] / 1e6,
        "read_ms": row["read_ns"] / 1e6,
        "context_ms": row["context_ns"] / 1e6,
        "keygen_ms": row["keygen_ns"] / 1e6,
        "mask_ms": row["mask_ns"] / 1e6,
        "enc_ms": row["enc_ns"] / 1e6,
        "eval_ms": row["eval_ns"] / 1e6,
        "dec_ms": row["dec_ns"] / 1e6,
        "peak_mib": row["peak_kib"] / 1024.0,
        "key_bytes": row["key_bytes"],
        "keys": row["keys"],
        "rotations": row["rotations"],
    }


def analyze_sessions(path: Path) -> None:
    raw = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
    groups = defaultdict(list)
    for row in raw:
        groups[(row["app"], row["budget"], row["backend"], row["mode"])].append(row)

    summary = []
    paired = []

    for app in APPS:
        for budget in BUDGETS:
            by_key = {}
            for backend in BACKENDS:
                for mode in MODES:
                    rows = sorted(groups[(app, budget, backend, mode)], key=lambda r: r["block"])
                    assert len(rows) >= 1
                    assert len({r["plan_hash"] for r in rows}) == 1
                    by_key[(backend, mode)] = rows

            for mode in MODES:
                ref_row = by_key[("openfhe", mode)][0]
                for backend in BACKENDS:
                    row = by_key[(backend, mode)][0]
                    for field in ("plan_hash", "slots", "keys", "rotations"):
                        assert row[field] == ref_row[field], (app, budget, mode, backend, field)

            for backend in BACKENDS:
                for mode in MODES:
                    rows = by_key[(backend, mode)]
                    cases = [session_metrics(r) for r in rows]
                    totals = [c["total_ms"] for c in cases]
                    q1s = [c["q1_ms"] for c in cases]
                    meds = {k: median(c[k] for c in cases) for k in cases[0]}
                    summary.append({
                        "app": app,
                        "budget": budget,
                        "backend": backend,
                        "mode": mode,
                        "blocks": len(rows),
                        "plan_hash": rows[0]["plan_hash"],
                        **meds,
                        "total_min_ms": min(totals),
                        "total_max_ms": max(totals),
                        "q1_min_ms": min(q1s),
                        "q1_max_ms": max(q1s),
                        "max_error": max(r["max_abs_error"] for r in rows),
                    })

            def add_ratio(comparison: str, treat: tuple[str, str], base: tuple[str, str], metric_names: tuple[str, ...]) -> None:
                t_cases = [session_metrics(r) for r in by_key[treat]]
                b_cases = [session_metrics(r) for r in by_key[base]]
                for name in metric_names:
                    ratios = [t[name] / b[name] for t, b in zip(t_cases, b_cases, strict=True)]
                    reductions = [100.0 * (1.0 - r) for r in ratios]
                    wins = sum(g > 0 for g in reductions)
                    paired.append({
                        "comparison": comparison,
                        "app": app,
                        "budget": budget,
                        "treatment": f"{treat[0]}-{treat[1]}",
                        "baseline": f"{base[0]}-{base[1]}",
                        "metric": name,
                        "ratio_median": median(ratios),
                        "reduction_pct_median": median(reductions),
                        "low_pct": min(reductions),
                        "high_pct": max(reductions),
                        "wins": wins,
                        "blocks": len(ratios),
                    })

            for backend in BACKENDS:
                add_ratio(
                    "hoisted_vs_fast",
                    (backend, "hoisted"),
                    (backend, "fast"),
                    ("total_ms", "q1_ms", "eval_ms", "peak_mib", "key_bytes"),
                )

            for mode in MODES:
                add_ratio(
                    "seal_vs_openfhe",
                    ("seal", mode),
                    ("openfhe", mode),
                    ("total_ms", "eval_ms", "keygen_ms", "peak_mib", "key_bytes"),
                )
                add_ratio(
                    "lattigo_vs_openfhe",
                    ("lattigo", mode),
                    ("openfhe", mode),
                    ("total_ms", "eval_ms", "keygen_ms", "peak_mib", "key_bytes"),
                )
                add_ratio(
                    "lattigo_vs_seal",
                    ("lattigo", mode),
                    ("seal", mode),
                    ("total_ms", "eval_ms", "keygen_ms", "peak_mib", "key_bytes"),
                )

    save_csv("summary.csv", summary)
    save_csv("paired.csv", paired)


if __name__ == "__main__":
    if not __debug__:
        raise RuntimeError("run with assertions enabled")
    planner_path = Path("planner_runs.jsonl")
    if planner_path.exists():
        analyze_planner(planner_path)
    sessions_path = Path("sessions.jsonl")
    if sessions_path.exists():
        analyze_sessions(sessions_path)
