import json
import os
from pathlib import Path
import subprocess
import sys
import time


def calibrate(name, slots, depth):
    output = Path(f"{name}.json")
    if output.exists():
        return
    folder = Path(f"cal-{name}")
    folder.mkdir(exist_ok=True)
    examples = folder / "examples"
    examples.mkdir(exist_ok=True)
    for script in ("measure_queries.py", "calibrate_time.py"):
        text = (Path("v04/examples") / script).read_text()
        text = text.replace("16384", str(2 * slots)).replace("SLOTS = 4096", f"SLOTS = {slots}")
        text = text.replace("plan(SLOTS, [1]), threads=THREADS",
                            "plan(SLOTS, [1]), depth=depth, ring_dimension=2*SLOTS, threads=THREADS")
        (examples / script).write_text(text)
    args = [sys.executable, "-B", "-m", "examples.calibrate_time",
            "--machine", "four threads", "--depth", str(depth), "--mode", "circuit", "--samples", "7"]
    start = time.perf_counter_ns()
    profile = json.loads(subprocess.check_output(args, cwd=folder,
                         env=dict(os.environ, PYTHONPATH=str(Path("v04").resolve()))))
    elapsed = time.perf_counter_ns() - start
    assert profile["slots"] == slots and profile["ring_dimension"] == 2 * slots
    output.write_text(json.dumps(dict(profile=profile, elapsed_ns=elapsed), indent=2))
    print(name, elapsed / 1e9, flush=True)


if __name__ == "__main__":
    calibrate("field", 8192, 2)
    calibrate("turbine", 16384, 3)
