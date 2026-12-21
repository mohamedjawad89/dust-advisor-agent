# Sourced. ways_in prints the ways it finds from outside the cluster to the model gateway: its Service $SVC and the Services
# that select its pods by the name of the gateway, when they are not ClusterIP, and Routes to one of them (OpenShift can make
# a Route by itself). A Service with another selector, or a proxy elsewhere, is not seen. Needs GW, GWNS and SVC.
# 1: they cannot be read or understood, so nothing is known.
ways_in() {
  local services routes
  services="$(oc get services -n "$GWNS" -o json)" || return 1
  routes="$(oc get routes.route.openshift.io -n "$GWNS" -o json)" || return 1
  printf '%s\n%s\n' "$services" "$routes" | python3 -c '
import json, sys
gateway, main = sys.argv[1:]
text, d = sys.stdin.read(), json.JSONDecoder()
services, end = d.raw_decode(text)
routes, _ = d.raw_decode(text[end:].lstrip())
mine = [s for s in services["items"] if s["metadata"]["name"] == main or (s["spec"].get("selector") or {}).get("gateway.networking.k8s.io/gateway-name") == gateway]
names = {s["metadata"]["name"] for s in mine}
if main not in names:
    print("Service %s is missing" % main)
for s in mine:
    spec = s["spec"]
    if spec.get("type") != "ClusterIP" or spec.get("externalIPs") or (s.get("status", {}).get("loadBalancer") or {}).get("ingress"):
        print("Service %s (%s%s)" % (s["metadata"]["name"], spec.get("type"), ", external addresses" if spec.get("externalIPs") else ""))
for r in routes["items"]:
    if names & {t.get("name") for t in [r["spec"]["to"]] + (r["spec"].get("alternateBackends") or [])}:
        print("Route " + r["metadata"]["name"])' "$GW" "$SVC"
}
