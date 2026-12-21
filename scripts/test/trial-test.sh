#!/usr/bin/env bash
# Checks the trial of the model gateway, on this computer only (127.0.0.1, a made-up oc). Takes about three minutes.
#   trial-test.sh             everything
#   trial-test.sh <name>...   only these tests of the service and the verdict (trial_test.py)
# Needs Python with PyYAML, openssl and jq. PYTHON=<path> names another Python.
set -euo pipefail
cd "$(dirname "$0")/../.."
export PYTHONDONTWRITEBYTECODE=1 PY="${PYTHON:-python3}"
[ $# = 0 ] || exec "$PY" scripts/test/trial_test.py "$@"
out="$(mktemp -d "${TMPDIR:-/tmp}/trial.XXXXXX")"; trap 'rm -f "$out/log"; rmdir "$out"' EXIT
"$PY" scripts/test/trial_test.py > "$out/log" 2>&1 & first=$!
rc=0   # each test of the runner starts many small programs, so four of them run side by side
sed -n 's/^    def \(test_[a-z_]*\)(self):$/Runner.\1/p' scripts/test/trial_runner_test.py \
  | xargs -P 4 -I{} sh -c 'o="$("$PY" scripts/test/trial_runner_test.py "$1" 2>&1)" && echo "ok $1" || { echo "$o"; exit 1; }' sh {} || rc=1
wait $first || rc=1
cat "$out/log"
[ $rc = 0 ] && echo "OK: the trial" || echo "FAILED: the trial"
exit $rc
