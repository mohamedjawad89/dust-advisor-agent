#!/usr/bin/env bash
# registry-enable.sh : makes the model registry of the demo and waits until it is available. Safe to repeat.
set -euo pipefail
cd "$(dirname "$0")/.."
. scripts/owner.sh
F=gitops/platform/model-registry/instance.yaml
objects="$(objects_of $F)" || fail "cannot read $F"
own_only <<<"$objects"
oc apply -f $F
oc wait -f $F --for=condition=Available --timeout="${REGISTRY_WAIT_S:-600}s" && { echo "the model registry is available"; exit 0; }
oc get -f $F -o jsonpath='{range .status.conditions[?(@.status!="True")]}  {.type}: {.message}{"\n"}{end}' || true
fail "the model registry is not available"
