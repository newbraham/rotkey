#!/usr/bin/env bash
set -euo pipefail
repo=$1
for item in v03:v0.3.0 v04:v0.4.0 v05:HEAD; do
    dir=${item%:*}
    ref=${item#*:}
    mkdir "$dir"
    git -C "$repo" archive "$ref" rotkey | tar xf - -C "$dir"
done
git -C "$repo" archive v0.4.0 examples/calibrate_time.py examples/measure_queries.py | tar xf - -C v04
find v03 v04 v05 -type f -name '*.py' | sort | xargs sha256sum > sources.sha256
