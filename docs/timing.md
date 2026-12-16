# Estimate time for repeated CKKS queries

A static plan gives the number of rotation keys, shared rotations and
mask products. A timing profile gives their costs on one machine. Use
`estimate_time` to price a plan without generating keys or encrypting
the target workload. The planners still rank candidates by operation
counts.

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
six rotation keys. Both modes use the same cost formula. Choose a mode
on development cases before evaluating new workloads.

Recalibrate if the machine, software, parallelism or operation sequence
changes. The estimator checks CKKS dimensions, thread count and number
of stages. Only you can check that the environment label and the
operations between stages still describe the application.

## Price a plan

Only the standard library and rotkey are needed after calibration.
This example scans two explicit layouts and charges both to planning.

```python
import json
from pathlib import Path

from rotkey.joint import optimize_joint
from rotkey.timing import TimeProfile, estimate_time

profile = TimeProfile.from_dict(json.loads(Path("linear.json").read_text()))
shape = (16, 192)
size = shape[0] * shape[1]
edges = [(i, (i + k * shape[1]) % size) for k in range(9) for i in range(size)]
layouts = [range(size), [i % 192 * 16 + i // 192 for i in range(size)]]
selected = optimize_joint(
    4096, shape, [edges], memory_budget=30 * 2**20,
    depth=2, ring_dimension=16384, scale_bits=50, threads=4, layouts=layouts,
)
cost = estimate_time(
    selected, profile, strategy="joint", edges=len(edges), layouts=len(layouts),
)
print(cost.planning_ms, cost.setup_ms, cost.query_ms)
print(cost.total_ms(1), cost.total_ms(8), cost.average_ms(8))
```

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
| Planning | Strategy overhead plus $E$ edge costs and $L$ passes, each with its own overhead and per-edge cost |
| Setup | Context and key pair, any multiplication keys, $K$ rotation keys, $M$ mask encodings and $E$ mask updates |
| One query | Packing, encryption, decryption, output and interstage squares, plus $r$ rotations, $m$ mask products and $m-1$ additions at each stage |

For a positive integer $Q$, the cumulative estimate is

$$
T(Q) = T_{plan} + T_{setup} + Q T_{query}.
$$

`a.first_faster_than(b)` returns the first positive integer for which
`a` costs strictly less than `b`, or `None` if it never does. A tie
does not count. A plan that wins at the first query can lose later.
Compare the two totals at your intended query count.

The model assumes stable execution rates. The calibrator divides a batch
of six rotation keys by six and times primitives at each stage. It fits
planning cost on four synthetic bands with one and four layouts using
median pairwise slopes. Search time can vary with the offset pattern
and key budget even at the same edge count. Small predicted differences
need a paired measurement. The estimate excludes profile calibration,
input generation, validation, serialization and network transfer.
