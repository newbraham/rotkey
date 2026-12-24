import csv
from collections import defaultdict
import json
from pathlib import Path
from statistics import median


def save(name, rows):
    with open(name, "w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(rows[0].keys()), lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)


def metrics(row):
    queries = row["queries"]
    assert len(queries) == 8
    assert all(q["ordinary"] + q["shared"] == row["rotations"] for q in queries)
    assert max(q["error"] for q in queries) < 1e-5
    assert row["peak_kib"] > 0 and row["key_bytes"] > 0
    assert row["rss_estimate"] <= row["cap"]

    plan_export = row["plan_ns"] + row["export_ns"]
    setup = row["read_ns"] + row["context_ns"] + row["keygen_ns"] + row["masks_ns"]
    q_times = [q["enc_ns"] + q["eval_ns"] + q["dec_ns"] for q in queries]
    saved_total = (setup + sum(q_times) + row["post_ns"]) / 1e6
    fresh_total = (plan_export + setup + sum(q_times) + row["post_ns"]) / 1e6
    saved_first = (setup + q_times[0]) / 1e6
    fresh_first = (plan_export + setup + q_times[0]) / 1e6
    return {
        "saved_total_ms": saved_total,
        "fresh_total_ms": fresh_total,
        "saved_first_ms": saved_first,
        "fresh_first_ms": fresh_first,
        "saved_two_ms": (setup + sum(q_times[:2])) / 1e6,
        "saved_four_ms": (setup + sum(q_times[:4])) / 1e6,
        "plan_ms": row["plan_ns"] / 1e6,
        "export_ms": row["export_ns"] / 1e6,
        "read_ms": row["read_ns"] / 1e6,
        "context_ms": row["context_ns"] / 1e6,
        "keygen_ms": row["keygen_ns"] / 1e6,
        "masks_ms": row["masks_ns"] / 1e6,
        "read_plus_masks_ms": (row["read_ns"] + row["masks_ns"]) / 1e6,
        "setup_ms": setup / 1e6,
        "mean_enc_ms": sum(q["enc_ns"] for q in queries) / 8e6,
        "mean_eval_ms": sum(q["eval_ns"] for q in queries) / 8e6,
        "mean_dec_ms": sum(q["dec_ns"] for q in queries) / 8e6,
        "mean_enc_dec_ms": sum(q["enc_ns"] + q["dec_ns"] for q in queries) / 8e6,
        "mean_query_ms": sum(q_times) / 8e6,
        "post_ms": row["post_ns"] / 1e6,
        "peak_mib": row["peak_kib"] / 1024.0,
        "key_bytes": row["key_bytes"],
        "keys": row["keys"],
        "rotations": row["rotations"],
        "ordinary": queries[0]["ordinary"],
        "shared": queries[0]["shared"],
        "branches": queries[0]["branches"],
    }


def summarize(raw):
    groups = defaultdict(list)
    for row in raw:
        groups[row["app"], row["budget"], row["variant"]].append(row)

    variants = ("manual-cpp", "rotkey-py-hoisted", "rotkey-cpp-hoisted", "rotkey-py-fast", "rotkey-cpp-fast")
    summary = []
    paired = []

    for app in ("moon", "energy"):
        for budget in ("wide", "tight"):
            by_var = {}
            for variant in variants:
                rows = sorted(groups[app, budget, variant], key=lambda r: r["block"])
                assert [r["block"] for r in rows] == list(range(8))
                assert len({r["plan_hash"] for r in rows}) == 1
                by_var[variant] = rows

            ref_rows = by_var["manual-cpp"]
            for variant in variants:
                for row, ref in zip(by_var[variant], ref_rows, strict=True):
                    for field in ("input_hash", "ref_hash", "slots", "cap", "depth"):
                        assert row[field] == ref[field]

            for mode in ("hoisted", "fast"):
                py_row = by_var[f"rotkey-py-{mode}"][0]
                cpp_row = by_var[f"rotkey-cpp-{mode}"][0]
                for field in ("plan_hash", "keys", "rotations", "hoisting"):
                    assert py_row[field] == cpp_row[field]
                for field in ("ordinary", "shared", "branches"):
                    assert py_row["queries"][0][field] == cpp_row["queries"][0][field]

            for variant in variants:
                rows = by_var[variant]
                cases = [metrics(r) for r in rows]
                saved = [c["saved_total_ms"] for c in cases]
                fresh = [c["fresh_total_ms"] for c in cases]
                values = {k: median(c[k] for c in cases) for k in cases[0]}
                summary.append({
                    "app": app,
                    "budget": budget,
                    "variant": variant,
                    **values,
                    "saved_min_ms": min(saved),
                    "saved_max_ms": max(saved),
                    "fresh_min_ms": min(fresh),
                    "fresh_max_ms": max(fresh),
                    "max_error": max(q["error"] for r in rows for q in r["queries"]),
                    "max_load": max(r["load"] for r in rows),
                })

            def add_pairs(comparison, treat, base, metric_names):
                t_cases = [metrics(r) for r in by_var[treat]]
                b_cases = [metrics(r) for r in by_var[base]]
                for name in metric_names:
                    gains = [100.0 * (1.0 - t[name] / b[name]) for t, b in zip(t_cases, b_cases, strict=True)]
                    wins = sum(g > 0 for g in gains)
                    paired.append({
                        "comparison": comparison,
                        "app": app,
                        "budget": budget,
                        "treatment": treat,
                        "baseline": base,
                        "metric": name,
                        "reduction_pct": median(gains),
                        "low_pct": min(gains),
                        "high_pct": max(gains),
                        "wins": wins,
                        "consistent": int(median(gains) >= 5.0 and wins >= 7),
                    })

            for mode in ("hoisted", "fast"):
                add_pairs(
                    "same_plan_cpp_vs_py",
                    f"rotkey-cpp-{mode}",
                    f"rotkey-py-{mode}",
                    ("saved_first_ms", "saved_total_ms", "fresh_total_ms", "read_plus_masks_ms",
                     "mean_enc_dec_ms", "mean_eval_ms", "peak_mib"),
                )
                add_pairs(
                    "plan_choice_in_cpp",
                    f"rotkey-cpp-{mode}",
                    "manual-cpp",
                    ("saved_first_ms", "saved_total_ms", "fresh_total_ms", "peak_mib", "key_bytes"),
                )

    assert len(summary) == 20
    save("summary.csv", summary)
    save("paired.csv", paired)


if __name__ == "__main__":
    if not __debug__:
        raise RuntimeError("run with assertions enabled")
    if Path("results").exists():
        records = [json.loads(p.read_text(encoding="utf-8")) for p in sorted(Path("results").glob("*.json"))]
        Path("sessions.jsonl").write_text(
            "".join(json.dumps(r, separators=(",", ":")) + "\n" for r in records),
            encoding="utf-8",
        )
    raw = [json.loads(line) for line in Path("sessions.jsonl").read_text(encoding="utf-8").splitlines() if line.strip()]
    assert len(raw) == 160, f"expected 160 rows, got {len(raw)}"
    summarize(raw)
