#!/usr/bin/env bash
# Builds the two services, runs their unit tests, then starts them on free local ports and checks what they answer: the two
# together (apps_test.py), and the assistant with a fake model provider (assistant_test.py, needs openssl). About a minute.
# MVN and MAVEN_ARGS are optional, for example MAVEN_ARGS=-o for a build without network.
set -euo pipefail
cd "$(dirname "$0")/../.."
(cd apps && ${MVN:-mvn} -B -q package)
export PYTHONDONTWRITEBYTECODE=1
log="$(mktemp "${TMPDIR:-/tmp}/assistant.XXXXXX")"; trap 'rm -f "$log"' EXIT
"${PYTHON:-python3}" scripts/test/assistant_test.py > "$log" 2>&1 & other=$!
rc=0; "${PYTHON:-python3}" scripts/test/apps_test.py || rc=1
wait $other || rc=1
cat "$log" >&2
exit $rc
