#!/usr/bin/env bash
# Contract and rule tests. Offline; needs Python 3.9 or later and nothing else.
# With the jsonschema library in PYTHON's environment, one more test compares the schema reader with it.
# Usage: scripts/test/contracts-test.sh     (PYTHON=... to use another Python)
set -euo pipefail
cd "$(dirname "$0")/../.."
PYTHONDONTWRITEBYTECODE=1 exec "${PYTHON:-python3}" -m unittest -v contracts/tests/test_contracts.py
