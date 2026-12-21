#!/usr/bin/env bash
# gateway-enable.sh : the model gateway of OpenShift AI and what it needs, in the order it needs it. Safe to repeat.
# Things with the same names that this installer did not make are left alone and stop it before anything is written.
{ set +xva; } 2>/dev/null   # it handles the password of the database
set -euo pipefail
unset password
cd "$(dirname "$0")/.."
F=gitops/platform/gateway INFRA=redhat-ai-gateway-infra GWNS=openshift-ingress GW=maas-default-gateway KNS=kuadrant-system
SVC=$GW-openshift-default W="${GATEWAY_WAIT_S:-15}"
fail() { echo "FAILED: $*"; exit 1; }
wait_for() {   # $1 what, $2 tries, then the command
  local what="$1" n="$2" i; shift 2
  for i in $(seq 1 "$n"); do "$@" >/dev/null 2>&1 && return 0; echo "$(date +%T) waiting for $what ($i/$n)"; sleep "$W"; done
  fail "$what: not there after $((n * W / 60)) minutes"
}

# ---- look first --------------------------------------------------------------------------------------------------
for o in "gateway.gateway.networking.k8s.io/$GW $GWNS" "configmap/$GW-config $GWNS" "secret/maas-db-config $INFRA" "secret/maas-postgres $INFRA" \
         "pvc/maas-postgres $INFRA" "configmap/maas-postgres-config $INFRA" "deployment/maas-postgres $INFRA" "service/maas-postgres $INFRA"; do
  read -r name ns <<<"$o"
  owner="$(oc get "$name" -n "$ns" --ignore-not-found -o jsonpath='there {.metadata.labels.app\.kubernetes\.io/managed-by}')" || fail "cannot read $name in $ns"
  case "$owner" in ""|"there dust-install") ;; *) fail "$name in $ns was not made by this installer. Nothing is changed";; esac
done
class="$(oc get gatewayclass openshift-default --ignore-not-found -o jsonpath='{.spec.controllerName}')" || fail "cannot read the GatewayClass"
case "$class" in ""|openshift.io/gateway-controller/v1) ;; *) fail "GatewayClass openshift-default belongs to $class. Nothing is changed";; esac
kuadrant="$(oc get kuadrant -A -o jsonpath='{.items[*].metadata.namespace}')" || fail "cannot read Kuadrant"
case "$kuadrant" in ""|"$KNS") ;; *) fail "Kuadrant is already in: $kuadrant. It must be in $KNS, once. Nothing is changed";; esac
tls="" known="$(oc get crd authorinos.operator.authorino.kuadrant.io --ignore-not-found -o name)" || fail "cannot read the cluster"
[ -z "$known" ] || tls="$(oc get authorino authorino -n $KNS --ignore-not-found -o jsonpath='{.spec.listener.tls.enabled}')" || fail "cannot read Authorino"
if [ "$tls" != true ]; then   # switching TLS on cuts off gateways that use Authorino without it
  used="$(oc get authpolicies.kuadrant.io -A -o name)" || fail "cannot read the AuthPolicies"
  [ -z "$used" ] || fail "other gateways of this cluster use Authorino without TLS. Nothing is changed"
fi

# ---- namespaces, gateway controller, monitoring ------------------------------------------------------------------
echo "== namespaces and gateway controller"
oc apply -f $F/namespaces.yaml
[ -n "$class" ] || oc apply -f $F/gatewayclass.yaml
oc wait gatewayclass/openshift-default --for=condition=Accepted --timeout=600s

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
  [ -z "$left" ] || fail "the password of the database is lost, but these are still there: ${left//$'\n'/ }. Delete them, then make a new gateway key"
  password="$(openssl rand -hex 24)"; [ ${#password} = 48 ] || fail "could not make a password"
  make_secret maas-postgres '{"user":"maas","password":"'"$password"'"}'
fi
[ -n "$(oc get secret maas-db-config -n $INFRA --ignore-not-found -o name)" ] \
  || make_secret maas-db-config '{"DB_CONNECTION_URL":"postgresql://maas:'"$password"'@maas-postgres.'$INFRA'.svc:5432/maas?sslmode=require"}'
unset password
oc apply -f $F/database.yaml
oc rollout status deployment/maas-postgres -n $INFRA --timeout=600s

# ---- gateway -----------------------------------------------------------------------------------------------------
echo "== gateway"
oc apply -f $F/gateway.yaml
oc wait gateway.gateway.networking.k8s.io/$GW -n $GWNS --for=condition=Programmed --timeout=900s
inside_only() {   # OpenShift can make a Route for a gateway by itself
  local type routes
  type="$(oc get service $SVC -n $GWNS -o jsonpath='{.spec.type}')" || fail "cannot read the Service of the gateway"
  [ "$type" = ClusterIP ] || fail "the gateway can be reached from outside: its Service is $type"
  routes="$(oc get routes.route.openshift.io -n $GWNS -o jsonpath='{range .items[*]}{.metadata.name} {.spec.to.name}{"\n"}{end}')" || fail "cannot read the Routes"
  routes="$(awk -v s=$SVC '$2 == s {print $1}' <<<"$routes")"
  [ -z "$routes" ] || fail "the gateway can be reached from outside through Route: $routes"
}
inside_only

# ---- policies and key check --------------------------------------------------------------------------------------
echo "== Kuadrant and Authorino"
[ -n "$kuadrant" ] || oc apply -f $F/kuadrant.yaml
scripts/kuadrant-ready.sh || fail "Kuadrant is not ready, so no policy would be applied"
AUTHSVC=authorino-authorino-authorization
wait_for "Authorino" 20 oc get deployment/authorino service/$AUTHSVC -n $KNS
oc annotate service $AUTHSVC -n $KNS service.beta.openshift.io/serving-cert-secret-name=authorino-server-cert --overwrite
wait_for "the certificate of Authorino" 20 oc get secret authorino-server-cert -n $KNS
oc patch authorino authorino -n $KNS --type merge -p '{"spec":{"listener":{"tls":{"enabled":true,"certSecretRef":{"name":"authorino-server-cert"}}}}}'
# Authorino asks the key service over TLS. The guide names the first file; without that volume the account's own copy is used.
ca=/etc/ssl/certs/openshift-service-ca/service-ca-bundle.crt
mounts="$(oc get deployment authorino -n $KNS -o jsonpath='{.spec.template.spec.containers[0].volumeMounts[*].mountPath}')" || fail "cannot read Authorino"
case " $mounts " in *" ${ca%/*} "*) ;; *) ca=/var/run/secrets/kubernetes.io/serviceaccount/service-ca.crt;; esac
oc set env deployment/authorino -n $KNS SSL_CERT_FILE=$ca REQUESTS_CA_BUNDLE=$ca
oc rollout status deployment/authorino -n $KNS --timeout=300s
authorino_ok() {
  local now
  now="$(oc get authorino authorino -n $KNS -o jsonpath='{.spec.listener.tls.enabled}') $(oc get deployment authorino -n $KNS -o jsonpath='{.spec.template.spec.containers[0].env[?(@.name=="SSL_CERT_FILE")].value}')"
  [ "$now" = "true $ca" ] || fail "the TLS settings of Authorino did not stay: $now"
}
authorino_ok

# ---- Models-as-a-Service -----------------------------------------------------------------------------------------
echo "== Models-as-a-Service"
scripts/rhoai-enable.sh gitops/platform/rhoai/dsc-gateway.yaml || {
  # the database lets in only pods with the label app.kubernetes.io/name=maas-api
  echo "pods in $INFRA:"; oc get pods -n $INFRA --show-labels || true
  fail "OpenShift AI is not ready with the model gateway"; }
maas_ready() { [ "$(oc get datasciencecluster -o jsonpath='{.items[0].status.conditions[?(@.type=="ModelsAsAServiceReady")].status}')" = True ]; }
wait_for "Models-as-a-Service" 40 maas_ready
inside_only; authorino_ok   # still so, now that the operators have done their work
echo "the model gateway is ready: https://$SVC.$GWNS.svc.cluster.local"
