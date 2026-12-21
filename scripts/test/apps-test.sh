#!/usr/bin/env bash
# Builds the two services, runs their unit tests, then starts them on free local ports and checks what they answer: the two
# together (apps_test.py), the assistant with a fake model provider (assistant_test.py) and who gets in (signin_test.py).
# The last two need openssl, the tests of the page need node (page_test.js, without a network). About a minute, because the three run at the same time.
# MVN and MAVEN_ARGS are optional, for example MAVEN_ARGS=-o for a build without network.
set -euo pipefail
cd "$(dirname "$0")/../.."
(cd apps && ${MVN:-mvn} -B -q package)
export PYTHONDONTWRITEBYTECODE=1
node scripts/test/page_test.js
one="$(mktemp "${TMPDIR:-/tmp}/assistant.XXXXXX")"; two="$(mktemp "${TMPDIR:-/tmp}/signin.XXXXXX")"; trap 'rm -f "$one" "$two"' EXIT
"${PYTHON:-python3}" scripts/test/assistant_test.py > "$one" 2>&1 & first=$!
"${PYTHON:-python3}" scripts/test/signin_test.py > "$two" 2>&1 & second=$!
rc=0; "${PYTHON:-python3}" scripts/test/apps_test.py || rc=1
wait $first || rc=1
wait $second || rc=1
cat "$one" "$two" >&2
exit $rc
