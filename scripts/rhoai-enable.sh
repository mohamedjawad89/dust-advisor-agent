#!/usr/bin/env bash
# rhoai-enable.sh <file> : merges the parts of OpenShift AI named in <file> into the DataScienceCluster, and creates one
# if the cluster has none (then every part in gitops/platform/rhoai/dsc-off.yaml is off). Other parts that are already on
# stay on and are named. Then waits until OpenShift AI is ready. Safe to repeat.
set -euo pipefail
cd "$(dirname "$0")/.."
want="${1:?usage: $0 <file>}"
storage_version() { oc get crd "$1" -o jsonpath='{.spec.versions[?(@.storage==true)].name}' 2>/dev/null || true; }
DSC=datascienceclusters.datasciencecluster.opendatahub.io DSCI=dscinitializations.dscinitialization.opendatahub.io
WAIT="${RHOAI_WAIT_S:-15}"

for i in $(seq 1 40); do   # these kinds arrive with the operator
  [ -n "$(storage_version $DSC)" ] && [ -n "$(storage_version $DSCI)" ] && break
  [ "$i" = 40 ] && { echo "OpenShift AI's own kinds did not appear"; exit 1; }
  echo "$(date +%T) waiting for the OpenShift AI kinds ($i/40)"; sleep "$WAIT"
done
for i in $(seq 1 20); do [ -n "$(oc get dscinitialization -o name)" ] && break
  [ "$i" = 20 ] || { echo "$(date +%T) waiting for the operator's DSCInitialization ($i/20)"; sleep "$WAIT"; }; done
if [ -z "$(oc get dscinitialization -o name)" ]; then
  echo "DSCInitialization: creating default-dsci"
  oc apply -f - <<YAML
apiVersion: dscinitialization.opendatahub.io/$(storage_version $DSCI)
kind: DSCInitialization
metadata: {name: default-dsci}
spec:
  applicationsNamespace: redhat-ods-applications
  monitoring: {managementState: Managed, namespace: redhat-ods-monitoring, metrics: {}}
YAML
fi

dsc="$(oc get datasciencecluster -o jsonpath='{.items[*].metadata.name}')"; dsc="${dsc%% *}"
if [ -z "$dsc" ]; then
  dsc=default-dsc
  echo "DataScienceCluster: creating $dsc"
  python3 - gitops/platform/rhoai/dsc-off.yaml "$want" "$(storage_version $DSC)" <<'PY' | oc apply -f -
import json, sys, yaml
parts = {}
for f in sys.argv[1:3]:
    parts.update(yaml.safe_load(open(f))["spec"]["components"])
print(json.dumps({"apiVersion": "datasciencecluster.opendatahub.io/" + sys.argv[3], "kind": "DataScienceCluster",
                  "metadata": {"name": "default-dsc"}, "spec": {"components": parts}}))
PY
else
  # Moving the registry would take it away from whoever uses it.
  new="$(python3 -c 'import sys, yaml; print(yaml.safe_load(open(sys.argv[1]))["spec"]["components"].get("modelregistry", {}).get("registriesNamespace", ""))' "$want")"
  now="$(oc get datasciencecluster "$dsc" -o jsonpath='{.spec.components.modelregistry.managementState} {.spec.components.modelregistry.registriesNamespace}')"
  if [ -n "$new" ] && [ "${now%% *}" = Managed ] && [ -n "${now#* }" ] && [ "${now#* }" != "$new" ]; then
    echo "the model registry of this cluster is in namespace ${now#* }, this demo needs $new. Nothing is changed"; exit 1
  fi
  echo "DataScienceCluster: $dsc is there, merging $want"
  oc patch datasciencecluster "$dsc" --type merge -p "$(python3 -c 'import json, sys, yaml; print(json.dumps(yaml.safe_load(open(sys.argv[1]))))' "$want")"
fi
on="$(oc get datasciencecluster "$dsc" -o json | jq -r '[.spec.components | to_entries[] | select(.value.managementState == "Managed") | .key] | join(" ")')"
echo "parts that are on: ${on:?}"

for i in $(seq 1 120); do
  state="$(oc get datasciencecluster "$dsc" -o jsonpath='{.status.conditions[?(@.type=="Ready")].status}/{.metadata.generation}/{.status.observedGeneration}')"
  g="${state#True/}"   # ready for the present settings, not for those before the merge
  case "$state" in True/*/) ready=1;; True/*) [ "${g%/*}" = "${g#*/}" ] && ready=1 || ready="";; *) ready="";; esac
  [ -n "$ready" ] && { echo "OpenShift AI is ready"; exit 0; }
  echo "$(date +%T) waiting for OpenShift AI ($i/120)"; sleep "$WAIT"
done
echo "OpenShift AI is not ready:"
oc get datasciencecluster "$dsc" -o json | jq -r '.status.conditions[]? | select(.status != "True") | "  \(.type): \(.message // .reason)"'
exit 1
