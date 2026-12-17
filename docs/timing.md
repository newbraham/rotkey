# Estimate time for repeated CKKS queries

A static plan gives the number of rotation keys, shared rotations and
mask products. A timing profile gives their costs on one machine. Use
`estimate_time` to price a plan without generating keys or encrypting
the target workload. Use [`optimize_cost`](cost.md) to select a plan by
time. The default `optimize_joint` still ranks plans by operation count.

## Calibrate once

From a checkout, use the [OpenFHE example environment](repeated-queries.md).
Choose a machine label and run the calibrator under the CPU settings you
expect to use for evaluation.

```sh
python -m examples.calibrate_time --machine "local CPU" --depth 2 > linear.json
python -m examples.calibrate_time --machine "local CPU" --depth 3 > squared.json
```

The example uses 4,096 slots, ring dimension 16,384, a 50-bit scale and
four OpenMP threads. Depth 2 profiles describe one linear stage. Depth 3
profiles describe two linear stages with a square in between. Seven
fresh processes measure synthetic operations and planning work. The
profile takes the median for each coefficient. Use `--samples` to
change the process count.

The default `--mode isolated` times each primitive on repeated operands.
Use `--mode interleaved` to rotate, multiply and add in sequence with
six rotation keys.

Use `--mode circuit` for a profile that includes rotation reuse and the
evaluation order of [the OpenFHE example](repeated-queries.md).

```sh
python -m examples.calibrate_time --machine "local CPU" --depth 2 --mode circuit > linear.json
python -m examples.calibrate_time --machine "local CPU" --depth 3 --mode circuit > squared.json
```

Each worker encrypts three fresh synthetic inputs. The first stage makes
31 rotations and uses 25 masks. At depth 3 a square leads into a second
stage with 19 rotations and 17 masks. Some intermediate rotations feed
several children and never receive a mask. The worker checks every
decrypted output against the same transform in cleartext.

For each stage, divide the time spent rotating, multiplying by masks
and adding by the corresponding operation counts. The remaining time
per input covers packing, encryption, the square if present, decryption,
output and loop overhead. Generating keys and preparing masks stay in
setup. All three modes produce the same profile format and use the same
cost formula. Select the mode on development cases before predicting new
workloads. Short queries and changes in machine load can affect the fit.

Recalibrate if the machine, software, parallelism or operation sequence
changes. The estimator checks CKKS dimensions, thread count and number
of stages. Only you can check that the environment label and the
operations between stages still describe the application.

## Include the cost of searching for keys

Two operators with the same number of weighted pairs can require very
different searches. To account for this, extend an existing profile on
the same machine. This optional step uses NumPy and the Python planner.
It generates no keys and runs no encrypted queries.

```sh
python -m examples.calibrate_planning linear.json > linear-search.json
python -m examples.calibrate_planning squared.json > squared-search.json
```

The default mode, `reuse`, builds plans repeatedly in one Python process.
If your application builds one plan per process, as
[`measure_queries`](repeated-queries.md) does, calibrate the first build
instead. Keep the two profiles in separate files.

```sh
python -m examples.calibrate_planning linear.json --mode fresh > linear-first.json
python -m examples.calibrate_planning squared.json --mode fresh > squared-first.json
```

In `fresh` mode each timed build runs in a new interpreter. The timer
starts after imports, support construction and the key budget calculation.
Starting interpreters makes calibration slower (360 processes per profile
at the default settings). Pricing a plan still uses the same formula.

The calibrator builds 60 synthetic supports per profile. It varies the
offsets, density and key budget, then times both strategies three times
per support. Use `--repeats` to change that count. A separate pass counts
work and checks that the plan stayed the same. The fit uses the median
time for each strategy and support. It minimizes squared residuals divided
by that median, with nonnegative rates.

## Price a plan

Only the standard library and rotkey are needed after calibration.
This example scans two explicit layouts and charges both to planning.

```python
import json
from pathlib import Path

from rotkey.joint import optimize_joint
from rotkey.timing import PlanningWork, TimeProfile, estimate_time

profile = TimeProfile.from_dict(json.loads(Path("linear-search.json").read_text()))
shape = (16, 192)
size = shape[0] * shape[1]
edges = [(i, (i + k * shape[1]) % size) for k in range(9) for i in range(size)]
layouts = [range(size), [i % 192 * 16 + i // 192 for i in range(size)]]
work = PlanningWork()
selected = optimize_joint(
    4096, shape, [edges], memory_budget=30 * 2**20,
    depth=2, ring_dimension=16384, scale_bits=50, threads=4, layouts=layouts, work=work,
)
cost = estimate_time(
    selected, profile, strategy="joint", edges=len(edges), layouts=len(layouts), work=work,
)
print(cost.planning_ms, cost.setup_ms, cost.query_ms)
print(cost.total_ms(1), cost.total_ms(8), cost.average_ms(8))
```

Create a fresh `PlanningWork` for each plan and pass it to both calls.
The planner adds to its counters throughout the search, including attempts
it discards. The estimator uses those counts to predict the cost of
building the same plan on the profiled machine. You still need to build
the plan once. Neither call uses the elapsed planning time as an input.

If you omit `work` or load an original profile without `search`, the
estimator uses the original pair and layout rates. With both present,
the fitted base rates replace the original rates and the estimator adds
the work costs. Setup and query coefficients stay the same.

Use `strategy="prefix"` for the compact prefix-sharing baseline from
[the measurement guide](repeated-queries.md). It scans one layout.
For joint search, pass the number of distinct layouts examined, including
discarded candidates. The default of one applies to a single layout.
If you run other searches before settling on a plan, charge their cost
once with `extra_planning_ms`. The estimate already includes a planning
term. Adding the elapsed time of that same search again would count it twice.

## Read the estimate

For each stage, let $r$ count the shared rotation steps and $m$ count
the distinct offsets. An identity offset uses a mask but no rotation.
Let $E$ count all weighted destination-source pairs, $L$ the layouts
scanned, $K$ the distinct keys and $M$ the sum of all mask counts.

| Component | Calculation in milliseconds |
| --- | --- |
| Planning | Strategy overhead plus $E$ edge costs and $L$ passes, each with its own overhead and per-edge cost, plus optional search work |
| Setup | Context and key pair, any multiplication keys, $K$ rotation keys, $M$ mask encodings and $E$ mask updates |
| One query | Packing, encryption, decryption, output and interstage squares, plus $r$ rotations, $m$ mask products and $m-1$ additions at each stage |

The search term sums each count times its rate in milliseconds.

| Counter | Work counted |
| --- | --- |
| `searches`, `targets` | Key searches and distinct nonzero shifts summed over those searches |
| `radix_trials` | Candidate radices checked against the key budget |
| `swap_layers` | Bitset layers extended or scored while testing key swaps |
| `bfs_edges` | Edges examined in shortest-path searches |
| `tree_edges`, `tree_visits` | Edges examined and distinct vertices discovered per rotation tree, including its root |

Calibration covers budgets of three to eight keys. The special one-key
path for long chains bypasses the counted searches. Measure it directly
before relying on its cost. Calibrate again if the search algorithm changes.

For a positive integer $Q$, the cumulative estimate is

$$
T(Q) = T_{plan} + T_{setup} + Q T_{query}.
$$

`a.first_faster_than(b)` returns the first positive integer for which
`a` costs strictly less than `b`, or `None` if it never does. A tie
does not count. A plan that wins at the first query can lose later.
Compare the two totals at your intended query count.

The model assumes stable execution rates. The calibrator divides a batch
of six rotation keys by six and times primitives at each stage. The original profile fits
planning cost on four synthetic bands with one and four layouts using
median pairwise slopes. Search time can vary with the offset pattern
and key budget even at the same edge count. Small predicted differences
need a paired measurement. The estimate excludes profile calibration,
input generation, validation, serialization and network transfer.
