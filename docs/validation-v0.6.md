# Executing CKKS rotation plans in C++ versus Python and manual code

Executing the same exported `rotkey.plan` v1 schedule directly in C++ with
`rotkey::openfhe` reduced eight-query saved-plan session time by **10.7% to 14.3%**
and first-query latency by **23.1% to 37.7%** relative to Python (`openfhe-python`)
across all eight paired `(application, budget, mode)` cases on OpenFHE 1.6.1.
Peak process resident memory dropped by **37.0% to 40.6%** on the 8,192-slot
lunar stencil (`moon`) and by **2.7% to 3.5%** on the 16,384-slot two-stage
energy regression (`energy`).

Inside C++, the effect of automatic plan selection depended on the workload.
On `energy`, `rotkey --hoisted` outperformed a tuned manual C++ baseline by
**17.3%** (wide budget, with **80.0%** smaller serialized keys and **51.5%**
lower peak RSS) and **23.8%** (tight budget, with equal key size and **11.5%**
lower peak RSS) because `rotkey` discovered a column-major wrap-around packing
that reduced rotations per query from 55 to 46.
On `moon`, automatic planning showed a speed-versus-memory tradeoff under the
wide budget (**2.7%** slower eight-query total, **14.0%** faster first query,
**65.0%** smaller keys) and a **9.3%** session-time regression under the tight
budget where a domain-specific 4-key cardinal stencil achieved more hoisted
rotations than `rotkey --hoisted`'s 3-key tree.

[Data, environment record, and reproduction scripts](assets/v0.6.0/README.md) · [Vector plots](assets/v0.6.0/plots.pdf)

## Session time for eight queries

Each value is the median over eight paired blocks in fresh processes on four
OpenMP threads. Saved-plan sessions load a pre-exported `rotkey.plan` v1 file
with no Python runtime in the C++ process. Fresh-plan totals add fresh Python
planning and JSON export (`plan_ns + export_ns`) measured per block.

| Application | Budget | Variant | Keys | Rotations (ord / hoisted) | Saved Q=1 (ms) | Saved Q=8 (ms) | Saved range (ms) | Fresh Q=8 (ms) |
| --- | --- | --- | ---: | ---: | ---: | ---: | --- | ---: |
| Lunar LoG 5x5 | 80 MiB | Manual C++ | 20 | 20 (0 / 20) | 132.3 | **558.0** | 531–595 | **558.0** |
| Lunar LoG 5x5 | 80 MiB | rotkey Py (hoisted) | 7 | 20 (2 / 18) | 186.3 | 674.3 | 667–703 | 697.6 |
| Lunar LoG 5x5 | 80 MiB | rotkey C++ (hoisted) | 7 | 20 (2 / 18) | **114.6** | 574.6 | 538–638 | 597.9 |
| Lunar LoG 5x5 | 80 MiB | rotkey Py (fast) | 4 | 20 (20 / 0) | 185.0 | 750.4 | 738–800 | 772.0 |
| Lunar LoG 5x5 | 80 MiB | rotkey C++ (fast) | 4 | 20 (20 / 0) | 119.0 | 652.1 | 629–791 | 673.6 |
| Lunar LoG 5x5 | 24 MiB | Manual C++ | 4 | 20 (7 / 13) | **111.1** | **588.5** | 568–667 | **588.5** |
| Lunar LoG 5x5 | 24 MiB | rotkey Py (hoisted) | 3 | 20 (16 / 4) | 184.5 | 728.7 | 724–737 | 751.8 |
| Lunar LoG 5x5 | 24 MiB | rotkey C++ (hoisted) | 3 | 20 (16 / 4) | 119.8 | 635.7 | 610–712 | 658.9 |
| Lunar LoG 5x5 | 24 MiB | rotkey Py (fast) | 4 | 20 (20 / 0) | 186.1 | 752.9 | 740–807 | 774.4 |
| Lunar LoG 5x5 | 24 MiB | rotkey C++ (fast) | 4 | 20 (20 / 0) | 121.8 | 667.1 | 624–758 | 688.5 |
| Energy 2-stage | 360 MiB | Manual C++ | 40 | 55 (0 / 55) | 724.6 | 3,129.7 | 3,037–3,177 | 3,129.7 |
| Energy 2-stage | 360 MiB | rotkey Py (hoisted) | 8 | 46 (0 / 46) | 669.6 | 2,966.1 | 2,895–3,136 | 3,000.6 |
| Energy 2-stage | 360 MiB | rotkey C++ (hoisted) | 8 | 46 (0 / 46) | **489.9** | **2,568.9** | 2,510–2,655 | **2,603.2** |
| Energy 2-stage | 360 MiB | rotkey Py (fast) | 1 | 46 (46 / 0) | 705.2 | 3,524.6 | 3,479–3,685 | 3,556.7 |
| Energy 2-stage | 360 MiB | rotkey C++ (fast) | 1 | 46 (46 / 0) | 533.5 | 3,136.8 | 3,079–3,242 | 3,168.6 |
| Energy 2-stage | 64 MiB | Manual C++ | 5 | 55 (23 / 32) | 596.9 | 3,499.2 | 3,324–3,733 | 3,499.2 |
| Energy 2-stage | 64 MiB | rotkey Py (hoisted) | 5 | 46 (1 / 45) | 668.9 | 2,995.4 | 2,939–3,124 | 3,029.2 |
| Energy 2-stage | 64 MiB | rotkey C++ (hoisted) | 5 | 46 (1 / 45) | **501.7** | **2,668.1** | 2,590–2,694 | **2,702.0** |
| Energy 2-stage | 64 MiB | rotkey Py (fast) | 1 | 46 (46 / 0) | 708.4 | 3,509.3 | 3,459–3,734 | 3,541.0 |
| Energy 2-stage | 64 MiB | rotkey C++ (fast) | 1 | 46 (46 / 0) | 544.3 | 3,159.3 | 3,044–3,296 | 3,191.1 |

![Eight-query saved-plan session time](assets/v0.6.0/execution.png)

## Separating execution environment from plan selection

We evaluate paired block reductions using the same descriptive rule as v0.5.0.
A reduction is consistent when the paired median is at least 5% and the
treatment wins at least 7 of 8 blocks. Positive percentages favor the first
variant named.

### Same plan in C++ versus Python

| Application | Budget | Mode | Saved Q=1 | Saved Q=8 | Fresh Q=8 | Read + masks | Enc + dec | Eval (8Q) | Peak RSS |
| --- | --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Lunar LoG | 80 MiB | hoisted | +37.7% (8/8) | +14.3% (8/8) | +13.8% (8/8) | +82.0% (8/8) | +42.0% (8/8) | −3.3% (3/8) | +37.0% (8/8) |
| Lunar LoG | 80 MiB | fast | +35.4% (8/8) | +12.9% (8/8) | +12.5% (8/8) | +82.3% (8/8) | +41.8% (8/8) | −2.9% (1/8) | +39.6% (8/8) |
| Lunar LoG | 24 MiB | hoisted | +36.1% (8/8) | +13.0% (8/8) | +12.6% (8/8) | +81.5% (8/8) | +42.6% (8/8) | −2.6% (3/8) | +40.6% (8/8) |
| Lunar LoG | 24 MiB | fast | +34.0% (8/8) | +11.4% (7/8) | +11.1% (7/8) | +81.5% (8/8) | +43.3% (8/8) | −5.3% (2/8) | +39.7% (8/8) |
| Energy | 360 MiB | hoisted | +27.7% (8/8) | +13.6% (8/8) | +13.5% (8/8) | +65.9% (8/8) | +41.1% (8/8) | +6.9% (8/8) | +3.2% (8/8) |
| Energy | 360 MiB | fast | +24.5% (8/8) | +11.0% (8/8) | +10.9% (8/8) | +64.9% (8/8) | +41.0% (8/8) | +5.3% (8/8) | +2.8% (8/8) |
| Energy | 64 MiB | hoisted | +26.0% (8/8) | +11.6% (8/8) | +11.5% (8/8) | +64.7% (8/8) | +39.8% (8/8) | +4.7% (8/8) | +3.5% (8/8) |
| Energy | 64 MiB | fast | +23.1% (8/8) | +10.7% (8/8) | +10.6% (8/8) | +65.2% (8/8) | +39.5% (8/8) | +5.7% (7/8) | +2.7% (8/8) |

**What bounds the C++ speedup.** OpenFHE's homomorphic evaluation kernels
(`eval_ns`) consume **76% to 91%** of saved-plan session time in C++. Both
runtimes execute the same OpenFHE 1.6.1 RNS and NTT code, so `eval_ns` changes
by at most 7% on 16,384-slot `energy` (where pybind11 dispatch spans 46
rotations per query) and sits within run-to-run noise on 8,192-slot `moon`.
Almost all of the C++ advantage comes from eliminating Python overhead in plan
loading and mask encoding (**64.7% to 82.3%** faster, saving 64 ms on `moon`
and 152 ms on `energy`) and in slot packing, encryption, and decryption
(**39.5% to 43.3%** faster, avoiding NumPy-to-Python-list copies across 8,192
to 16,384 slots per query).

**Fresh planning versus reusing a saved plan.** Fresh Python planning and JSON
export (`plan_ns + export_ns`) took 21–22 ms on `moon` and 30–33 ms on `energy`.
Loading and checking the saved plan in C++ (`rotkey::load` plus
`rotkey::check_workload`) took 1.5–1.6 ms on `moon` and 3.0–3.1 ms on `energy`.
Reusing a saved plan keeps the C++ process free of Python and recovers that
21–33 ms once per session.

### Automatic plan selection versus manual C++

| Application | Budget | rotkey C++ variant | Saved Q=1 | Saved Q=8 | Fresh Q=8 | Peak RSS | Serialized keys |
| --- | --- | --- | ---: | ---: | ---: | ---: | ---: |
| Lunar LoG | 80 MiB | hoisted | +14.0% (8/8) | −2.7% (1/8) | −7.0% (0/8) | +30.6% (8/8) | +65.0% (8/8) |
| Lunar LoG | 80 MiB | fast | +9.6% (6/8) | −16.5% (0/8) | −20.6% (0/8) | +38.4% (8/8) | +80.0% (8/8) |
| Lunar LoG | 24 MiB | hoisted | −3.3% (3/8) | −9.3% (1/8) | −13.3% (1/8) | +1.1% (8/8) | +25.0% (8/8) |
| Lunar LoG | 24 MiB | fast | −8.6% (2/8) | −12.0% (0/8) | −15.8% (0/8) | −3.4% (0/8) | 0.0% (0/8) |
| Energy | 360 MiB | hoisted | +31.8% (8/8) | +17.3% (8/8) | +16.2% (8/8) | +51.5% (8/8) | +80.0% (8/8) |
| Energy | 360 MiB | fast | +25.7% (8/8) | −0.8% (3/8) | −1.8% (1/8) | +61.4% (8/8) | +97.5% (8/8) |
| Energy | 64 MiB | hoisted | +15.7% (8/8) | +23.8% (8/8) | +22.8% (8/8) | +11.5% (8/8) | 0.0% (0/8) |
| Energy | 64 MiB | fast | +11.0% (7/8) | +9.8% (8/8) | +8.9% (8/8) | +22.8% (8/8) | +80.0% (8/8) |

**Energy gains.** The manual C++ baseline uses compact row-major packing
(`32 * i + f`), which produces 40 nonzero shifts in stage 1 (`−15..25`) and 15
in stage 2 (`1..15`), totaling 55 rotations and 57 mask products per query.
`rotkey` automatically selects a transposed column-major packing (`512 * f + i`)
where `512 * 32 = 16,384` equals the slot count, so shifts `+17..+25` and
`−15..−7` wrap onto the same residue classes modulo 16,384. That algebraic
collapse removes 9 rotations and 9 mask products per query (`55 → 46`) and lets
`rotkey --hoisted` share decompositions on 45–46 rotations using 5–8 keys instead
of 40. Even non-hoisted `rotkey-cpp-fast` (1 key, 8.0 MiB serialized) beats
5-key hoisted `manual-cpp` (40.0 MiB) by 9.8% under the tight budget.

**Lunar LoG tradeoff and tight-budget regression.** Under 80 MiB, `manual-cpp`
generates all 20 direct keys (60.0 MiB serialized) and executes 20 hoisted
rotations from one precomputation (`eval8 = 426.7 ms`), whereas
`rotkey-cpp-hoisted` uses 7 keys (21.0 MiB, **65.0%** smaller) with 5 shared
decompositions (`eval8 = 470.1 ms`). Key generation drops from 45.7 ms to
19.2 ms, so `rotkey-cpp-hoisted` is 14.0% faster on the first query and uses
30.6% less peak RSS, while `manual-cpp` pulls ahead by 2.7% over eight queries.
Under 24 MiB, `manual-cpp` uses the four cardinal 2D stencil steps
(`−128, −1, 1, 128`, 12.0 MiB) in a breadth-first tree that shares
decompositions on 13 of 20 rotations (`588.5 ms`). `rotkey --hoisted` chose a
3-key plan (`9.0 MiB`, 25.0% smaller) with only 2 shared parents and 4 hoisted
rotations (`635.7 ms`, **9.3% slower**). The `_branches` heuristic in
`rotkey/hoist.py` searches sequential target walks and misses symmetric 2D
cardinal trees when key capacity is tight.

## Peak memory and key storage

![Peak process resident memory](assets/v0.6.0/memory.png)

| Application | Budget | Variant | Peak RSS (MiB) | Serialized keys (MiB) | Max abs error |
| --- | --- | --- | ---: | ---: | ---: |
| Lunar LoG | 80 MiB | Manual C++ | 118.8 | 60.0 | 9.59 × 10⁻¹² |
| Lunar LoG | 80 MiB | rotkey Py (hoisted) | 130.8 | 21.0 | 1.04 × 10⁻¹¹ |
| Lunar LoG | 80 MiB | rotkey C++ (hoisted) | 82.4 | 21.0 | 9.92 × 10⁻¹² |
| Lunar LoG | 80 MiB | rotkey Py (fast) | 121.3 | 12.0 | 1.07 × 10⁻¹¹ |
| Lunar LoG | 80 MiB | rotkey C++ (fast) | 73.3 | 12.0 | 9.87 × 10⁻¹² |
| Lunar LoG | 24 MiB | Manual C++ | 70.8 | 12.0 | 1.08 × 10⁻¹¹ |
| Lunar LoG | 24 MiB | rotkey Py (hoisted) | 118.0 | 9.0 | 1.16 × 10⁻¹¹ |
| Lunar LoG | 24 MiB | rotkey C++ (hoisted) | 70.1 | 9.0 | 1.07 × 10⁻¹¹ |
| Lunar LoG | 24 MiB | rotkey Py (fast) | 121.3 | 12.0 | 9.20 × 10⁻¹² |
| Lunar LoG | 24 MiB | rotkey C++ (fast) | 73.3 | 12.0 | 1.01 × 10⁻¹¹ |
| Energy | 360 MiB | Manual C++ | 560.1 | 320.0 | 2.65 × 10⁻¹⁰ |
| Energy | 360 MiB | rotkey Py (hoisted) | 280.9 | 64.0 | 3.20 × 10⁻¹⁰ |
| Energy | 360 MiB | rotkey C++ (hoisted) | 271.9 | 64.0 | 2.70 × 10⁻¹⁰ |
| Energy | 360 MiB | rotkey Py (fast) | 222.3 | 8.0 | 2.69 × 10⁻¹⁰ |
| Energy | 360 MiB | rotkey C++ (fast) | 216.2 | 8.0 | 3.40 × 10⁻¹⁰ |
| Energy | 64 MiB | Manual C++ | 280.0 | 40.0 | 2.69 × 10⁻¹⁰ |
| Energy | 64 MiB | rotkey Py (hoisted) | 256.9 | 40.0 | 2.89 × 10⁻¹⁰ |
| Energy | 64 MiB | rotkey C++ (hoisted) | 247.8 | 40.0 | 2.88 × 10⁻¹⁰ |
| Energy | 64 MiB | rotkey Py (fast) | 222.2 | 8.0 | 2.58 × 10⁻¹⁰ |
| Energy | 64 MiB | rotkey C++ (fast) | 216.3 | 8.0 | 2.85 × 10⁻¹⁰ |

Peak RSS is the median `ru_maxrss` sampled before key serialization. On `moon`,
removing the Python interpreter saves ~47 MiB regardless of plan; on `energy`,
the 16,384-slot CKKS structures dominate memory, so key-set reduction accounts
for almost the entire 288 MiB saving between `manual-cpp` (560.1 MiB) and
`rotkey-cpp-hoisted` (271.9 MiB).

## Workloads, verification, and conditions

- **Lunar LoG 5x5 (`moon`).** A central 484 × 128 strip from the 512 × 512
  [scikit-image `moon.png` (`v0.21.0`)](https://github.com/scikit-image/scikit-image/blob/v0.21.0/skimage/data/moon.png),
  split into eight overlapping 64 × 128 tiles (`step = 60`, valid interior
  60 × 124). Each tile applies a zero-mean L1-normalized 21-point circular 5×5
  Laplacian-of-Gaussian (`sigma = 1.0`, `dr^2 + dc^2 <= 5`, 20 nonzero shifts)
  at 8,192 slots and multiplicative depth 2. Every run reproduced all 130 local
  extrema above `0.02` identically to the cleartext NumPy reference.
- **Appliances Energy 2-stage (`energy`).** The 19,735-row
  [UCI Appliances Energy Prediction dataset (#374)](https://archive.ics.uci.edu/dataset/374/appliances+energy+prediction),
  using the 25 physical room and weather sensors plus a constant bias (`lights`,
  `T1..T9`, `RH_1..RH_9`, `T_out`, `Press_mm_hg`, `RH_out`, `Windspeed`,
  `Visibility`, `Tdewpoint`; dropping `date`, `rv1`, `rv2`). The first 15,639
  rows fit standardization, top-16 PCA directions (`w1`, biased by `+2.0`), and
  ridge regression (`w2`, `lambda = 1`) on `log1p(Appliances)`. The last 4,096
  rows form eight full 512-record batches packed into 16,384 slots (`512 × 32`)
  at depth 3 (`EvalSquare` between stages). Every encrypted run matched the
  cleartext holdout errors (`log-MAE = 0.3860` versus `0.4041` constant
  baseline; `44.22 Wh` versus `44.52 Wh`) to within `10⁻⁸`.
- **Precision and count checks.** All 160 sessions (1,280 encrypted queries)
  passed without error. Every slot across all 1,280 queries agreed with
  cleartext NumPy references within `1.16 × 10⁻¹¹` (`moon`) and
  `3.40 × 10⁻¹⁰` (`energy`). Every `rotkey-cpp` and `rotkey-py` pair verified
  identical `plan_hash`, key counts, rotation counts, and hoisting branch counts.
- **Hardware and runtime.** AMD Ryzen Threadripper PRO 7955WX (32 logical CPUs,
  pinned to four idle CPUs `18,22,24,28` via `taskset`), Debian 13.8, Linux
  6.12.122, GCC 14.2.0 (`-O3 -Wall -Wextra -Wpedantic -Werror -fopenmp`),
  OpenFHE 1.6.1 C++, Python 3.13.5, `openfhe-python` 1.6.1.0, NumPy 2.5.5,
  four OpenMP threads and one BLAS thread, `HEStd_128_classic`, `HYBRID`,
  `FLEXIBLEAUTOEXT`, 50-bit scale, 60-bit first modulus, and ring dimension
  `2 × slots`. Each block shuffled case and variant order and reversed both in
  odd blocks. The host was shared; one-minute load ranged from `4.19` to `6.03`
  across the 32 logical CPUs during measurement.
