#!/usr/bin/env bash
# The access check of the model service, from a laptop, with no cluster: is each model of install.env offered, does it
# call a tool of the contract, and does it answer with references only. Settings: install.env at the root of this
# repository and nowhere else (PROVIDER_ENDPOINT, PROVIDER_KEY, PROVIDER_MODEL, and optionally the PROVIDER_FALLBACK_
# ones). It prints no key, no address and no reply text; send the printed lines back. See scripts/model_check.py.
# Usage: scripts/model-check.sh     (from anywhere; needs python3)
set -euo pipefail
set +x
[ $# -eq 0 ] || { echo "usage: scripts/model-check.sh   (it takes no arguments: everything comes from install.env)" >&2; exit 2; }
command -v python3 >/dev/null || { echo "model-check: python3 is needed" >&2; exit 2; }
exec python3 "$(cd "$(dirname "$0")" && pwd)/model_check.py"
