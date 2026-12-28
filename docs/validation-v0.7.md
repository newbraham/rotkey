# Native planner speedup and cross-backend execution in rotkey v0.7.0

The optional C++17 planner kernels (`rotkey::planner`) cut planning wall time
by **6.25x to 8.74x** on `joint`, **4.27x to 5.55x** on `cost`, and
**1.77x to 3.99x** on `optimize` across eight alternating blocks, with
byte-identical serialized plans and identical `PlanningWork` counters on all
368 runs.

Across OpenFHE 1.6.1, Microsoft SEAL 4.7.3, and Lattigo v6.3.0, executing the
same `rotkey.plan` v1 JSON files on a single CPU thread reproduced every
cleartext reference well below `1e-5` (`<= 1.77e-8` on `energy`,
`<= 5.33e-10` on `moon`). Hoisted plans reduced eight-query session time
inside every backend, with the largest gains on `energy` under the wide budget
(**20.7%** on OpenFHE, **26.6%** on SEAL, and **43.3%** on Lattigo).

[Data, environment record, and reproduction scripts](assets/v0.7.0/README.md) · [Vector plots](assets/v0.7.0/plots.pdf)

## Native C++17 planner versus pure Python

Each of the 23 planner cases ran in eight alternating blocks (`python` first
in even blocks, `native` first in odd blocks; 368 fresh-process runs total).
Every `(block, workload, mode)` pair matched on `plan_sha256` and every
`PlanningWork` field.

| Workload | Mode | Slots | Stages | Targets | Keys | Pure Python (ms) | Native C++17 (ms) | Speedup (range) | Reduction |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| `irregular_multistage_16k` | `joint` | 16,384 | 2 | 64 | 6 | 775.3 | **91.2** | **8.50x** (8.23x to 8.69x) | 88.2% |
| `wide_irregular_65k` | `joint` | 65,536 | 1 | 48 | 6 | 518.0 | **58.8** | **8.74x** (8.21x to 9.03x) | 88.6% |
| `irregular_offsets_32k` | `joint` | 32,768 | 1 | 64 | 8 | 423.7 | **51.5** | **8.23x** (8.02x to 8.34x) | 87.8% |
| `sparse_matrix_8k` | `joint` | 8,192 | 1 | 48 | 6 | 215.9 | **33.9** | **6.25x** (6.19x to 6.51x) | 84.0% |
| `irregular_multistage_16k` | `cost` | 16,384 | 2 | 64 | 6 | 176.9 | **40.8** | **4.32x** (4.00x to 4.41x) | 76.8% |
| `sparse_matrix_8k` | `cost` | 8,192 | 1 | 48 | 6 | 115.4 | **26.9** | **4.27x** (4.20x to 4.41x) | 76.6% |
| `stencil_2d_16k` | `cost` | 16,384 | 1 | 36 | 5 | 72.4 | **13.0** | **5.55x** (5.50x to 5.72x) | 82.0% |
| `stencil_2d_16k` | `joint` | 16,384 | 1 | 36 | 4 | 71.1 | **10.3** | **6.90x** (5.60x to 7.21x) | 85.5% |
| `wide_irregular_65k` | `optimize` | 65,536 | 1 | 48 | 6 | 70.9 | **24.3** | **2.91x** (2.76x to 3.01x) | 65.6% |
| `irregular_offsets_32k` | `optimize` | 32,768 | 1 | 64 | 8 | 47.0 | **26.5** | **1.77x** (1.73x to 1.83x) | 43.6% |
| `sparse_matrix_8k` | `optimize` | 8,192 | 1 | 48 | 6 | 14.1 | **7.6** | **1.86x** (1.80x to 1.91x) | 46.1% |
| `stencil_2d_16k` | `optimize` | 16,384 | 1 | 36 | 5 | 9.0 | **2.3** | **3.99x** (3.80x to 4.18x) | 74.9% |

![Native C++17 planner speedup](assets/v0.7.0/planner.png)

Non-search modes (`fast`, `hoisted`, `adaptive`) spent nearly all time in
Python orchestration rather than `_connect` or `_shortest`, so they stayed
between 0.89x and 1.07x (1.7 ms to 9.9 ms total). The full 23-case table is
in [planner_summary.csv](assets/v0.7.0/planner_summary.csv).

## Cross-backend single-thread session time

Each `(application, budget, backend, mode)` case ran in eight paired blocks
using fresh processes pinned to a single logical CPU (`OMP_NUM_THREADS=1`,
`OPENBLAS_NUM_THREADS=1`, `OMP_THREAD_LIMIT=1`, `GOMAXPROCS=1`). All three
backends consumed identical pre-exported `rotkey.plan` v1 JSON files verified
by `plan_hash`, slot count, key count, and rotation count.

| Application | Budget | Mode | Keys | Rotations | OpenFHE Q=8 (ms) | SEAL Q=8 (ms) | Lattigo Q=8 (ms) | Max error (O / S / L) |
| --- | --- | --- | ---: | ---: | ---: | ---: | ---: | --- |
| Lunar LoG 5x5 | 80 MiB | hoisted | 7 | 20 | 1,145.4 | **491.4** | 644.3 | 1.0e-11 / 1.6e-10 / 1.1e-11 |
| Lunar LoG 5x5 | 80 MiB | fast | 4 | 20 | 1,351.2 | **557.3** | 900.5 | 9.9e-12 / 4.2e-10 / 1.9e-11 |
| Lunar LoG 5x5 | 24 MiB | hoisted | 3 | 20 | 1,306.9 | **541.0** | 844.9 | 9.6e-12 / 5.3e-10 / 1.7e-11 |
| Lunar LoG 5x5 | 24 MiB | fast | 4 | 20 | 1,354.8 | **556.4** | 895.8 | 1.2e-11 / 3.9e-10 / 1.7e-11 |
| Energy 2-stage | 360 MiB | hoisted | 8 | 46 | 5,687.5 | **2,178.2** | 2,688.8 | 2.7e-10 / 1.3e-8 / 9.0e-10 |
| Energy 2-stage | 360 MiB | fast | 1 | 46 | 7,178.2 | **2,972.0** | 4,734.9 | 2.7e-10 / 1.8e-8 / 9.8e-10 |
| Energy 2-stage | 64 MiB | hoisted | 5 | 46 | 5,809.6 | **2,263.5** | 2,824.1 | 2.5e-10 / 1.7e-8 / 5.9e-10 |
| Energy 2-stage | 64 MiB | fast | 1 | 46 | 7,207.9 | **2,975.1** | 4,731.8 | 3.4e-10 / 1.4e-8 / 1.0e-9 |

![Eight-query saved-plan session time across backends](assets/v0.7.0/backends.png)

## Hoisted versus fast inside each backend

Positive percentages favor `hoisted` over `fast` in paired blocks (8/8 means
`hoisted` won every block).

| Application | Budget | Backend | Q=8 total | Eval (8Q) | Q=1 | Peak RSS | Serialized keys |
| --- | --- | --- | ---: | ---: | ---: | ---: | ---: |
| Lunar LoG 5x5 | 80 MiB | OpenFHE | +15.2% (8/8) | +19.4% (8/8) | +1.6% (8/8) | -16.6% (0/8) | -75.0% (0/8) |
| Lunar LoG 5x5 | 80 MiB | SEAL | +12.1% (8/8) | +19.4% (8/8) | -7.4% (0/8) | -26.2% (0/8) | -74.2% (0/8) |
| Lunar LoG 5x5 | 80 MiB | Lattigo | +28.7% (8/8) | +37.9% (8/8) | +8.0% (8/8) | -25.8% (0/8) | -75.0% (0/8) |
| Lunar LoG 5x5 | 24 MiB | OpenFHE | +3.6% (8/8) | +3.4% (8/8) | +4.9% (8/8) | +3.8% (8/8) | +25.0% (8/8) |
| Lunar LoG 5x5 | 24 MiB | SEAL | +2.8% (8/8) | +1.9% (8/8) | +5.8% (8/8) | +4.3% (6/8) | +24.7% (8/8) |
| Lunar LoG 5x5 | 24 MiB | Lattigo | +5.7% (8/8) | +6.1% (8/8) | +7.9% (8/8) | +0.2% (4/8) | +25.0% (8/8) |
| Energy 2-stage | 360 MiB | OpenFHE | +20.7% (8/8) | +24.1% (8/8) | +4.6% (8/8) | -39.5% (0/8) | -699.9% (0/8) |
| Energy 2-stage | 360 MiB | SEAL | +26.6% (8/8) | +34.6% (8/8) | -6.8% (0/8) | -61.0% (0/8) | -682.9% (0/8) |
| Energy 2-stage | 360 MiB | Lattigo | +43.3% (8/8) | +51.0% (8/8) | +13.3% (8/8) | -65.4% (0/8) | -700.0% (0/8) |
| Energy 2-stage | 64 MiB | OpenFHE | +19.2% (8/8) | +21.5% (8/8) | +8.6% (8/8) | -22.4% (0/8) | -399.9% (0/8) |
| Energy 2-stage | 64 MiB | SEAL | +24.0% (8/8) | +29.4% (8/8) | +2.3% (7/8) | -33.2% (0/8) | -390.2% (0/8) |
| Energy 2-stage | 64 MiB | Lattigo | +40.3% (8/8) | +46.0% (8/8) | +19.9% (8/8) | -35.5% (0/8) | -400.0% (0/8) |

The hoisted decomposition sharing benefit appears consistently across all
three backends. On `energy` under the wide budget, `hoisted` uses 8 keys
instead of 1 to amortize key-switching decompositions across 46 rotations per
query, winning all 8/8 blocks on every library. Under the tight `moon` budget,
`hoisted` uses fewer keys than `fast` (3 versus 4), so it saves ~25% in
serialized key size while still beating `fast` by 2.8% to 5.7% in session time.

On first-query latency (`Q=1`) under wide budgets, SEAL showed a small setup
penalty for `hoisted` (-7.4% on `moon`, -6.8% on `energy`) because key
generation takes a larger fraction of `Q=1` when evaluation itself is fast.
Over eight queries, shared decompositions pay that setup cost back and pull
ahead by 12.1% to 26.6%.

## Peak memory and serialized keys

![Peak process resident memory across backends](assets/v0.7.0/memory.png)

| Application | Budget | Mode | OpenFHE RSS / Keys (MiB) | SEAL RSS / Keys (MiB) | Lattigo RSS / Keys (MiB) |
| --- | --- | --- | ---: | ---: | ---: |
| Lunar LoG 5x5 | 80 MiB | hoisted | **63.3** / 21.0 | 74.2 / 21.1 | 117.6 / 21.0 |
| Lunar LoG 5x5 | 80 MiB | fast | **54.2** / 12.0 | 59.6 / 12.1 | 95.4 / 12.0 |
| Lunar LoG 5x5 | 24 MiB | hoisted | **52.2** / 9.0 | 57.9 / 9.1 | 92.1 / 9.0 |
| Lunar LoG 5x5 | 24 MiB | fast | **54.2** / 12.0 | 60.0 / 12.1 | 91.3 / 12.0 |
| Energy 2-stage | 360 MiB | hoisted | **197.7** / 64.0 | 254.8 / 80.3 | 359.6 / 80.0 |
| Energy 2-stage | 360 MiB | fast | **141.7** / 8.0 | 159.2 / 10.3 | 219.8 / 10.0 |
| Energy 2-stage | 64 MiB | hoisted | **173.4** / 40.0 | 210.5 / 50.3 | 302.8 / 50.0 |
| Energy 2-stage | 64 MiB | fast | **141.7** / 8.0 | 157.1 / 10.3 | 220.5 / 10.0 |

Across the same saved plans, SEAL ran 57.0% to 61.6% faster than OpenFHE in
eight-query session time (eval time 60.3% to 65.7% lower) and Lattigo ran
33.3% to 52.7% faster than OpenFHE (eval time 35.9% to 58.6% lower). OpenFHE
kept the smallest peak RSS on all eight cases (`52.2 to 197.7 MiB`), while
Lattigo's Go runtime and garbage-collected buffers produced higher peak RSS
(`91.3 to 359.6 MiB`).

## CKKS parameter alignment and experimental conditions

- **Shared settings.** All three backends executed single-threaded on one
  pinned CPU core (`taskset -c 18`) with `N = 2 * slots` (`16,384` for `moon`,
  `32,768` for `energy`), 60-bit first modulus, and 50-bit scaling primes.
- **Parameter differences.** OpenFHE 1.6.1 used `HYBRID` multi-digit key
  switching and `FLEXIBLEAUTOEXT` (`ScalingModSize = 50`, `FirstModSize = 60`,
  `HEStd_128_classic`), which allows smaller `energy` rotation keys (`64.0 MiB`
  for 8 keys versus `80.3 MiB` in SEAL and `80.0 MiB` in Lattigo). SEAL 4.7.3
  used fixed `scale = 2^50` with modulus chain `{60, 50, 50, 60}` (`moon`) and
  `{60, 50, 50, 50, 60}` (`energy`), where the last `60`-bit prime is the
  special prime `P`. Lattigo v6.3.0 used `LogDefaultScale = 50` with
  `LogQ = {60, 50, 50}` (`moon`, `LogN = 14`) and `LogQ = {60, 50, 50, 50}`
  (`energy`, `LogN = 15`), plus a separate special prime `LogP = {61}`.
  Because OpenFHE, SEAL, and Lattigo differ in key-switching technique and
  runtime design, absolute cross-backend numbers reflect both backend kernels
  and those library-native parameter choices.
- **Workloads and checks.** `moon` and `energy` match the datasets and
  cleartext NumPy references documented in [validation-v0.6.md](validation-v0.6.md).
  All 192 sessions (1,536 encrypted queries) passed with `total_ns` equal to
  the sum of individual phase timers, identical `plan_hash` across all three
  backends, and maximum absolute error well below `1e-5`.
- **Host and software.** AMD Ryzen Threadripper PRO 7955WX (16 cores, 32
  logical CPUs), Debian GNU/Linux 13, Linux 6.12.122, GCC 14.2.0, CMake
  3.31.6, Go 1.26.12, Python 3.13.5, NumPy 2.5.5. One-minute load average
  ranged from `1.53` to `2.08` across 32 logical CPUs during measurement.
