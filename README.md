# rotkey

[![DOI: 10.5281/zenodo.25599335](https://zenodo.org/badge/DOI/10.5281/zenodo.25599335.svg)](https://doi.org/10.5281/zenodo.25599335)

Plan CKKS slot rotations before generating evaluation keys. Give rotkey a
list of shifts and compare the number of distinct keys with the number of
rotation calls. It works offline with Python 3.10 or newer.

## Try a plan

From a checkout, run `python -m pip install .` in a virtual environment.
You can also run `python -m rotkey` from the repository root without installing.

```sh
rotkey --slots 16 1 2 3 -1 3 16
rotkey --slots 16 --radix 2 1 2 3 -1 3 16
```

The direct plan uses four keys and five calls. The binary plan uses three
keys and seven calls. It replaces each rotation by 3 with rotations by 1
and 2. A shift of 16 is the identity and needs no key.

Add `--json` for machine-readable output. Each entry in `paths` corresponds
to the entry at the same position in `offsets`, including repeated requests.
Use `keys` for the set of logical shifts to generate in your backend.

## Choose keys under a memory budget

Use `rotkey optimize` when you know the shifts and how often you need them.
Give each shift an `offset` and a positive integer `frequency` in a
[JSON array](examples/rotations.json).

```sh
rotkey optimize --slots 16 --threads 1 --memory-budget 11MiB --workload examples/rotations.json
```

With 11 MiB available, rotkey keeps keys for `-1`, `1`, and `3`. It handles
the less frequent shift by `2` with two calls, first `3` and then `-1`.

| Plan | Keys | Estimated RSS growth | Weighted rotation calls |
| --- | ---: | ---: | ---: |
| Direct | 4 | 14 MiB | 51 |
| Base 2 | 3 | 11 MiB | 92 |
| Optimized | 3 | 11 MiB | 54 |

The CLI accepts whole bytes or an integer with `B`, `KiB`, `MiB`, or `GiB`.
Add `--json` to inspect the plan and search method. In Python, pass the
budget in bytes. If you omit `frequencies`, each request counts once.

```python
from rotkey import optimize

result = optimize(
    16, [1, 2, 3, -1, 19, 16],
    frequencies=[5, 3, 40, 2, 1, 8],
    memory_budget=11 * 1024**2,
    threads=1,
)
if result.feasible:
    print(result.plan.keys, result.plan.paths)
    print(result.weighted_operations, result.margin_bytes)
else:
    print(result.estimate.rss_bytes, result.shortfall_bytes)
```

Both optimizers accept the [CKKS settings](#estimate-rotation-key-memory-without-openfhe)
below. The budget covers the estimated increase in resident memory (RSS)
after generating the rotation keys in one batch. Leave room for estimation
error, context setup, temporary allocations, ciphertexts, and masks.

See [how rotkey counts calls and selects keys](docs/optimization.md#weighted-rotation-calls)
for the search limits and examples with convolutions and matrices.

## Plan packing and shared rotations together

Use `rotkey joint` when you know which inputs contribute to each output.
In the [example workload](examples/joint.json), `shape` gives the rows
and columns. Each stage lists `[destination, source]` pairs for one input
ciphertext. Number the elements in row-major order, starting at zero.

```sh
rotkey joint --slots 8 --threads 1 --memory-budget 8MiB --workload examples/joint.json --json
```

The planner starts the two rows at slots 0 and 4. One rotation by 4 slots
handles all four transfers. Both rows use the same key.

```python
from rotkey.joint import optimize_joint

edges = [(0, 3), (3, 0), (1, 4), (4, 1)]
joint = optimize_joint(8, (2, 3), [edges], memory_budget=8 * 1024**2, threads=1)
assert joint.layout == (0, 1, 2, 4, 5, 6)
assert joint.operations == 1
assert joint.keys == (4,)
```

Pack element `i` into `joint.layout[i]` before encryption. Each stage can
reuse intermediate rotations of its own input. All stages share the layout
and keys. See [shared rotations and masks](docs/optimization.md#shared-rotations-and-masks)
for the cost model and a complete OpenFHE example.

Use [`estimate_memory(joint)`](docs/memory.md) to estimate the peak
coefficient storage of live ciphertexts in that evaluator. The
rotation-key budget stays separate.

To export the selected rotations, replace `--json` with
[`--plan-json`](docs/plan-json.md). The same versioned format works with
`joint`, `precision`, `adaptive`, and `certify`. Keep `--json` for the full report.
The installable [C++17 library](docs/cpp.md) (`rotkey::plan`) validates the
plan against your input pairs and provides `pack`, `unpack`, and `stage_masks`
without OpenFHE. The optional
[OpenFHE executor](docs/cpp.md#execute-a-stage-with-openfhe) (`rotkey::openfhe`)
and [Microsoft SEAL executor](docs/cpp.md#execute-a-stage-with-microsoft-seal)
(`rotkey::seal`) stream rotations and linear stages without starting Python,
sharing one decomposition per multi-child parent when `--hoisted` is enabled.
The Go module [go/rotkey](go/rotkey) runs the same plans on Lattigo v6. See
[docs/backends.md](docs/backends.md) to compare all three backends and
[cpp/examples/linear_stage](cpp/examples/linear_stage) for a standalone CMake
consumer that uses `find_package(rotkey CONFIG REQUIRED)`.

## Choose a plan for repeated queries

Use [`rotkey joint --fast`](docs/optimization.md#planning-without-a-timing-profile)
to count keys once and rotations and masks per query. It returns the same
plan format as `joint`. This heuristic can miss cheaper plans, especially
when the offsets are irregular.

```sh
rotkey joint --fast --slots 8 --threads 1 --memory-budget 8MiB \
  --queries 4 --workload examples/joint.json --json
```

Use [`rotkey precision`](docs/precision.md) to select `scale_bits`, layout,
keys, rotation trees, and hoisting under memory and predicted CKKS error
bounds while keeping the `rotkey.plan` v1 export format.

```sh
rotkey precision --slots 8 --threads 1 --memory-budget 64MiB \
  --max-error 1e-6 --workload examples/cost.json --json
```

Use [`rotkey joint --hoisted`](docs/hoisting.md) if your backend can share
a decomposition across rotations of one ciphertext. Set `--queries` to
the number of batches that reuse the keys. The planner compares chains,
branching trees and direct rotations in relative cost units.

With a [timing profile](docs/timing.md), rotkey can choose a plan for the
number of queries that share one setup. It charges for planning, generating
keys, preparing masks and running the queries.

```sh
rotkey joint --slots 8 --workload examples/cost.json --memory-budget 48MiB \
  --profile examples/time-profile.json --queries 4 --intermediate-budget 16MiB --json
```

The [illustrative profile](examples/time-profile.json) makes one key cheaper
for a single query. A second key saves one rotation per query and pays for
itself on the fourth. See [the cost planner](docs/cost.md) for the Python
API, memory limits and alternative plans. Calibrate on your target machine
before using the predicted times.

Use [`rotkey adaptive`](docs/adaptive.md) to check whether a plan stays
optimal as relative prices change. It returns a plan even if the search
limit leaves the decision open. In the example below, a factor of 2 allows
each price to vary independently between half and twice its initial value.

```sh
rotkey adaptive --slots 8 --threads 1 --memory-budget 48MiB \
  --workload examples/cost.json --queries 4 --factor 2 --json
```

When you have several feasible plans, [calibrate them selectively](docs/calibration.md)
with `rotkey.calibration.calibrate`. It stops measuring a plan once its
partial time reaches the best complete time seen so far.

For 2, 4, 8 or 16 slots, [certify a rotation plan](docs/certified.md) without a
timing profile using `rotkey certify` or `rotkey.certified.certify`. Both return
an exact frontier of operation counts for the layouts considered and a range of
relative prices over which the selected plan stays optimal.

[Compare the planners on two OpenFHE applications](docs/validation-v0.5.md).
The measurements include time to the first result, eight-query session
time, serialized key size and peak process memory under two key budgets.

[Compare manual C++, Python, and native C++ execution on two additional OpenFHE applications](docs/validation-v0.6.md).
The experiment separates executing the same `rotkey.plan` v1 schedule in C++
versus Python from automatic plan selection inside C++, including regressions.

[Benchmark the native C++17 planner and cross-backend execution](docs/validation-v0.7.md).
The measurements compare pure Python against `rotkey::planner` across 23 cases
and run identical saved plans single-threaded on OpenFHE 1.6.1, Microsoft SEAL
4.7.3, and Lattigo v6.3.0.

## Estimate rotation-key memory without OpenFHE

```sh
rotkey --slots 16 --analytical --threads 4 --json 1 2 3 -1 3 16
```

```python
from rotkey import estimate_ckks, plan

estimate = estimate_ckks(plan(16, [1, 2, 3, -1, 3, 16]), threads=4)
print(estimate.coefficient_bytes, estimate.rss_bytes)
```

`--analytical` uses the default 64-bit CKKS profile in OpenFHE 1.6.1
with HYBRID key switching and FLEXIBLEAUTOEXT scaling. It computes the
estimates with Python's standard library. Use one of
`--analytical` or `--openfhe`. Both accept `--depth`, `--scale-bits`,
`--ring-dimension`, and `--threads`. The analytical profile accepts
14 to 59 scaling bits and limits the modulus bound to 3523 bits.
If half the automatic ring dimension is smaller than the slot count,
set `--ring-dimension` to a power of two between twice the slot count
and `2**30`. OpenFHE may reject a configuration that the model can size,
especially at low scales. Verify security parameters with your actual
CKKS context.

JSON reports the CKKS parameters under `memory.parameters` and the two
estimates under `memory`.

- `coefficient_bytes` approximates storage from the raw coefficients of
  two polynomials per HYBRID digit, each with `q_limbs + p_limbs` limbs and
  eight bytes per coefficient. It omits headers and other serialization
  overhead. The calibrated backend reports binary `serialized_bytes`.
  Rotkey reconstructs the first digit using OpenFHE's prime selection
  rules when the nominal digit size plus the four-bit margin is a multiple
  of 60 or the digit contains more than one scaling prime. Small differences
  between nominal sizes and actual primes can accumulate across a digit and
  change `p_limbs`. The estimate can differ from OpenFHE when another digit
  has a larger modulus product. The prime search costs extra time on the
  first call, and the model caches up to 64 results per process.
- `rss_bytes` estimates the change in resident memory across one call to
  generate rotation keys. An empty batch adds zero bytes. The model adds
  a permuted secret in Q, an extension and an error in QP, and three
  scratch limbs per concurrent key. It budgets one 32-bit permutation
  map per additional key worker. When the batch contains a single key,
  each additional concurrent digit needs an error polynomial in QP and
  two scratch limbs. The model assumes static scheduling and estimates
  how many pages the active workers reuse from the `a * s` temporary
  in `KeyGen`.
  Empirical allowances from OpenFHE 1.6.1 on Linux x86-64 with glibc add
  128 KiB per batch and 20 KiB per additional key or digit worker. The model
  adds 16 KiB for each extension worker beyond the number of Q limbs.
  Actual RSS growth can exceed the estimate and depends on the build and
  allocator. Measure peak memory separately.

The model follows the OpenFHE 1.6.1
[HYBRID key layout](https://github.com/openfheorg/openfhe-development/blob/v1.6.1/src/pke/lib/keyswitch/keyswitch-hybrid.cpp),
[key generation](https://github.com/openfheorg/openfhe-development/blob/v1.6.1/src/pke/lib/schemebase/base-pke.cpp#L45-L95),
[rotation-key generation](https://github.com/openfheorg/openfhe-development/blob/v1.6.1/src/pke/lib/schemebase/base-leveledshe.cpp#L336-L378),
[RNS precomputation](https://github.com/openfheorg/openfhe-development/blob/v1.6.1/src/pke/lib/schemerns/rns-cryptoparameters.cpp),
[CKKS prime selection](https://github.com/openfheorg/openfhe-development/blob/v1.6.1/src/pke/lib/scheme/ckksrns/ckksrns-parametergeneration.cpp#L422-L535),
[default digit schedule](https://github.com/openfheorg/openfhe-development/blob/v1.6.1/src/pke/include/scheme/scheme-utils.h),
and [ring dimension table](https://github.com/openfheorg/openfhe-development/blob/v1.6.1/src/core/lib/lattice/stdlatticeparms.cpp).
The 64-bit Miller-Rabin test uses the first twelve prime bases
as established by [Sorenson and Webster](https://arxiv.org/abs/1509.00864).

## Estimate rotation-key memory with OpenFHE

Install compatible OpenFHE Python bindings in the same virtual environment
as rotkey. For example, the following uses the OpenFHE wheel for CPython
3.13 on Ubuntu 24.04 x86-64. For other Python versions and platforms, see
the [OpenFHE Python package](https://pypi.org/project/openfhe/) for available
wheels. The planner works without OpenFHE.

```sh
python3.13 -m venv .venv
source .venv/bin/activate
python -m pip install . openfhe==1.6.1.1.24.4
rotkey --slots 16 --openfhe --threads 4 --radix 2 --json 1 2 3 -1 3 16
```

Use `--depth`, `--scale-bits`, and `--ring-dimension` to match your CKKS
parameters. The defaults are multiplicative depth 2, a 50-bit scaling
modulus, and an OpenFHE-selected ring dimension under its default security
settings. The ring dimension must support at least twice the slot count.
The CLI shows the actual ring dimension. JSON includes it and the other
parameters under `memory.parameters`, with `serialized_bytes` and
`rss_bytes` under `memory`.

```python
from rotkey import calibrate_openfhe, plan

offsets = [1, 2, 3, -1, 3, 16]
calibration = calibrate_openfhe(16, threads=4)
for radix in (None, 2):
    estimate = calibration.estimate(plan(16, offsets, radix=radix))
    print(radix, estimate.serialized_bytes, estimate.rss_bytes)
```

Set `--threads` or `threads=` to match the OpenMP thread count in your
application. The option changes only the calibration processes. By default,
rotkey uses the first value of `OMP_NUM_THREADS`, then falls back to CPU
affinity or the CPU count. The reported `threads` value respects
`OMP_THREAD_LIMIT`. It estimates how many threads OpenFHE can use.

Rotkey assumes one `EvalRotateKeyGen` call for all distinct keys. Each
sample runs in a fresh process with an ephemeral key pair. The processes
run one at a time. Rotkey serializes the one-key and two-key batches in
binary format for a single key tag. It adds the size difference for each
extra key. Two slots need only the first sample. Identity rotations need
no keys and add zero bytes.

On Linux, rotkey measures the change in resident memory (RSS) across the
key generation call. Parallel workers can use extra memory, so rotkey also
samples batches of `threads` and `threads + 4` keys for 2 to 16 threads.
It skips duplicate sizes and caps each batch at `slots - 1` keys. Four
threads and 16 slots cost four processes with 1, 2, 4, and 8 keys.

The RSS estimate interpolates linearly between samples in
`calibration.rss_samples`. For larger batches, rotkey extends the last
segment only if both samples cover at least one key per thread. Above 16
threads, rotkey samples up to 16 keys and reports RSS as unavailable for
larger batches. Unavailable estimates appear as `None` in Python or `null`
in JSON. RSS depends on the allocator and OpenFHE build. It excludes
context setup and does not measure peak memory.

On Linux, compare estimates with measurements for all 16 shifts on an
encrypted 16-slot vector. Run each plan in a fresh process with the same
thread count.

```sh
export OMP_NUM_THREADS=1 OPENBLAS_NUM_THREADS=1
python examples/measure_openfhe.py
python examples/measure_openfhe.py --radix 2
```

The example checks the generated key indices, decrypts each rotation and
compares it with the expected shift. It times key generation and rotation
calls separately. The process peak through key generation includes imports
and context setup. The RSS delta covers only rotation-key generation.

## Compare rotation keys for matrix multiplication

Jiang et al. pack a square matrix of side `d` into `d²` slots in row-major
order. Their diagonal decomposition uses shifts of `k`, `k - d` and `d * k`
for `1 <= k < d`. See [*Secure Outsourced Matrix Computation and Application
to Neural Networks*](https://doi.org/10.1145/3243734.3243837) (ACM CCS 2018),
especially [Sections 3.2 and 3.3.1](https://eprint.iacr.org/2018/1041.pdf#page=7).

For a 128 × 128 matrix, the three families give 381 distinct nonzero shifts.
To compare key sets, request each shift once.

```python
from rotkey import plan

d = 128
offsets = [shift for k in range(1, d) for shift in (k, k - d, d * k)]
for base in (None, 2, 4, 8, 16):
    result = plan(d * d, offsets, radix=base)
    print(base, len(result.keys), result.operations)
```

| Plan | Distinct keys | Rotation calls |
| --- | ---: | ---: |
| Direct | 381 | 381 |
| Base 2 | 27 | 1,281 |
| Base 4 | 37 | 1,025 |
| Base 8 | 53 | 849 |
| Base 16 | 79 | 713 |

To estimate memory for the same shifts, reuse one calibration. These
16,384 slots require a ring dimension of at least 32,768.

```python
from rotkey import calibrate_openfhe

calibration = calibrate_openfhe(d * d, ring_dimension=32768)
for base in (None, 2, 4, 8, 16):
    result = plan(d * d, offsets, radix=base)
    print(base, calibration.estimate(result))
```

The table counts each shift once. A full matrix product can use the same
shift on multiple ciphertexts. The rotation period also matters.
For example, a shift of 16,256 wraps to -128 in 16,384 slots but stays
positive in 32,768 slots.

## How to read the counts

- `slots` is the cyclic rotation period, a power of two at least 2. Supply
  the period of the packed vector, even if some slots hold zero.
- `offsets` is a nonempty iterable of signed integers. Shifts wrap modulo
  `slots`. A half-turn always uses the positive shift.
- By default, each distinct nonzero normalized shift gets a key. With an
  integer `radix` of at least 2, rotkey decomposes the magnitude into
  nonzero digit contributions, lowest place first, and restores the sign.
  For example, in 32 slots, a shift of -11 in base 4 uses -3 and -8.
- Each step costs one rotation. Keys are reusable across requests. The
  `plan` and `optimize` APIs count each request independently. The joint
  planner shares work within each input stage. The sign convention follows
  the input shifts.

Each plan describes a single rotation period and key context. A radix plan
can use more keys than a direct plan on a sparse workload. Compare both
before choosing.

## Tests

```sh
python -m unittest discover -v
```

To include the OpenFHE smoke tests in an environment with compatible bindings,
run `ROTKEY_TEST_OPENFHE=1 OMP_NUM_THREADS=1 python -m unittest discover -v`.

To run the C++17 tests, configure and build `cpp/` with CMake (add
`-DROTKEY_WITH_OPENFHE=ON` for OpenFHE 1.6.1, `-DROTKEY_WITH_SEAL=ON` for
Microsoft SEAL 4.7, or `-DROTKEY_WITH_PLANNER=ON` for the optional native
planner kernels; see [docs/cpp.md](docs/cpp.md#run-the-tests)):

```sh
cmake -S cpp -B build -DBUILD_TESTING=ON
cmake --build build
ctest --test-dir build --output-on-failure
```

To test the Go Lattigo v6 adapter, run `go test ./...` inside `go/rotkey`.

### Fuzzing

The optional Atheris tests check rotation paths, memory budgets, shared
rotations on plaintext vectors, exact certification and stability bounds,
cost/memory/timing models, differential cross-validation against the
certified Pareto frontier, and CLI input validation across subcommands.
Run them in a CPython 3.14 virtual environment on Linux x86-64 from the
repository root.

```sh
python -m pip install --require-hashes --only-binary=:all: -r requirements-fuzz.txt
python -m tests.fuzz_rotkey -runs=5000 -max_len=64 -len_control=0
```

CI runs 5,000 inputs per pull request and push to `main`, and 100,000 weekly.
To replay a failure, download and extract the `fuzz-failures` artifact and run
`python -m tests.fuzz_rotkey path/to/failing-input`.

## Citation

Select **Cite this repository** on GitHub to copy the citation from
[CITATION.cff](CITATION.cff). The [project DOI](https://doi.org/10.5281/zenodo.25599335)
covers all versions of rotkey.

To cite the version you used, replace the project DOI with that version's
DOI. If it has no DOI, give the version number and link to its
[GitHub release](https://github.com/newbraham/rotkey/releases).

## License

[MIT](LICENSE)
