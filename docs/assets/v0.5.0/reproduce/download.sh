#!/usr/bin/env bash
set -euo pipefail
curl -fsSL --retry 2 -o turbine.zip \
  https://archive.ics.uci.edu/static/public/551/gas+turbine+co+and+nox+emission+data+set.zip
gh api 'repos/scikit-image/scikit-image/contents/skimage/data/hubble_deep_field.jpg?ref=v0.21.0' \
  --jq .content | base64 -d > field.jpg
python3 prepare.py
sha256sum --check --strict data.sha256
