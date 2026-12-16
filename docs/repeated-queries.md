# Measure repeated CKKS queries with OpenFHE

Use this experiment to compare the cost of finding a plan with the time
it saves when you reuse it. Each invocation runs one strategy in a fresh
process. The experiment uses the existing planners and leaves their
selection rules unchanged.

## Run a pair

Start in the repository root. The example needs NumPy and the OpenFHE
Python bindings. The following versions were tested with Python 3.13 on
Linux x86-64.

```sh
python3.13 -m venv .venv
. .venv/bin/activate
python -m pip install numpy==2.5.5 openfhe==1.6.1.1.24.4
python -m examples.measure_queries --case ring --strategy prefix --queries 8 --seed 42 > prefix.json
python -m examples.measure_queries --case ring --strategy joint --queries 8 --seed 42 > joint.json
```

Both strategies use the same input sequence and key budget. Each process
generates its own keys. The first query pays for the plan and setup. Later
queries reuse the context, keys and masks with new encrypted inputs.

- `prefix` packs rows contiguously and calls `optimize()` once. It counts
  each distinct offset once per stage. Within a stage it computes each
  intermediate rotation at most once.
- `joint` calls `optimize_joint()` to choose a layout, keys and shared
  rotation paths together.

## Compare cumulative times

This example prints both totals in milliseconds after each query. A
positive percentage means joint planning saved time up to that point.

```python
import json
from pathlib import Path

prefix = json.loads(Path("prefix.json").read_text())
joint = json.loads(Path("joint.json").read_text())
if (prefix["strategy"], joint["strategy"]) != ("prefix", "joint"):
    raise ValueError("Expected prefix.json followed by joint.json")
for field in ("case", "seed", "queries", "budget_bytes", "threads", "slots",
              "ring_dimension", "scale_bits", "depth", "numpy", "openfhe"):
    if prefix[field] != joint[field]:
        raise ValueError(f"Different {field} in the two runs")
for q, (left, right) in enumerate(zip(prefix["samples"], joint["samples"], strict=True), 1):
    if left["input_sha256"] != right["input_sha256"]:
        raise ValueError(f"Different inputs for query {q}")
    a, b = left["cumulative_ms"], right["cumulative_ms"]
    print(f"{q:2d}  {a:8.1f} ms  {b:8.1f} ms  {100 * (1 - b / a):+6.1f}%")
```

Use `--case fir` in both commands to measure signal filtering. Repeat the
pair with different seeds, alternate the order of the two strategies and
run one process at a time. Report the median and range of paired changes
at each query count. The cumulative times within a process share earlier
queries. Treat the process pair as the unit of replication.

## What the experiment measures

| Case | Input | Reference | CKKS depth | Key cap |
| --- | --- | --- | ---: | ---: |
| `ring` | 32 sectors × 119 samples | Regularized circular deconvolution by FFT | 2 | 6 |
| `fir` | 16 channels × 241 samples | 49-tap causal filter, square, then 11-sample moving average | 3 | 7 |

Both cases use 4,096 slots, ring dimension 16,384, a 50-bit scaling
modulus and four OpenMP threads. The budget is the estimated RSS growth
for the key cap plus 1 MiB. It excludes the context, masks, intermediate
ciphertexts and peak memory during key generation.

- `planning_ms` covers the search for a plan.
- `setup_ms` covers the context, keys and plaintext masks.
- `query_ms` covers packing, encryption, evaluation, decryption and
  reading the logical output for one input.
- `cumulative_ms` adds planning and setup once, then all query times
  through the current input. Divide by the number of completed queries
  to obtain the average cost per query.

Input generation, the plaintext reference, validation and JSON output
are outside the timed intervals. The example checks every decrypted
slot, including padding, against the reference. It rejects an absolute
error of `1e-5` or greater. The timings describe this machine and these
circuits. A single pair cannot establish a break-even point.

To predict cumulative time from a local profile, see
[Estimate time for repeated CKKS queries](timing.md).
