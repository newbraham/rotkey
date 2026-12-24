# Read a rotation plan in C++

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
python -m rotkey joint --hoisted --slots 8 --threads 1 --memory-budget 64MiB \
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

## Run the tests

The interoperability test exports plans with Python 3.10 or newer and
loads them in C++.

```sh
cmake -S cpp -B build -DBUILD_TESTING=ON
cmake --build build
ctest --test-dir build --output-on-failure
```
