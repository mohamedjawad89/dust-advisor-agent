#!/usr/bin/env bash
# Tests of the fake model provider. Offline: it listens on 127.0.0.1 only and uses synthetic keys.
# If a key shows up anywhere in the output, also in a failed assertion, the output is withheld and the run fails.
# Needs Python 3.9 or later and openssl.
# Usage: scripts/test/model-kit-test.sh [test names]     (PYTHON=... to use another Python)
#   scripts/test/model-kit-test.sh InMemory Deadline     only the tests that need no port
set -uo pipefail
cd "$(dirname "$0")/model-kit"
names=(test_model_kit)
[ $# -gt 0 ] && names=("${@/#/test_model_kit.}")
out=$(PYTHONDONTWRITEBYTECODE=1 "${PYTHON:-python3}" -m unittest -v ${names[@]+"${names[@]}"} 2>&1)
code=$?
if grep -q 'kit-synthetic-key-' <<<"$out"; then
  echo "FAIL: a key appeared in the output of the tests. The output is withheld."
  exit 1
fi
printf '%s\n' "$out"
exit "$code"
