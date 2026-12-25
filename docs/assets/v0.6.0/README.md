# Native C++ versus Python and manual OpenFHE measurements for rotkey v0.6.0

Read [the experimental comparison](../../validation-v0.6.md) or view
[the vector figures](plots.pdf).
Each of the four `(application, budget)` cases runs five variants across eight
paired blocks (`160` fresh processes, `1,280` encrypted queries total).

| File | Contents |
| --- | --- |
| [summary.csv](summary.csv) | Medians, ranges, per-phase timings, peak RSS, key bytes, and max error for all 20 cases |
| [paired.csv](paired.csv) | Paired block reductions for same-plan C++ vs Python and C++ plan choice vs manual C++ |
| [sessions.jsonl](sessions.jsonl) | All 160 raw session records (nanosecond phase timers, per-query errors, peak KiB, key bytes) |
| [environment.txt](environment.txt) | Host, kernel, compiler, OpenFHE, Python, pinned CPUs, load, and base commit |
| [measurements.sha256](measurements.sha256) | SHA-256 digests of the raw data, tables, and environment record |
| [plots.pdf](plots.pdf), [execution.png](execution.png), [memory.png](memory.png) | Vector PDF and PNG plots generated from `summary.csv` by `reproduce/plots.py` (which also leaves editable `.tex` files) |

The data files contain no ciphertexts or key material.

## Rebuild the tables and figures

From this directory, verify the checksums and regenerate the tables and plots
in a clean subdirectory. Tables require Python 3.10 or newer. Figures require
`pdflatex` with `standalone`, PGFPlots 1.18 or newer, Latin Modern, `pdftoppm`,
and `pdfunite`.

```sh
sha256sum --check --strict measurements.sha256
assets=$PWD
mkdir analysis
cd analysis
cp "$assets/sessions.jsonl" .
python3 "$assets/reproduce/analyze.py"
cmp summary.csv "$assets/summary.csv"
cmp paired.csv "$assets/paired.csv"
python3 "$assets/reproduce/plots.py"
```

## Run new measurements

Download and verify the public datasets on a machine with network access
(requires `gh`, `curl`, Python, NumPy, and Pillow):

```sh
mkdir ../rotkey-v06-bench
cp reproduce/* ../rotkey-v06-bench/
cd ../rotkey-v06-bench
bash download.sh
```

Copy the repository `rotkey/` and `cpp/` directories alongside the prepared
`moon.bin` and `energy.bin` files on your Linux measurement host with OpenFHE
1.6.1 C++, `nlohmann/json` 3.11+, CMake 3.24+, GCC/Clang, `openfhe-python`,
NumPy, and `taskset`:

```sh
cmake -S . -B build -DCMAKE_BUILD_TYPE=Release \
  -DCMAKE_CXX_FLAGS="-O3 -Wall -Wextra -Wpedantic -Werror" \
  -DROTKEY_CPP_DIR="$PWD/cpp" -DROTKEY_FETCH_JSON=ON \
  -DCMAKE_PREFIX_PATH="/path/to/openfhe"
cmake --build build --parallel 4

export ROTKEY_CPUS=18,22,24,28
export PYTHON="/path/to/venv/bin/python"
export PYTHONPATH="$PWD"
bash run.sh
python3 analyze.py
python3 plots.py
```

`run.sh` writes completed session JSON files atomically under `results/` and
can be resumed safely if interrupted.
