#!/usr/bin/env bash
# Waits until Kuadrant is ready. Its operator looks for the gateway controller and for Limitador once, when it starts. On a
# new cluster it often starts before them and then reports MissingDependency for good, so no policy is applied. A new
# operator pod helps. OLM owns the Deployment and undoes `rollout restart`, so the pod is deleted. Only for that reason.
set -uo pipefail
W="${GATEWAY_WAIT_S:-15}"
ready() { [ "$(oc get kuadrant -n kuadrant-system -o jsonpath='{.items[0].status.conditions[?(@.type=="Ready")].status}' 2>/dev/null)" = True ]; }
wait_ready() { local i; for i in $(seq 1 "$1"); do ready && { echo "Kuadrant is ready"; return 0; }; echo "$(date +%T) waiting for Kuadrant ($i/$1)"; sleep "$W"; done; return 1; }

for i in $(seq 1 40); do   # with these there, one restart is enough
  oc get crd envoyfilters.networking.istio.io limitadors.limitador.kuadrant.io >/dev/null 2>&1 && break
  [ "$i" = 40 ] && { echo "the kinds of Service Mesh and Limitador did not appear"; exit 1; }
  echo "$(date +%T) waiting for the kinds of Service Mesh and Limitador ($i/40)"; sleep "$W"
done
wait_ready 8 && exit 0
why="$(oc get kuadrant -n kuadrant-system -o jsonpath='{range .items[0].status.conditions[?(@.type=="Ready")]}{.reason}: {.message}{end}')" \
  || { echo "the state of Kuadrant cannot be read. Its operator is left alone"; exit 1; }
echo "Kuadrant is not ready: ${why:-no reason given}"
case "$why" in MissingDependency:*) ;; *) echo "A new operator pod helps only with MissingDependency, so it is left alone"; exit 1;; esac
# the operator of the one Subscription for Connectivity Link, and only pods of its own Deployment
ns="$(oc get subscriptions.operators.coreos.com -A -o jsonpath='{range .items[?(@.spec.name=="rhcl-operator")]}{.metadata.namespace}{"\n"}{end}')" || { echo "the Subscriptions cannot be read"; exit 1; }
[[ "$ns" =~ ^[a-z0-9-]+$ ]] || { echo "there is not exactly one Subscription for rhcl-operator: ${ns:-none}. Nothing is restarted"; exit 1; }
found="$(oc get deployment kuadrant-operator-controller-manager -n "$ns" -o jsonpath='{.metadata.uid} {.metadata.labels.olm\.owner}')" || { echo "the Kuadrant operator was not found in $ns"; exit 1; }
uid="${found%% *}" owner="${found#* }"
[ -n "$uid" ] || { echo "the Deployment of the Kuadrant operator cannot be read"; exit 1; }
case "$owner" in rhcl-operator.*) ;; *) echo "the Deployment of the Kuadrant operator in $ns belongs to ${owner:-nobody}, not to rhcl-operator. Nothing is restarted"; exit 1;; esac
# pod -> ReplicaSet -> Deployment by uid: a name can look the same and belong to something else
all="$(oc get replicasets.apps,pods -n "$ns" -o json)" || { echo "the pods in $ns cannot be read"; exit 1; }
pods="$(python3 -c '
import json, sys
def controller(d, kind):
    return next((o["uid"] for o in d["metadata"].get("ownerReferences") or [] if o.get("controller") is True and o["kind"] == kind), None)
items = json.load(sys.stdin)["items"]
sets = {d["metadata"]["uid"] for d in items if d["kind"] == "ReplicaSet" and controller(d, "Deployment") == sys.argv[1]}
print("\n".join(d["metadata"]["name"] for d in items if d["kind"] == "Pod" and controller(d, "ReplicaSet") in sets))
' "$uid" <<<"$all" 2>/dev/null)" || { echo "the owners of the pods in $ns cannot be read. Nothing is restarted"; exit 1; }
[ -n "$pods" ] || { echo "the pod of the Kuadrant operator was not found"; exit 1; }
for pod in $pods; do
  echo "restarting the Kuadrant operator: pod $pod in $ns"
  oc delete pod "$pod" -n "$ns" --wait=false || exit 1
done
wait_ready 24 && exit 0
echo "Kuadrant is still not ready"; exit 1
