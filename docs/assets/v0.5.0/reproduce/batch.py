from pathlib import Path
import json
import random
import subprocess
import sys
import time


def session(app, budget, method, block):
    target = Path("results", f"{app}-{budget}-{method}-{block}.json")
    if not target.exists():
        data = subprocess.check_output([sys.executable, "-B", "session.py", app, budget, method, str(block)])
        row = json.loads(data)
        assert [row[k] for k in ("app", "budget", "planner", "block")] == [app, budget, method, block]
        if method == "direct" and budget == "tight":
            assert row["reason"] == "over_budget"
        else:
            assert len(row["queries"]) == 8
        part = target.with_suffix(".tmp")
        part.write_bytes(data)
        part.replace(target)
    return json.loads(target.read_bytes())


rng = random.Random(506240)
for block in range(8):
    if block % 2 == 0:
        order = [(app, cap) for app in ("field", "turbine") for cap in ("wide", "tight")]
        rng.shuffle(order)
        methods = ["joint", "cost", "fast", "adaptive", "hoisted", "direct"]
        rng.shuffle(methods)
    else:
        order.reverse()
        methods.reverse()
    for app, budget in order:
        print(time.ctime(), block, app, budget, methods, flush=True)
        runs = [session(app, budget, m, block) for m in methods]
        for key in ("input_hash", "ref_hash", "cap", "slots", "depth"):
            assert len({r[key] for r in runs}) == 1
        print("complete", [(r["planner"], r["keys"], r["reason"]) for r in runs], flush=True)
print("PASS", flush=True)
