# Read and execute a rotation plan in C++

The C++17 library loads a [v1 rotation plan](plan-json.md), validates its
rotations against your workload, packs and unpacks logical items, and builds
per-shift masks. You can build and install `rotkey::plan` without Python,
OpenFHE, or Microsoft SEAL. Enable `ROTKEY_WITH_OPENFHE` for `rotkey::openfhe`
or `ROTKEY_WITH_SEAL` for `rotkey::seal`.

## Build and install

Use CMake 3.24 or newer and an installed nlohmann/json 3.11 or newer.
To download the pinned 3.12.0 archive instead, pass
`-DROTKEY_FETCH_JSON=ON` when you configure CMake.

```sh
cmake -S cpp -B build -DBUILD_TESTING=OFF
cmake --build build
cmake --install build --prefix /path/to/prefix
```

`ROTKEY_INSTALL` defaults to `ON` for top-level builds and `OFF` when you embed
`cpp/` with `add_subdirectory`. Installing exports `rotkey::plan`,
`rotkey::openfhe` when `ROTKEY_WITH_OPENFHE=ON`, and `rotkey::seal` when
`ROTKEY_WITH_SEAL=ON`.

To consume an installed prefix with CMake, pass that prefix in
`CMAKE_PREFIX_PATH` and call `find_package`.

```cmake
find_package(rotkey CONFIG REQUIRED)
target_link_libraries(my_app PRIVATE rotkey::plan)
```

You do not need nlohmann/json in your consumer project to link `rotkey::plan`.
To link from a source checkout instead, add `rotkey/cpp` with `add_subdirectory`.

```cmake
add_subdirectory(rotkey/cpp)
target_link_libraries(my_app PRIVATE rotkey::plan)
```

## Check the plan against your inputs

Generate a plan for [the four-item example](../examples/cost.json) from
the repository root. Only this step needs the Python planner.

```sh
python -m rotkey joint --fast --slots 8 --threads 1 --memory-budget 64MiB \
  --queries 8 --workload examples/cost.json --plan-json > plan.json
```

The application packs four items into eight slots. Output 0 receives
contributions from items 1 and 3. Supply these pairs in
`{destination, source}` order.

```cpp
#include <rotkey/plan.hpp>
#include <iostream>

int main() {
    const rotkey::Workload workload{8, 4, {{{0, 1}, {0, 3}}}, {{0, 1, 2, 3}}};
    const auto plan = rotkey::load("plan.json");
    rotkey::check_workload(plan, workload);
    for (const auto& step : plan.stages.front().steps) {
        std::cout << step.parent << " -> " << step.child << " using " << step.key << '\n';
    }
}
```

Pass the expected period, logical item count, one list of edges per stage,
and any permitted layouts. Omit the fourth argument to allow any valid
layout. Supply these values independently of the plan.

## Pack values and build stage masks

`rotkey::plan` provides three helpers that do not require OpenFHE.

- `pack(plan, values)` allocates a zero-initialized vector of length
  `plan.slots` and writes `values[i]` to slot `plan.layout[i]`.
- `unpack(plan, slots)` reads `slots[plan.layout[i]]` for each logical item
  and ignores unused slots.
- `stage_masks(plan, stage_index, terms)` builds one `plan.slots`-length mask
  vector per rotation offset in `plan.stages[stage_index]`. Pass
  `rotkey::WeightedEdge{destination, source, weight}` entries. Duplicate
  `(destination, source)` entries accumulate by addition.

```cpp
const std::vector<double> packed = rotkey::pack(plan, {1.0, 2.0, -3.0, 4.0});
const std::vector<rotkey::WeightedEdge> terms{{0, 1, 0.75}, {0, 3, -0.25}};
const auto masks = rotkey::stage_masks(plan, 0, terms);
```

## What each call checks

- `load(path)` reads a complete file. For JSON already in memory, use
  `parse_plan(text)`. Both check the format, rotation period, indices,
  key set, and dependency order of each tree. The reader rejects repeated
  fields, unknown fields, and trailing data.
- `check_workload(plan, workload)` takes the unmodified result of either
  call. It checks the period, layout, and stage count, then derives the
  exact set of offsets for each stage from the application's edges.
  Different workloads can require the same rotations. This check cannot
  verify coefficients or the computation that uses the rotations.
- `pack`, `unpack`, and `stage_masks` verify that `plan.slots` is a power of
  two of at least 2 and that `plan.layout` contains distinct slots below
  `plan.slots`. `stage_masks` checks that `terms` is nonempty, every item
  index is in range, every weight is finite, and the shifts derived from
  `terms` match `plan.stages[stage_index].offsets` exactly.
- Invalid documents, workload mismatches, invalid weights, and mismatched
  shifts raise `std::invalid_argument`. An out-of-range `stage_index` raises
  `std::out_of_range`. File access failures raise `std::runtime_error`.

Write integers without a decimal point or exponent. The reader supports
power-of-two periods through `2^63` and signed 64-bit rotation indices.
The backend can impose smaller limits. `parse_plan`, `load`, and
`check_workload` do not allocate an array of length `slots`. `pack`, `unpack`,
and `stage_masks` allocate slot vectors of length `plan.slots`.

## Execute a stage with OpenFHE

Install OpenFHE 1.6.1 or newer and pass `-DROTKEY_WITH_OPENFHE=ON` when you
configure `rotkey`. Add the OpenFHE installation prefix to `CMAKE_PREFIX_PATH`
if CMake cannot find it. Linking `rotkey::openfhe` links `rotkey::plan`,
OpenFHE, and OpenMP when OpenFHE enables OpenMP.

```cmake
find_package(rotkey CONFIG REQUIRED)
target_link_libraries(my_app PRIVATE rotkey::openfhe)
```

Generate the rotation keys once on the client. Skip key generation if every
stage uses only the identity.

```cpp
#include <rotkey/openfhe.hpp>

const auto indices = rotkey::openfhe::rotation_indices(plan);
if (!indices.empty())
    cc->EvalRotateKeyGen(keys.secretKey, indices);
```

Choose one of three execution functions depending on how you combine rotations.

- `apply_linear_stage(plan, stage_index, input, masks)` streams each rotated
  ciphertext, multiplies it by its encoded mask, and sums the products into one
  ciphertext. Prepare `masks` once with `encode_stage_masks(cc, plan,
  stage_index, terms)`.
- `for_each_rotation(plan, stage_index, input, callback)` streams each
  requested offset to `callback(offset, ciphertext)` without keeping completed
  outputs in a map. It releases every parent ciphertext and hoisted
  decomposition right after that parent's last child runs, even if the parent
  was also a requested output.
- `execute_stage(plan, stage_index, input)` collects all requested rotations
  into a `std::map<std::uint64_t, Ciphertext>` by calling `for_each_rotation`.

```cpp
const std::vector<rotkey::WeightedEdge> terms{{0, 1, 0.75}, {0, 3, -0.25}};
const auto masks = rotkey::openfhe::encode_stage_masks(cc, plan, 0, terms);
const auto output = rotkey::openfhe::apply_linear_stage(plan, 0, input, masks);
```

The evaluator uses the input's CKKS context and rotation keys. It needs no
secret key. Offset 0 shares the input ciphertext. Treat all delivered
ciphertexts as immutable.

To share a decomposition, replace `--fast` with [`--hoisted`](hoisting.md)
in the export command. The C++ calls stay the same. When `plan.hoisting` is
true and a parent has multiple children, the executor calls
`EvalFastRotationPrecompute` once and `EvalFastRotation` for each child.
This rule applies to every parent with multiple children, even when their
rotations are interleaved. A parent with one child uses `EvalRotate`, as do
all rotations when `plan.hoisting` is false. Relinearize products before
rotating them. The fast path throws `std::invalid_argument` if a hoisted
parent has more or fewer than two components.

All OpenFHE calls require `plan.slots` to fit `uint32_t` and rotation indices
to fit `int32_t`. `for_each_rotation`, `execute_stage`, and
`apply_linear_stage` validate the stage structure, input ciphertext, and mask
map before invoking any callback or rotation. Invalid arguments raise
`std::invalid_argument`. A missing stage raises `std::out_of_range`. OpenFHE
reports missing rotation keys.

## Run the standalone linear stage example

[cpp/examples/linear_stage](../cpp/examples/linear_stage) is a standalone CMake
project that consumes an installed `rotkey::openfhe` package, loads a checked-in
plan, evaluates `0.75 * x[1] - 0.25 * x[3]` on `[1, 2, -3, 4]`, and verifies the
decrypted output `[0.5, 0, 0, 0]`.

To regenerate [cpp/examples/linear_stage/plan.json](../cpp/examples/linear_stage/plan.json)
from the repository root, run the Python planner.

```sh
python -m rotkey joint --hoisted --slots 8 --threads 1 --memory-budget 64MiB \
  --queries 8 --workload examples/cost.json --plan-json \
  > cpp/examples/linear_stage/plan.json
```

Install `rotkey` with OpenFHE enabled, then configure, build, and run the
example.

```sh
cmake -S cpp -B build -DCMAKE_BUILD_TYPE=Release \
  -DROTKEY_FETCH_JSON=ON -DROTKEY_WITH_OPENFHE=ON \
  -DCMAKE_PREFIX_PATH=/path/to/openfhe
cmake --build build
cmake --install build --prefix /path/to/rotkey-install

cmake -S cpp/examples/linear_stage -B build-example -DCMAKE_BUILD_TYPE=Release \
  -DCMAKE_PREFIX_PATH="/path/to/rotkey-install;/path/to/openfhe"
cmake --build build-example
OMP_NUM_THREADS=1 ./build-example/linear_stage cpp/examples/linear_stage/plan.json
```

## Execute a stage with Microsoft SEAL

Install Microsoft SEAL 4.7 or newer and pass `-DROTKEY_WITH_SEAL=ON` when you
configure `rotkey`. Add the SEAL installation prefix to `CMAKE_PREFIX_PATH` if
CMake cannot find it. Linking `rotkey::seal` links `rotkey::plan` and
`SEAL::seal` (or `SEAL::seal_shared`).

```cmake
find_package(rotkey CONFIG REQUIRED)
target_link_libraries(my_app PRIVATE rotkey::seal)
```

Generate Galois keys once on the client from `rotkey::seal::rotation_steps`.
Skip key generation if every stage uses only the identity.

```cpp
#include <rotkey/seal.hpp>

const auto steps = rotkey::seal::rotation_steps(plan);
if (!steps.empty())
    keygen.create_galois_keys(steps, galois_keys);
```

Choose one of three execution functions depending on how you combine rotations.

- `apply_linear_stage(context, evaluator, galois_keys, plan, stage_index, input, masks)`
  streams each rotated ciphertext, skips zero masks, multiplies non-zero masks
  with `multiply_plain`, and sums the products into one ciphertext. Prepare
  `masks` with `encode_stage_masks(context, encoder, plan, stage_index, terms,
  parms_id, scale)`. If every mask is zero, it throws `std::invalid_argument`.
- `for_each_rotation(context, evaluator, galois_keys, plan, stage_index, input, callback)`
  streams each requested offset to `callback(offset, ciphertext)`. When
  `plan.hoisting` is true and a parent has multiple children, it calls the
  batched `Evaluator::rotate_vector` overload once for all siblings and
  releases the parent immediately. Otherwise it calls single-step
  `Evaluator::rotate_vector`.
- `execute_stage(context, evaluator, galois_keys, plan, stage_index, input)`
  collects all requested rotations into a
  `std::map<std::uint64_t, ::seal::Ciphertext>`.

All SEAL calls require a CKKS context with `poly_modulus_degree() / 2 ==
plan.slots`, nonzero rotation steps in `(-slots/2, slots/2]` fitting `int`,
and a non-transparent two-component input ciphertext whose `parms_id` belongs
to `context`.

## Run the standalone SEAL linear stage example

[cpp/examples/seal_linear_stage](../cpp/examples/seal_linear_stage) consumes an
installed `rotkey::seal` package, loads a checked-in plan for 4096 slots,
evaluates `0.75 * x[1] - 0.25 * x[3]` on `[1, 2, -3, 4]`, and verifies the
decrypted output `[0.5, 0, 0, 0]`.

To regenerate
[cpp/examples/seal_linear_stage/plan.json](../cpp/examples/seal_linear_stage/plan.json)
from the repository root, run the Python planner.

```sh
python -m rotkey joint --hoisted --slots 4096 --depth 1 --scale-bits 14 \
  --ring-dimension 8192 --threads 1 --memory-budget 64MiB \
  --queries 8 --workload examples/cost.json --plan-json \
  > cpp/examples/seal_linear_stage/plan.json
```

Install `rotkey` with SEAL enabled, then configure, build, and run the example.

```sh
cmake -S cpp -B build -DCMAKE_BUILD_TYPE=Release \
  -DROTKEY_FETCH_JSON=ON -DROTKEY_WITH_SEAL=ON \
  -DCMAKE_PREFIX_PATH=/path/to/seal
cmake --build build
cmake --install build --prefix /path/to/rotkey-install

cmake -S cpp/examples/seal_linear_stage -B build-seal-example \
  -DCMAKE_BUILD_TYPE=Release \
  -DCMAKE_PREFIX_PATH="/path/to/rotkey-install;/path/to/seal"
cmake --build build-seal-example
./build-seal-example/seal_linear_stage cpp/examples/seal_linear_stage/plan.json
```

## Run the tests

The interoperability test exports plans with Python 3.10 or newer and
loads them in C++.
Add `-DROTKEY_WITH_OPENFHE=ON` or `-DROTKEY_WITH_SEAL=ON` to test encrypted
rotations and decryption.

```sh
cmake -S cpp -B build -DBUILD_TESTING=ON
cmake --build build
ctest --test-dir build --output-on-failure
```

## Optional native planner kernels

Pass `-DROTKEY_WITH_PLANNER=ON` to build the shared C++17 library
`rotkey_planner` (exported as `rotkey::planner`) with zero external
dependencies. It provides the `extern "C"` implementations of the tree
connection and shortest-path BFS kernels declared in
`cpp/include/rotkey/planner.h`.

```sh
cmake -S cpp -B build -DCMAKE_BUILD_TYPE=Release -DROTKEY_WITH_PLANNER=ON
cmake --build build
ctest --test-dir build --output-on-failure -R '^planner$'
```

When present, Python can load `rotkey_planner` via `ctypes` using two
environment variables:

- `ROTKEY_PLANNER`: `auto` (default, use the native library if found and fall
  back to pure Python), `python` (always use pure Python), or `native` (require
  the native library and raise `RuntimeError` if unavailable or ABI-mismatched).
- `ROTKEY_PLANNER_LIB`: explicit path to the compiled `rotkey_planner` shared
  library.

```sh
ROTKEY_PLANNER=native ROTKEY_PLANNER_LIB="$PWD/build/librotkey_planner.so" \
  python -m unittest tests/test_native_planner.py -v
```
