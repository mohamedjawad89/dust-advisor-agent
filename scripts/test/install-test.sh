#!/usr/bin/env bash
# Checks the installer without a cluster: oc and git are replaced by small fakes that write down how they were called.
# Needs Python with PyYAML, bash and helm. PYTHON=<path> names another Python.
# install-test.sh <words> runs only the tests with one of these words in their name.
set -euo pipefail
cd "$(dirname "$0")/../.."
PYTHONDONTWRITEBYTECODE=1 exec "${PYTHON:-python3}" scripts/test/install_test.py "$@"
