#!/usr/bin/env bash
# Checks the made-up model service of the gateway's trial, on this computer only (127.0.0.1).
# Needs Python with PyYAML, and openssl. PYTHON=<path> names another Python.
set -euo pipefail
cd "$(dirname "$0")/../.."
PYTHONDONTWRITEBYTECODE=1 exec "${PYTHON:-python3}" scripts/test/trial_test.py "$@"
