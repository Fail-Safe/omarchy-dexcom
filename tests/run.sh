#!/usr/bin/env bash
set -euo pipefail
root="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$root"
node tests/test_model.js
for tz in UTC Asia/Kolkata Asia/Kathmandu America/St_Johns America/New_York; do
  TZ="$tz" node tests/test_chart_axis.js
done
python3 -m unittest discover -s tests -p 'test_*.py' -v
printf '%s\n' "All tests passed"
