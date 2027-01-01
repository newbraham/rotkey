"""Check Python exports against the native reader and the cost example's edges."""

import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory


ROOT = Path(__file__).resolve().parents[2]
MODES = [
    ["joint"],
    ["joint", "--fast"],
    ["joint", "--hoisted", "--queries", "8"],
    ["joint", "--profile", "examples/time-profile.json", "--queries", "1"],
    ["precision", "--max-error", "1e-6"],
    ["precision", "--max-error", "1e-6", "--hoisted"],
    ["adaptive", "--factor", "2"],
    ["certify"],
]


with TemporaryDirectory() as tmp:
    path = Path(tmp, "plan.json")
    for mode in MODES:
        cmd = [sys.executable, "-m", "rotkey", *mode, "--slots", "8", "--threads", "1",
               "--memory-budget", "64MiB", "--workload", "examples/cost.json", "--plan-json"]
        with path.open("wb") as output:
            subprocess.run(cmd, cwd=ROOT, stdout=output, check=True)
        subprocess.run([sys.argv[1], path], check=True)
