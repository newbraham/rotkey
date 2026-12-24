import csv
from collections import defaultdict
import json
from pathlib import Path
from statistics import median


def save(name, rows):
    with open(name, "w", newline="") as f:
        out = csv.DictWriter(f, fieldnames=rows[0], lineterminator="\n")
        out.writeheader()
        out.writerows(rows)


def metrics(row):
    setup = sum(row[k] for k in ("context_ns", "keygen_ns", "masks_ns"))
    queries = row["queries"]
    assert len(queries) == 8
    assert all(q["ordinary"] + q["shared"] == row["rotations"] for q in queries)
    assert max(q["error"] for q in queries) < 1e-5
    assert row["peak_kib"] > 0 and row["key_bytes"] > 0
    assert row["rss_estimate"] <= row["cap"]
    times = [sum(q[k] for k in ("enc_ns", "eval_ns", "dec_ns")) for q in queries]
    first = row["plan_ns"] + setup
    total = (first + sum(times) + row["post_ns"])/1e6
    return dict(total_ms=total, first_ms=(first+times[0])/1e6,
                two_ms=(first+sum(times[:2]))/1e6, four_ms=(first+sum(times[:4]))/1e6,
                plan_ms=row["plan_ns"]/1e6, setup_ms=setup/1e6, mean_query_ms=sum(times)/8e6,
                post_ms=row["post_ns"]/1e6, profile_ms=row["profile_ns"]/1e6,
                cold_ms=total+row["profile_ns"]/1e6, peak_mib=row["peak_kib"]/1024,
                key_bytes=row["key_bytes"], keys=row["keys"], rotations=row["rotations"])


def summarize(raw):
    groups = defaultdict(list)
    for row in raw:
        groups[row["app"], row["budget"], row["planner"]].append(row)
    fastest = {}
    for row in raw:
        if "queries" in row:
            key = row["app"], row["budget"], row["block"]
            fastest[key] = min(fastest.get(key, float("inf")), metrics(row)["total_ms"])
    assert len(fastest) == 32
    summary, paired = [], []
    for (app, budget, method), rows in sorted(groups.items()):
        rows.sort(key=lambda x: x["block"])
        assert [r["block"] for r in rows] == list(range(8))
        assert len({r["plan_hash"] for r in rows}) == 1
        baseline = sorted(groups[app, budget, "cost"], key=lambda r: r["block"])
        for row, ref in zip(rows, baseline):
            for key in ("input_hash", "ref_hash", "slots", "cap", "depth"):
                assert row[key] == ref[key]
        if method == "direct" and budget == "tight":
            assert all(r["reason"] == "over_budget" and r["rss_estimate"] > r["cap"] and
                       "queries" not in r for r in rows)
            continue
        cases = [metrics(r) for r in rows]
        times = [c["total_ms"] for c in cases]
        excess = [100*(t/fastest[app, budget, i]-1) for i,t in enumerate(times)]
        group = dict(app=app, budget=budget, planner=method)
        values = {k: median(c[k] for c in cases) for k in cases[0]}
        summary.append(dict(**group, **values, min_ms=min(times), max_ms=max(times),
                            median_excess_pct=median(excess), fastest_blocks=excess.count(0),
                            reason=rows[0]["reason"], max_error=max(q["error"] for r in rows for q in r["queries"])))
        if method == "cost":
            continue
        for key in ("first_ms", "total_ms", "peak_mib", "key_bytes"):
            gains = [100*(1-c[key]/metrics(b)[key]) for c,b in zip(cases,baseline)]
            wins = sum(v > 0 for v in gains)
            paired.append(dict(**group, metric=key, reduction_pct=median(gains), low=min(gains),
                               high=max(gains), wins=wins, consistent=int(median(gains)>=5 and wins>=7)))
    assert len(summary) == 22
    save("summary.csv", summary)
    save("paired.csv", paired)


def replay(raw):
    blocks = defaultdict(dict)
    for row in raw:
        blocks[row["app"], row["budget"], row["block"]][row["planner"]] = row
    results = []
    for app, budget, block in sorted(blocks, key=lambda k: (k[0], k[1] == "tight", k[2])):
        rows = blocks[app, budget, block]
        planning = sum(r["plan_ns"] for r in rows.values())
        seen = set()
        costs = {}
        charged = parts = 0
        best = None
        for name in ("hoisted", "fast", "adaptive", "direct", "joint", "cost"):
            row = rows[name]
            key = row["plan_hash"], name in ("direct", "hoisted")
            if "queries" not in row or key in seen:
                continue
            seen.add(key)
            times = [row["context_ns"] + row["keygen_ns"] + row["masks_ns"]]
            times.extend(q["enc_ns"]+q["eval_ns"]+q["dec_ns"] for q in row["queries"])
            times[-1] += row["post_ns"]
            costs[name] = sum(times)
            subtotal = 0
            for duration in times:
                subtotal += duration
                parts += 1
                if best is not None and subtotal >= best:
                    break
            charged += subtotal
            best = min(costs.values())
        results.append(dict(app=app, budget=budget, block=block, order=" ".join(costs),
                            winner=min(costs, key=costs.get), plans=len(costs), parts=parts,
                            full_parts=9*len(costs), planning_ms=planning/1e6, best_ms=best/1e6,
                            full_ms=(planning+sum(costs.values()))/1e6, selective_ms=(planning+charged)/1e6))
    save("replay.csv", results)


if __name__ == "__main__":
    if not __debug__:
        raise RuntimeError("run with assertions enabled")
    if Path("results").exists():
        records = [json.loads(path.read_text()) for path in sorted(Path("results").glob("*.json"))]
        Path("sessions.jsonl").write_text("".join(json.dumps(r, separators=(",", ":"))+"\n" for r in records))
    raw = [json.loads(line) for line in Path("sessions.jsonl").read_text().splitlines()]
    assert len(raw) == 192
    summarize(raw)
    replay(raw)
