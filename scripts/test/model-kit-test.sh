#!/usr/bin/env bash
# Tests of the fake model provider. Offline: it listens on 127.0.0.1 only and uses synthetic keys.
# Needs Python 3.9 or later and openssl.
# Usage: scripts/test/model-kit-test.sh     (PYTHON=... to use another Python)
set -euo pipefail
cd "$(dirname "$0")/../.."
PYTHONDONTWRITEBYTECODE=1 exec "${PYTHON:-python3}" -m unittest -v scripts/test/model-kit/test_model_kit.py
