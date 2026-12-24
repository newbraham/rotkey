# Choosing a CKKS rotation plan for eight queries

Across four cases, the median paired reduction in session time ranged
from **7.1% to 15.3%** for hoisted relative to the v0.4 cost planner with
an existing profile.
The price depended on the workload. On the turbine circuit, the hoisted plan
used two to four times as much serialized key data. On the Hubble image,
a direct plan was fastest when all eight keys fit.

[Data, profiles and reproduction scripts](assets/v0.5.0/README.md) · [Vector plots](assets/v0.5.0/plots.pdf)

## Time to process eight inputs

Each entry is the median in milliseconds over eight fresh processes.
Budgets in MiB limit estimated rotation-key memory. A dash means that the
direct plan exceeded the budget before key generation.

| Application | Budget | Joint v0.3 | Cost v0.4 | Fast | Adaptive | Hoisted | Direct with hoisting |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Hubble | 48 | 386.8 | 385.9 | 374.1 | 374.0 | 338.9 | **332.4** |
| Hubble | 18 | 860.2 | 402.2 | 375.7 | **372.5** | 376.1 | — |
| Turbine | 192 | 1,956.5 | 1,910.9 | 1,875.4 | 1,870.7 | **1,612.3** | 1,633.7 |
| Turbine | 56 | 1,894.8 | 1,896.5 | 1,874.7 | 1,871.6 | **1,664.6** | — |

![Session time for six policies](assets/v0.5.0/overview.png)

We paired runs by application, budget and block. We counted a reduction
as consistent if its median was at least 5% and the method won at least
seven of eight pairs. This is a descriptive rule. The hoisted policy won
all eight pairs against v0.4 in each row. Its median paired reductions
were 11.94%, 7.10%, 15.25% and 11.58% in table order. The paired
percentages use the times of each pair before taking the median.

**Hubble.** With 48 MiB, direct and hoisted used the same eight-key
schedule. Direct constructed the layout without a search and won seven
blocks. At 18 MiB, v0.3 needed 30 rotations per tile. The other feasible
methods needed eight. The hoisted planner issued no fast rotations under
this limit. It spent 10.8 ms planning versus 38.2 ms for v0.4. Fast,
adaptive and hoisted split the eight wins, so the small differences among
their medians provide little guidance.

**Turbine.** All policies made 23 rotations per query. With the wider
budget, the hoisted plan shared precomputation on 22 calls. It used
eight keys, compared with 15 for direct and two for cost. With 56 MiB,
it used four keys and shared precomputation on 21 calls. The tighter
limit increased its median time from 1,612 to 1,665 ms.

## Key storage and process memory

![Serialized key size for each feasible plan](assets/v0.5.0/savings.png)

On the turbine, the v0.4 planner used 16.0 MiB of serialized rotation keys
under both limits. Hoisted used 64.0 MiB and 32.0 MiB respectively. Its
median peak process RSS increased from about 181 MiB for v0.4 to 231 MiB
and 199 MiB. On Hubble with the wider budget, hoisted used 24.0 MiB of
serialized keys versus 9.0 MiB for v0.4. The tighter budget brought both to
9.0 MiB. RSS includes the interpreter, input arrays, keys and live
ciphertexts. We sampled the high-water mark before serializing keys.

## When to measure alternatives

The [adaptive planner](adaptive.md) tested independent price changes by
a factor of two. On the turbine it reported a stable plan under both
limits. That plan used two keys and was slower than hoisted. The guarantee
covers the weighted operation counts in the search. It does not establish
which evaluator runs fastest. Both Hubble decisions reached `slot_limit`.
These are four distinct decisions, two stable and two inconclusive.

We replayed [selective calibration](calibration.md) on the measured
durations. In each block we generated all candidates and kept the first
copy of each combination of layout, keys, rotation trees and evaluator.
We tried hoisted, fast, adaptive, direct, joint and cost in that order.
The replay charged planning once per method and setup plus up to eight
queries per distinct feasible candidate. Postprocessing belongs to the
last query. The winning execution is already in the sum.

| Application and budget | Full sweep | Selective sweep | Best execution after seeing all times |
| --- | ---: | ---: | ---: |
| Hubble, 48 MiB | 1,140 ms | 1,099 ms | 328 ms |
| Hubble, 18 MiB | 1,656 ms | 1,303 ms | 363 ms |
| Turbine, 192 MiB | 9,038 ms | 8,408 ms | 1,595 ms |
| Turbine, 56 MiB | 7,368 ms | 7,107 ms | 1,648 ms |

All 32 replays retained the first minimum of the same fixed durations.
The last column excludes planning and the cost of discovering the winner.
The two sweeps sum recorded work and omit the overhead of a live
calibration controller. Reordering the alternatives or timing them again
can change the savings. For a single session, choosing one feasible plan
up front took less time than either sweep in all four cases.

## Workloads and checks

- **Hubble.** We used a central 128 by 498 pixel crop from the
  [Hubble eXtreme Deep Field image in scikit-image](https://scikit-image.org/docs/stable/api/skimage.data.html#skimage.data.hubble_deep_field).
  Eight overlapping tiles of 64 by 128 pixels were smoothed with a
  separable 3 by 3 binomial kernel. We joined the valid interiors after
  decryption. The 138 local maxima above 0.16 agreed with the clear
  computation at every location. This checks the pipeline against the
  same filter in cleartext. It does not identify astronomical objects.
- **Turbine.** We fitted a quadratic regression to the
  [UCI Gas Turbine CO and NOx Emission Data Set](https://archive.ics.uci.edu/dataset/551/gas+turbine+co+and+nox+emission+data+set).
  The 2011–2014 training rows determined the normalization and output
  weights. Nine inputs and a constant feed eight fixed random projections,
  a square and two linear outputs. The 2015 holdout contains 7,384 rows.
  The last batch has 216 valid rows out of 1,024. After reversing the
  normalization the mean absolute errors for CO and NOx were 1.08 and
  11.20 in the dataset's units. These describe the regression model.

All 1,408 encrypted queries from 176 feasible sessions matched independent
NumPy references across every slot to within 1.38 × 10⁻¹⁰ before output
rescaling. The other 16 records are direct plans rejected for key memory.

## Measurement conditions

We used OpenFHE with four OpenMP threads on one AMD Threadripper PRO
7955WX. Hubble used 8,192 slots and multiplicative depth two. Turbine
used 16,384 slots and depth three. Both used twice as many ring
coefficients as slots, HEStd_128_classic, HYBRID, FLEXIBLEAUTOEXT,
a 50-bit scale and a 60-bit first modulus.

We ran the tagged v0.3.0 and v0.4.0 planners, the v0.5 planners and
a direct baseline with a workload-specific layout. Only the hoisted and
direct policies used OpenFHE fast rotations. Results compare the planner
and evaluator together. We shuffled the application and policy order,
then reversed both in the following block. The host was shared. A
one-second sample showed the four assigned CPUs idle before and after
the runs. The highest recorded one-minute load was 3.74 on 32 logical CPUs.

Session time sums planning, context and key generation, mask preparation,
packing, encryption, evaluation, decryption, extraction and final
postprocessing. It excludes interpreter startup, common workload
construction, model fitting, correctness checks and serialization. Times
for one, two and four queries are prefixes of the same eight-query plan
before final postprocessing. We did not optimize separately for each prefix.

The v0.4 circuit calibration ran seven synthetic samples at each shape,
with slot and ring sizes adapted to the application. It took 6.14 s for
Hubble and 14.28 s for the turbine. The same profile served both budgets.
Add that cost once per application when no profile exists. The
`cold_ms` column shows this alternative for a standalone session.
