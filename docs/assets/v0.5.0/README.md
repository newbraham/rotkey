# OpenFHE measurements for rotkey v0.5.0

[View both figures](plots.pdf) or read the [results and limitations](../../validation-v0.5.md).
Each case has eight paired blocks. Each process handles eight encrypted inputs with a single plan and one set of keys.

| File | Contents |
| --- | --- |
| [summary.csv](summary.csv) | Median times, operation counts, key bytes and process memory for each feasible policy |
| [paired.csv](paired.csv) | Median paired reductions relative to v0.4.0 with an existing profile, range and wins |
| [replay.csv](replay.csv) | Cost of measuring distinct alternatives in each block with and without an early stop |
| [sessions.jsonl](sessions.jsonl) | One raw row per method, block and budget, including direct plans rejected before key generation |
| [field.json](field.json) and [turbine.json](turbine.json) | Frozen v0.4.0 circuit profiles and elapsed time for each calibration |
| [environment.txt](environment.txt) | Software, hardware, thread settings, seeds and source revisions |

All raw fields ending in `_ns` use nanoseconds. The tables use milliseconds for time, bytes for serialized keys and MiB for peak RSS. Positive paired reductions favor the named method. The median excess compares each method with the fastest feasible session in each block. That reference is available only after running all methods. The hash of each input and reference covers all eight batches. The data files contain no ciphertexts or key material.

## Rebuild the tables and figures

From this directory, verify the files and work in a new directory. The tables need Python 3.10 or newer. The figures need pdfLaTeX with the standalone class, PGFPlots 1.18 or later, Latin Modern and the Poppler tools `pdftoppm` and `pdfunite`.

```sh
sha256sum --check --strict measurements.sha256
assets=$PWD
mkdir analysis
cd analysis
cp "$assets/sessions.jsonl" .
python3 "$assets/reproduce/analyze.py"
cmp summary.csv "$assets/summary.csv"
cmp paired.csv "$assets/paired.csv"
cmp replay.csv "$assets/replay.csv"
python3 "$assets/reproduce/plots.py"
```

The offline calculation reconstructs the early stops from the saved times. A new measurement run also rebuilds the plans and checks the output of the public calibration API against that independent calculation.

The figures are generated from the CSV. The script also leaves editable TeX files. The release workflow checks these research files separately from the signed package manifest.

## Run new measurements

Start in the repository root with the release checked out, including Git tags v0.3.0 and v0.4.0. Use a fresh directory outside the source tree and a Python virtual environment. See [the environment record](environment.txt) for versions. Data preparation requires Pillow, NumPy, curl and an authenticated GitHub CLI. Run the download step on a workstation. The compute host only needs the numeric inputs, Python sources, checksums and shell scripts.

```sh
repo=$PWD
mkdir ../rotkey-measurements
cp docs/assets/v0.5.0/reproduce/* ../rotkey-measurements/
cd ../rotkey-measurements
bash sources.sh "$repo"
bash download.sh
```

For measurement, use Linux with Bash, GNU Coreutils, taskset, sysstat, NumPy and OpenFHE. Choose four available CPUs. Set `PYTHON` to the absolute path of the interpreter in your measurement environment. These commands require no network access.

```sh
export ROTKEY_CPUS=2,4,6,8
export PYTHON="$(command -v python3)"
bash measure.sh
```

The two profiles are fitted once. The benchmark writes completed sessions atomically. After an interruption during the paired runs, resume with `bash run.sh` in the same directory and environment. Keep the sources, parameters and inputs fixed. Then run `bash -c 'source env.sh && "${cmd[@]}" replay.py'` and `python3 analyze.py`. Only resume trusted checkpoints. Timings and the ordering of close plans vary across runs.
