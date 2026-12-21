#!/usr/bin/env bash
# Builds the two services, runs their unit tests, then starts both on free local ports and checks what they answer.
# MVN and MAVEN_ARGS are optional, for example MAVEN_ARGS=-o for a build without network.
set -euo pipefail
cd "$(dirname "$0")/../.."
(cd apps && ${MVN:-mvn} -B -q package)
PYTHONDONTWRITEBYTECODE=1 exec "${PYTHON:-python3}" scripts/test/apps_test.py
