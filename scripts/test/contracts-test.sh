#!/usr/bin/env bash
# The acceptance list of the sample storm, then the contract and rule tests. Offline; needs Python 3.9 or later and nothing else.
# With the jsonschema library in PYTHON's environment, one more test compares the schema reader with it.
# Usage: scripts/test/contracts-test.sh     (PYTHON=... to use another Python)
set -euo pipefail
cd "$(dirname "$0")/../.."
export PYTHONDONTWRITEBYTECODE=1
"${PYTHON:-python3}" contracts/acceptance.py
exec "${PYTHON:-python3}" -m unittest -v contracts/tests/test_contracts.py
