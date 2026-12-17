# Cost planning on eight held-out CKKS workloads

For eight queries the [cost planner](cost.md) had the lowest median
session time on five workloads. Its median paired saving over v0.3.0
was 1.57%. None of the eight reached the predefined threshold for a
consistent time saving at this horizon. Peak process RSS fell on seven
workloads, with a median paired reduction of 19.96%.

## Measured time for eight queries

Times are medians of eight fresh sessions in milliseconds. The last
column shows the observed range for the cost planner. All four strategies
use the same OpenFHE evaluator and reuse shared rotation prefixes.

| Workload | Direct | Binary | v0.3.0 | Cost | Cost range |
| --- | ---: | ---: | ---: | ---: | ---: |
| Periodic Blackman filter | 707.2 | 1285.5 | 434.4 | 413.4 | 405–444 |
| Irregular comb filter | 295.6 | 420.7 | 300.6 | 307.4 | 302–319 |
| Legendre evaluation | 778.5 | 2129.5 | 775.2 | 763.2 | 748–771 |
| Cyclic interpolation | 294.8 | 843.2 | 207.1 | 214.9 | 212–228 |
| Cylinder strain energy | 575.4 | 1098.6 | 427.8 | 426.2 | 422–446 |
| Cosine band energy | 697.4 | 696.5 | 712.6 | 699.1 | 688–774 |
| Image block energy | 497.9 | 702.5 | 500.8 | 477.6 | 474–493 |
| Directed graph residual | 806.0 | 2149.6 | 814.5 | 775.4 | 770–794 |

Direct uses a key per nonzero shift. Binary decomposes shifts into signed
powers of two. Both pack in row-major order. The v0.3.0 baseline uses
`optimize_joint` from tag `6b1bf81`. The cost planner chooses a plan
for each query count. A separate compact prefix control produced the same
trees and keys as direct on all eight workloads under these budgets.

## What changes with the number of queries?

For each pair we computed $100(1-T_{cost}/T_{baseline})$. The table
reports the median within each workload, then the median across workloads.
A consistent saving requires at least seven wins in eight pairs and at
least 5% median savings on that workload. This is a descriptive rule.
The gap compares the selected time to the minimum of all four times
within each block, $100(T_{cost}/T_{min}-1)$, aggregated the same way.

| Queries | vs direct | vs binary | vs v0.3.0 | Consistent vs v0.3.0 | Gap to fastest |
| ---: | ---: | ---: | ---: | ---: | ---: |
| 1 | 14.81% | 50.16% | 9.59% | 5/8 | 1.81% |
| 2 | 11.78% | 56.15% | 8.29% | 5/8 | 0.59% |
| 4 | 6.95% | 60.00% | 5.72% | 4/8 | 0.37% |
| 8 | 3.87% | 62.49% | 1.57% | 0/8 | 0.11% |

Planning took 68.27% longer than v0.3.0 at eight queries. Setup took
29.23% less time. The paired change in per-query time was below 0.1%.
The comb filter and interpolation each lost all eight pairs against
v0.3.0 at this horizon. Their median penalties were 2.62% and 3.07%.

Only image blocks changed plan. For one query the planner chose two
keys and eleven rotations. For two or more it chose three keys and nine
rotations. In a separate exploratory check, twelve more pairs ran both
plans for eight queries with new inputs and alternating order. Two keys
won only three first responses. Their median paired first-response
penalty was 2.00%. The primary table excludes this follow-up.

## Conditions and limits

- AMD Ryzen Threadripper PRO 7955WX, Debian 13, Python 3.13.5,
  OpenFHE 1.6.1.1.24.4 and NumPy 2.5.5. Four OpenMP threads pinned to
  CPUs 0, 2, 4 and 6. BLAS used one thread. One-minute system load
  ranged from 1.16 to 4.73. Other users could affect these measurements.
- 4,096 slots, ring dimension 16,384 and 50-bit scaling. The first four
  circuits use depth 2. The last four use depth 3 and square the result
  between two linear stages. Each workload permits the larger of the
  direct and binary key sets plus 1 MiB of estimated RSS. There is no
  intermediate cap. Tight budgets remain untested in this comparison.
- The order rotated across eight blocks. Seeds and input hashes matched
  across strategies. The three fixed strategies and the compact control
  supplied prefixes of eight calls. Each cost horizon ran in its own
  process. Across 512 processes, all 3,008 outputs matched independent
  clear computations within an absolute tolerance of $10^{-5}$. The
  largest error was below $2.19 \times 10^{-11}$.
- Time includes planning, setup, packing, encryption, evaluation,
  decryption and output extraction. It excludes interpreter startup,
  prior calibration, input generation and the correctness check.
  Peak RSS covers the entire process and is compared only at eight
  queries. It includes allocations outside both modelled budgets.
- The machine profile was fixed before choosing these workloads. All
  32 total predictions fell below the fastest observation for their
  workload and horizon. Median absolute percentage error against each
  workload's median fell from 13.79% at one query to 3.87% at eight.
  Planning alone had 37.08% error at eight queries. The available
  search rates were fitted to earlier planners.
