#!/usr/bin/env bash
# Waits until Kuadrant is ready. Its operator looks for the gateway controller and for Limitador once, when it starts. On a
# new cluster it often starts before them and then reports MissingDependency for good, so no policy is applied. A new
# operator pod helps. OLM owns the Deployment and undoes `rollout restart`, so the pod is deleted. Only when not ready.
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
echo "Kuadrant is not ready: $(oc get kuadrant -n kuadrant-system -o jsonpath='{.items[0].status.conditions[?(@.type=="Ready")].message}')"
pods="$(oc get pods -A -l app=kuadrant,control-plane=controller-manager -o jsonpath='{range .items[*]}{.metadata.namespace} {.metadata.name}{"\n"}{end}')"
[ -n "$pods" ] || { echo "the pod of the Kuadrant operator was not found"; exit 1; }
while read -r ns pod; do
  echo "restarting the Kuadrant operator: pod $pod in $ns"
  oc delete pod "$pod" -n "$ns" --wait=false || exit 1
done <<<"$pods"
wait_ready 24 && exit 0
echo "Kuadrant is still not ready"; exit 1
