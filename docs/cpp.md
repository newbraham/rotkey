# Read and execute a rotation plan in C++

The C++17 reader loads a [v1 rotation plan](plan-json.md) and checks
whether its rotations match your application. You can run the reader
without Python or OpenFHE. Your application still supplies the ciphertexts,
masks, and operations between stages.

## Build the reader

Use CMake 3.24 or newer and an installed nlohmann/json 3.11 or newer.
To download the pinned 3.12.0 archive instead, pass
`-DROTKEY_FETCH_JSON=ON` when configuring CMake.

```sh
cmake -S cpp -B build -DBUILD_TESTING=OFF
cmake --build build
```

To link the reader into an application, add the checkout to your CMake project.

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

Pass the expected period, logical item count, one list of edges per input,
and any permitted layouts. Omit the fourth argument to allow any valid
layout. Supply these values independently of the plan.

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
- Invalid documents and workload mismatches raise `std::invalid_argument`.
  File access failures raise `std::runtime_error`.

Write integers without a decimal point or exponent. The reader supports
power-of-two periods through `2^63` and signed 64-bit rotation indices.
The backend can impose smaller limits. The reader holds the document in
memory and tracks the offsets in each tree. It does not allocate an array
of length `slots`.

## Execute a stage with OpenFHE

Install OpenFHE 1.6.1 or newer and enable `ROTKEY_WITH_OPENFHE` when you
configure your application. If CMake cannot find OpenFHE, add its installation
prefix to `CMAKE_PREFIX_PATH`. The executor links the reader automatically.

```cmake
set(ROTKEY_WITH_OPENFHE ON)
add_subdirectory(rotkey/cpp)
target_link_libraries(my_app PRIVATE rotkey::openfhe)
```

Use the checked plan above. Generate the rotation keys once on the client.
Skip key generation if every stage uses only the identity.

```cpp
#include <rotkey/openfhe.hpp>

const auto indices = rotkey::openfhe::rotation_indices(plan);
if (!indices.empty())
    cc->EvalRotateKeyGen(keys.secretKey, indices);
```

Pack item `i` at `plan.layout[i]` and encrypt the packed values.
The evaluator uses the input's CKKS context and the rotation keys available
for that input. It needs no secret key.

```cpp
const auto outputs = rotkey::openfhe::execute_stage(plan, 0, input);
const auto sum = cc->EvalAdd(outputs.at(1), outputs.at(3));
```

For this example, slot 0 of `sum` holds the sum of items 1 and 3.
Apply your own masks to select the slots you need. For each later stage,
pass its zero-based index and the ciphertext your application prepared for it.

The result maps each requested offset to a ciphertext. Offset 0 shares the
input. Treat the ciphertexts as immutable. After the last rotation of a
parent, the executor releases its reference to that parent unless the
caller requested it as an output.

To share a decomposition, replace `--fast` with [`--hoisted`](hoisting.md)
in the export command above. The C++ calls stay the same. In this example,
offsets 1 and 3 both come from the input. The executor calls
`EvalFastRotationPrecompute` once and `EvalFastRotation` twice.

This rule applies to every parent with multiple children, even when their
rotations are interleaved. The executor releases the decomposition after
the last child and never reuses it across calls. A parent with one child
uses `EvalRotate`, as do all rotations when `hoisting` is false.
Relinearize products before rotating them. The fast path throws
`std::invalid_argument` if the parent has more or fewer than two components.

Both calls require the period to fit the OpenFHE `uint32_t` range.
Rotation indices must fit `int32_t`.
`execute_stage` requires a packed CKKS ciphertext with exactly `plan.slots`
encoded slots. It rejects duplicate output offsets and offsets the stage
cannot produce. These checks raise `std::invalid_argument`. A missing
stage raises `std::out_of_range`. OpenFHE reports missing rotation keys.

## Run the tests

The interoperability test exports plans with Python 3.10 or newer and
loads them in C++.
Add `-DROTKEY_WITH_OPENFHE=ON` to test encrypted rotations and decryption.

```sh
cmake -S cpp -B build -DBUILD_TESTING=ON
cmake --build build
ctest --test-dir build --output-on-failure
```
