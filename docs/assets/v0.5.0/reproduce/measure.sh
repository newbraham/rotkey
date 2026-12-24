#!/usr/bin/env bash
set -euo pipefail
if [[ -e results || -e field.json || -e turbine.json ]]; then
    echo "Use a fresh measurement directory" >&2
    exit 1
fi
source env.sh
sha256sum --quiet -c sources.sha256 data.sha256
"${cmd[@]}" profile.py
bash run.sh
sha256sum --quiet -c outputs.sha256
"${cmd[@]}" replay.py
mv replay.csv api-replay.csv
"${cmd[@]}" analyze.py
cmp replay.csv api-replay.csv
