#!/usr/bin/env bash
# Tests of scripts/model-check.sh against the offline model kit. Offline: 127.0.0.1 only, synthetic keys.
# If a key shows up anywhere in the output, also in a failed assertion, the output is withheld and the run fails.
# Needs Python 3.9 or later and openssl.
# Usage: scripts/test/model-check-test.sh     (PYTHON=... to use another Python)
set -uo pipefail
cd "$(dirname "$0")"
out=$(PYTHONDONTWRITEBYTECODE=1 "${PYTHON:-python3}" model_check_test.py 2>&1)
code=$?
if grep -q 'kit-synthetic-key-' <<<"$out"; then
  echo "FAIL: a key appeared in the output of the tests. The output is withheld."
  exit 1
fi
printf '%s\n' "$out"
exit "$code"
