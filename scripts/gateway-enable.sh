#!/usr/bin/env bash
# gateway-enable.sh : the model gateway of OpenShift AI and what it needs, in the order it needs it. Safe to repeat.
# Things with the same names that this installer did not make are left alone and stop it before anything is written.
{ set +xva; } 2>/dev/null   # it handles the password of the database
set -euo pipefail
unset password
cd "$(dirname "$0")/.."
F=gitops/platform/gateway INFRA=redhat-ai-gateway-infra GWNS=openshift-ingress GW=maas-default-gateway KNS=kuadrant-system
SVC=$GW-openshift-default W="${GATEWAY_WAIT_S:-15}"
LIMIT="${GATEWAY_LIMIT_S:-3200}"   # seconds for all of this. The Job has 4500, of which the operator before it can use 1200
fail() { echo "FAILED: $*"; exit 1; }
wait_for() {   # $1 what, $2 tries, then the command
  local what="$1" n="$2" i; shift 2
  for i in $(seq 1 "$n"); do
    "$@" >/dev/null 2>&1 && return 0
    [ $SECONDS -lt $LIMIT ] || fail "$what: the time of the whole step ran out"
    echo "$(date +%T) waiting for $what ($i/$n)"; sleep "$W"
  done
  fail "$what: not there after $((n * W / 60)) minutes"
}
wait_oc() {   # $1 what, $2 seconds, then a command of oc that waits
  local what="$1" t="$2"; shift 2
  [ $((LIMIT - SECONDS)) -ge "$t" ] || t=$((LIMIT - SECONDS))
  [ "$t" -gt 0 ] || fail "$what: the time of the whole step ran out"
  "$@" --timeout="${t}s" || fail "$what: not ready after $t seconds"
}
within() {   # $1 what, then a script that waits by itself. It ends with the time of the whole step at the latest
  local what="$1" pid; shift
  "$@" & pid=$!
  while kill -0 $pid 2>/dev/null; do
    [ $SECONDS -lt $LIMIT ] || { kill $pid 2>/dev/null || true; fail "$what: the time of the whole step ran out"; }
    sleep 2
  done
  wait $pid
}

# ---- look first --------------------------------------------------------------------------------------------------
# every object of the two files that this installer writes, and the two Secrets it makes
objects="$(python3 -c '
import sys, yaml
print("secret/maas-db-config '$INFRA'\nsecret/maas-postgres '$INFRA'")
for f in sys.argv[1:]:
    for d in yaml.safe_load_all(open(f)):
        group = d["apiVersion"].rpartition("/")[0]
        print("%s/%s %s" % (d["kind"].lower() + ("." + group if group else ""), d["metadata"]["name"], d["metadata"]["namespace"]))' $F/gateway.yaml $F/database.yaml)" || fail "cannot read the files in $F"
while read -r name ns; do
  owner="$(oc get "$name" -n "$ns" --ignore-not-found -o jsonpath='there {.metadata.labels.app\.kubernetes\.io/managed-by}')" || fail "cannot read $name in $ns. Nothing is changed"
  case "$owner" in ""|"there dust-install") ;; *) fail "$name in $ns was not made by this installer. Nothing is changed";; esac
done <<<"$objects"
class="$(oc get gatewayclass openshift-default --ignore-not-found -o jsonpath='{.spec.controllerName}')" || fail "cannot read the GatewayClass"
case "$class" in ""|openshift.io/gateway-controller/v1) ;; *) fail "GatewayClass openshift-default belongs to $class. Nothing is changed";; esac
kuadrant="$(oc get kuadrant -A -o jsonpath='{.items[*].metadata.namespace}')" || fail "cannot read Kuadrant"
case "$kuadrant" in ""|"$KNS") ;; *) fail "Kuadrant is already in: $kuadrant. It must be in $KNS, once. Nothing is changed";; esac
# Authorino. The guide names the first trust file; without that volume the copy of the account is used.
AUTHSVC=authorino-authorino-authorization CERT=authorino-server-cert
CA1=/etc/ssl/certs/openshift-service-ca/service-ca-bundle.crt CA2=/var/run/secrets/kubernetes.io/serviceaccount/service-ca.crt
known="$(oc get crd authorinos.operator.authorino.kuadrant.io --ignore-not-found -o name)" || fail "cannot read the cluster. Nothing is changed"
authorino_conflict() {   # prints what somebody else has set and this installer would replace. 1: cannot read
  local note cert secret name env
  note="$(oc get service $AUTHSVC -n $KNS --ignore-not-found -o jsonpath='{.metadata.annotations.service\.beta\.openshift\.io/serving-cert-secret-name}')" || return 1
  cert="$(oc get authorino authorino -n $KNS --ignore-not-found -o jsonpath='{.spec.listener.tls.certSecretRef.name}')" || return 1
  secret="$(oc get secret $CERT -n $KNS --ignore-not-found -o name)" || return 1
  case "$note" in ""|$CERT) ;; *) echo "its Service has certificate $note";; esac
  case "$cert" in ""|$CERT) ;; *) echo "it uses certificate $cert";; esac
  [ -z "$secret" ] || [ -n "$note" ] || echo "Secret $CERT is there, but does not belong to its Service"
  for name in SSL_CERT_FILE REQUESTS_CA_BUNDLE; do
    env="$(oc get deployment authorino -n $KNS --ignore-not-found -o jsonpath='{range .spec.template.spec.containers[0].env[?(@.name=="'$name'")]}set:{.value}{end}')" || return 1
    case "$env" in ""|set:$CA1|set:$CA2) ;; *) echo "it has its own $name";; esac
  done
}
tls=""
if [ -n "$known" ]; then
  tls="$(oc get authorino authorino -n $KNS --ignore-not-found -o jsonpath='{.spec.listener.tls.enabled}')" || fail "cannot read Authorino. Nothing is changed"
  conflict="$(authorino_conflict)" || fail "cannot read the settings of Authorino. Nothing is changed"
  [ -z "$conflict" ] || fail "Authorino is set up by somebody else: ${conflict//$'\n'/, }. Nothing is changed"
fi
if [ "$tls" != true ]; then   # switching TLS on cuts off gateways that use Authorino without it
  used="$(oc get authpolicies.kuadrant.io -A -o name)" || fail "cannot read the AuthPolicies. Nothing is changed"
  [ -z "$used" ] || fail "other gateways of this cluster use Authorino without TLS. Nothing is changed"
fi

# ---- namespaces, gateway controller, monitoring ------------------------------------------------------------------
echo "== namespaces and gateway controller"
oc apply -f $F/namespaces.yaml
[ -n "$class" ] || oc apply -f $F/gatewayclass.yaml
wait_oc "the gateway controller" 600 oc wait gatewayclass/openshift-default --for=condition=Accepted

echo "== monitoring of user workloads (without it the gateway reports Degraded)"
cm="$(oc get configmap cluster-monitoring-config -n openshift-monitoring --ignore-not-found -o json)" || fail "cannot read the monitoring settings"
new="$(python3 -c '
import json, sys, yaml
cm = json.loads(sys.stdin.read().strip() or "{}")
config = yaml.safe_load(cm.get("data", {}).get("config.yaml") or "{}") or {}
if config.get("enableUserWorkload") is not True:   # the other settings stay
    config["enableUserWorkload"] = True
    new = cm or {"apiVersion": "v1", "kind": "ConfigMap", "metadata": {"name": "cluster-monitoring-config", "namespace": "openshift-monitoring"}}
    new.setdefault("data", {})["config.yaml"] = yaml.safe_dump(config)
    print(json.dumps(new))' <<<"$cm" 2>/dev/null)" || fail "the monitoring settings cannot be understood. They are left as they are"
if [ -z "$new" ]; then echo "already on"
elif [ -z "$cm" ]; then oc create -f - <<<"$new"
else oc replace -f - <<<"$new"; fi   # carries the version that was read, so a change in between is an error
wait_for "the monitoring of user workloads" 40 oc get statefulset prometheus-user-workload -n openshift-user-workload-monitoring

# ---- database ----------------------------------------------------------------------------------------------------
echo "== database"
password="$(oc get secret maas-postgres -n $INFRA --ignore-not-found -o jsonpath='{.data.password}' | base64 -d)" || fail "cannot read the password of the database"
make_secret() {   # $1 name, $2 stringData. Through standard input, and the answer is not shown
  printf '{"apiVersion":"v1","kind":"Secret","type":"Opaque","metadata":{"name":"%s","namespace":"%s","labels":{"app.kubernetes.io/managed-by":"dust-install"}},"stringData":%s}' "$1" "$INFRA" "$2" \
    | oc create -f - >/dev/null 2>&1 || fail "could not write Secret $1"
  echo "Secret $1: written"
}
if [ -z "$password" ]; then
  left="$(oc get secret/maas-db-config pvc/maas-postgres -n $INFRA --ignore-not-found -o name)" || fail "cannot read the database"
  [ -z "$left" ] || {
    echo "Secret maas-postgres in $INFRA is gone, but these are still there: ${left//$'\n'/ }"
    echo "First try to get the password back: from a backup of that Secret, or from DB_CONNECTION_URL in Secret maas-db-config."
    echo "Only if that is not possible: deleting them erases the record of every gateway key, for good. All keys stop working and new ones must be made."
    fail "the password of the database is missing. Nothing of it is changed"; }
  password="$(openssl rand -hex 24)"; [ ${#password} = 48 ] || fail "could not make a password"
  make_secret maas-postgres '{"user":"maas","password":"'"$password"'"}'
fi
[ -n "$(oc get secret maas-db-config -n $INFRA --ignore-not-found -o name)" ] \
  || make_secret maas-db-config '{"DB_CONNECTION_URL":"postgresql://maas:'"$password"'@maas-postgres.'$INFRA'.svc:5432/maas?sslmode=require"}'
unset password
oc apply -f $F/database.yaml
wait_oc "the database" 600 oc rollout status deployment/maas-postgres -n $INFRA

# ---- gateway -----------------------------------------------------------------------------------------------------
echo "== gateway"
oc apply -f $F/gateway.yaml
wait_oc "the gateway" 900 oc wait gateway.gateway.networking.k8s.io/$GW -n $GWNS --for=condition=Programmed
inside_only() {   # every Service in front of the gateway's pods, and every Route to one of them. OpenShift can make a Route by itself
  local services routes open
  services="$(oc get services -n $GWNS -o json)" || fail "cannot read the Services, so it is not known whether the gateway can be reached from outside"
  routes="$(oc get routes.route.openshift.io -n $GWNS -o json)" || fail "cannot read the Routes, so it is not known whether the gateway can be reached from outside"
  open="$(printf '%s\n%s\n' "$services" "$routes" | python3 -c '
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
        print("Route " + r["metadata"]["name"])' $GW $SVC)" || fail "the Services and Routes cannot be understood, so it is not known whether the gateway can be reached from outside"
  [ -z "$open" ] && return 0
  echo "The gateway is still running. Remove what opens it, or close the gateway: oc delete gateway.gateway.networking.k8s.io $GW -n $GWNS"
  fail "the gateway can be reached from outside: ${open//$'\n'/, }"
}
inside_only

# ---- policies and key check --------------------------------------------------------------------------------------
echo "== Kuadrant and Authorino"
[ -n "$kuadrant" ] || oc apply -f $F/kuadrant.yaml
within "Kuadrant" scripts/kuadrant-ready.sh || fail "Kuadrant is not ready, so no policy would be applied"
wait_for "Authorino" 20 oc get deployment/authorino service/$AUTHSVC -n $KNS
conflict="$(authorino_conflict)" || fail "cannot read the settings of Authorino. They are left as they are"
[ -z "$conflict" ] || fail "Authorino is set up by somebody else: ${conflict//$'\n'/, }. It is left as it is"
oc annotate service $AUTHSVC -n $KNS service.beta.openshift.io/serving-cert-secret-name=$CERT --overwrite
wait_for "the certificate of Authorino" 20 oc get secret $CERT -n $KNS
oc patch authorino authorino -n $KNS --type merge -p '{"spec":{"listener":{"tls":{"enabled":true,"certSecretRef":{"name":"'$CERT'"}}}}}'
mounts="$(oc get deployment authorino -n $KNS -o jsonpath='{.spec.template.spec.containers[0].volumeMounts[*].mountPath}')" || fail "cannot read Authorino"
case " $mounts " in *" ${CA1%/*} "*) ca=$CA1;; *) ca=$CA2;; esac
oc set env deployment/authorino -n $KNS SSL_CERT_FILE=$ca REQUESTS_CA_BUNDLE=$ca
wait_oc "Authorino" 300 oc rollout status deployment/authorino -n $KNS
authorino_ok() {
  local now
  now="$(oc get authorino authorino -n $KNS -o jsonpath='{.spec.listener.tls.enabled}') $(oc get deployment authorino -n $KNS -o jsonpath='{.spec.template.spec.containers[0].env[?(@.name=="SSL_CERT_FILE")].value}')"
  [ "$now" = "true $ca" ] || fail "the TLS settings of Authorino did not stay: $now"
}
authorino_ok

# ---- Models-as-a-Service -----------------------------------------------------------------------------------------
echo "== Models-as-a-Service"
within "OpenShift AI" scripts/rhoai-enable.sh gitops/platform/rhoai/dsc-gateway.yaml || {
  # the database lets in only pods with the label app.kubernetes.io/name=maas-api
  echo "pods in $INFRA:"; oc get pods -n $INFRA --show-labels || true
  fail "OpenShift AI is not ready with the model gateway"; }
maas_ready() { [ "$(oc get datasciencecluster -o jsonpath='{.items[0].status.conditions[?(@.type=="ModelsAsAServiceReady")].status}')" = True ]; }
wait_for "Models-as-a-Service" 40 maas_ready
inside_only; authorino_ok   # still so, now that the operators have done their work
echo "the model gateway is ready: https://$SVC.$GWNS.svc.cluster.local"
