#!/usr/bin/env bash
set -euo pipefail
gh api 'repos/scikit-image/scikit-image/contents/skimage/data/moon.png?ref=v0.21.0' \
  --jq .content | base64 -d > moon.png
curl -fsSL --retry 2 -o energy.zip \
  https://archive.ics.uci.edu/static/public/374/appliances+energy+prediction.zip
python3 prepare.py
sha256sum --check --strict data.sha256
