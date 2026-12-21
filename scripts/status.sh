#!/usr/bin/env bash
# status.sh         : the state of each part, before every demo: install, dashboard, gateway and assistant, each apart
# status.sh --call  : also one call to every model, which must ask for a small tool. This costs a few tokens
# It changes nothing in the demo. For the gateway key it starts up to three small Jobs (scripts/model-key.sh status).
# ok, PROBLEM (with what to do), unknown (it could not look or got no clear answer, which does not mean fine) or not yet
# (not installed). It looks at parts. It does not ask the dashboard a question from end to end.
# Ends with 0 when there is no problem and nothing unknown, 1 with a problem, 2 when something is only unknown.
set -uo pipefail
cd "$(dirname "$0")/.."
. scripts/outside.sh
. scripts/ready.sh
. scripts/answers.sh
. scripts/cluster-api.sh
. scripts/closed.sh
CALL="" INSTALLING=""
for a in "$@"; do case "$a" in --call) CALL=call;; --installing) INSTALLING=yes;; *) echo "usage: $0 [--call]" >&2; exit 2;; esac; done
GW=maas-default-gateway GWNS=openshift-ingress SVC=maas-default-gateway-openshift-default KNS=kuadrant-system INFRA=redhat-ai-gateway-infra KEYNS=models-as-a-service
CLIENT=system:serviceaccount:dust-model:dust-model-client   # the one account that may use the models (scripts/model-objects.py)
bad="" dark=""
say() { printf '  %-8s %s\n' "$1" "$2"; case "$1" in PROBLEM) bad=yes;; unknown) dark=yes;; esac; }
is() {   # $1 what, $2 the good state, $3 what to do, $4 where the state is, then what to get with oc
  local what="$1" good="$2" todo="$3" state="jsonpath=there $4" now; shift 4
  [ "$1" != datasciencecluster ] || state="jsonpath={range .items[*]}${state#*=}{end}"   # its name is not ours to know
  if ! now="$(oc get "$@" --ignore-not-found -o "$state" 2>/dev/null)"; then say unknown "$what: cannot be read"; return; fi
  case "$now" in
    "there $good") say ok "$what";;
    "") say PROBLEM "$what: not there. $todo";;
    "there "|"there Unknown") say unknown "$what: it is there, but does not say how it is";;
    *) say PROBLEM "$what: ${now#there }. $todo";;
  esac
}
condition() { printf '{.status.conditions[?(@.type=="%s")].status}' "$1"; }
AVAILABLE="$(condition Available)" READY="$(condition Ready)"

if [ -z "$INSTALLING" ]; then
  echo "Install"
  for part in base gateway; do
    app=dust; [ $part = base ] || app=dust-gateway
    is "application $app" Succeeded "Look at it in Argo CD, then run ./install.sh" '{.status.operationState.phase}' application $app -n openshift-gitops
  done
  if left="$(oc get clusterrolebindings -o name 2>/dev/null)"; then
    left="$(sed -nE 's#^[^/]*/(dust-installer-(base|gateway|again))$#\1#p' <<<"$left" | tr '\n' ' ')"   # the three that the installer makes
    if [ -z "$left" ]; then say ok "the installer has no admin right"
    else say PROBLEM "the installer still is cluster admin. When no install runs: oc delete clusterrolebinding ${left% }"; fi
  else say unknown "admin right of the installer: cannot be read"; fi
fi

echo "Dashboard"
is "OpenShift AI" True "Run ./install.sh --step rhoai" "$READY" datasciencecluster
is "model registry" True "Run ./install.sh --step rhoai" "$AVAILABLE" modelregistries.modelregistry.opendatahub.io dust-model-registry -n rhoai-model-registries
is "guide" True "Run ./install.sh --step showroom" "$AVAILABLE" deployment showroom -n dust-showroom
is "tool server" True "Run ./install.sh --step demo" "$AVAILABLE" deployment tools -n dust-app
is "advisor service" True "Run ./install.sh --step demo" "$AVAILABLE" deployment advisor -n dust-app
is "sign-in proxy" True "Run ./install.sh --step demo" "$AVAILABLE" deployment sign-in -n dust-app
answers; case $? in
  0) say ok "the advisor service answers with data of the tool server";;
  1) say PROBLEM "the advisor service gets no data from the tool server. See: oc logs deployment/advisor -n dust-app -c advisor";;
  *) say unknown "whether the advisor service gets data from the tool server: it cannot be asked";;
esac
if ! there="$(oc get route advisor -n dust-app --ignore-not-found -o name 2>/dev/null)"; then say unknown "address of the dashboard: cannot be read"
elif [ -z "$there" ]; then say PROBLEM "the dashboard has no address. Run ./install.sh --step demo"
else say ok "the dashboard has an address"; fi
if ! others="$(other_policies)"; then say unknown "network policies in dust-app: cannot be read"
elif [ -n "$others" ]; then say PROBLEM "other network policies in dust-app could let somebody in without a sign-in: ${others% }"
else say ok "no other network policies are in dust-app"; fi
api_is() {   # $1 what, $2 namespace, $3 policy, $4 step: whether the policy names the servers of the cluster's API as they are now
  local now
  if ! now="$(oc get networkpolicy "$3" -n "$2" --ignore-not-found -o jsonpath='there {range .spec.egress[*].to[*]}{.ipBlock.cidr}{" "}{end}' 2>/dev/null)" || [ -z "$servers" ]; then say unknown "$1: whether it reaches the cluster's API"
  elif [ -z "$now" ]; then say PROBLEM "$1: its network policy is not there. Run ./install.sh --step $4"
  elif [ "$(tr ' ' '\n' <<<"${now#there }" | grep . | LC_ALL=C sort)" = "$servers" ]; then say ok "$1: may reach the servers of the cluster's API"
  else say PROBLEM "$1: the cluster's API has other addresses than at the install, so it cannot be asked. Run ./install.sh --step $4"; fi
}
servers="$(api_servers)" || servers=""
api_is "advisor service" dust-app advisor demo

echo "Gateway"
again="Run ./install.sh --step gateway"
is "gateway" True "$again" "$(condition Programmed)" gateway.gateway.networking.k8s.io $GW -n $GWNS
is "Kuadrant (the policies)" True "$again" "$READY" kuadrant kuadrant -n $KNS
is "Authorino (the key check)" True "$again" "$AVAILABLE" deployment authorino -n $KNS
is "database of the keys" True "See: oc get pods -n $INFRA" "$AVAILABLE" deployment maas-postgres -n $INFRA
is "Models-as-a-Service" True "$again" "$(condition ModelsAsAServiceReady)" datasciencecluster
if ! open="$(ways_in 2>/dev/null)"; then say unknown "whether the gateway can be reached from outside: cannot be read"
elif [ -n "$open" ]; then say PROBLEM "the gateway can be reached from outside, or its Service is missing: ${open//$'\n'/, }"
else say ok "no way in from outside: looked at Service $SVC, Services that select the gateway by its name, and Routes to them"; fi
# Each gateway pod loads the policy plugin once, when it starts, and counts its settings in one statistic.
if ! pods="$(oc get pods -n $GWNS -l gateway.networking.k8s.io/gateway-name=$GW -o jsonpath='{range .items[*]}{.metadata.name}{"\n"}{end}' 2>/dev/null)"; then say unknown "pods of the gateway: cannot be read"
elif [ -z "$pods" ]; then say PROBLEM "the gateway has no pod. $again"
else
  for p in $pods; do
    if ! stats="$(oc exec -n $GWNS "$p" -- pilot-agent request GET 'stats?filter=wasmcustom.kuadrant.configs' </dev/null 2>/dev/null)"; then say unknown "policies in gateway pod $p: cannot be read"
    else
      loaded="$(sed -nE 's/^wasmcustom\.kuadrant\.configs: ([0-9]+)[[:space:]]*$/\1/p' <<<"$stats")"
      case "$loaded" in
        0) say PROBLEM "gateway pod $p has not loaded the policies. A new pod can help: oc delete pod $p -n $GWNS";;
        [1-9]|[1-9][0-9]|[1-9][0-9][0-9]) say ok "policies are loaded in gateway pod $p";;
        *) say unknown "policies in gateway pod $p: its statistic is missing or not clear";;
      esac
    fi
  done
fi

echo "Assistant"
if ! names="$(oc get configmap dust-models -n dust-model --ignore-not-found -o jsonpath='there {.data.names}' 2>/dev/null)"; then say unknown "models: cannot be read"
elif [ -z "$names" ]; then say PROBLEM "the models are not set up. Run ./install.sh"
elif [ "$names" = "there " ]; then say "not yet" "no model is set in install.env, so the assistant is not ready"
else
  names="${names#there }"
  for ns in dust-app dust-model; do api_is "Jobs of the key in $ns" $ns model-key secrets; done
  for n in $names; do
    for kind in externalmodels.inference.opendatahub.io maasmodelrefs.maas.opendatahub.io; do
      if ! now="$(oc get $kind "$n" -n $KEYNS --ignore-not-found -o jsonpath="$READY_STATE" 2>/dev/null)"; then say unknown "${kind%%.*} $n: cannot be read"; continue; fi
      is_ready "$now"
      case $? in
        0) say ok "${kind%%.*} $n";;
        2) say unknown "${kind%%.*} $n: it is there, but does not say how it is";;
        *) now="${now#there }"; say PROBLEM "${kind%%.*} $n: ${now:-not there}. Run ./install.sh --step secrets";;
      esac
    done
  done
  # Policy and subscription as they are set: for our account alone, and naming each model in its namespace. Whether a call
  # is then allowed only a call shows.
  for kind in maasauthpolicies:policy:subjects maassubscriptions:subscription:owner; do
    IFS=: read -r kind what who <<<"$kind"
    if ! has="$(oc get $kind.maas.opendatahub.io dust -n $KEYNS --ignore-not-found -o jsonpath="there {.spec.$who.users[*]}|{.spec.$who.groups[*]}|{range .spec.modelRefs[*]}{.namespace}/{.name} {end}" 2>/dev/null)"; then say unknown "$what: cannot be read"; continue; fi
    if [ -z "$has" ]; then say PROBLEM "$what: not there. Run ./install.sh --step secrets"; continue; fi
    IFS='|' read -r users groups refs <<<"${has#there }"
    if [ "$users" = "$CLIENT" ] && [ -z "$groups" ]; then say ok "$what: set for the account of the key alone"
    else say PROBLEM "$what: set for other accounts than $CLIENT alone. Run ./install.sh --step secrets"; fi
    for n in $names; do
      case " $refs" in *" $KEYNS/$n "*) say ok "$what: names $n";; *) say PROBLEM "$what: does not name $n in $KEYNS. Run ./install.sh --step secrets";; esac
    done
  done
  out="$(scripts/model-key.sh status $CALL 2>&1)"; rc=$?
  while IFS= read -r line; do
    case "$line" in "ok: "*|"PROBLEM: "*|"unknown: "*) say "${line%%: *}" "${line#*: }";; esac
  done <<<"$out"
  if [ $rc != 0 ]; then say unknown "gateway key: $(tail -n 1 <<<"$out")"
  elif ! grep -qE '^(PROBLEM|unknown): ' <<<"$out"; then   # then every check must have said ok
    need=("gateway key" "model list")
    for n in $names; do need+=("name $n"); [ -z "$CALL" ] || need+=("call $n"); done
    for n in "${need[@]}"; do case $'\n'"$out" in *$'\n'"ok: $n: "*) ;; *) say unknown "$n: the check gave no result";; esac; done
  fi
fi

echo
if [ -n "$bad" ]; then echo "There are problems, see above."; exit 1; fi
if [ -n "$dark" ]; then echo "No problem was found, but not everything could be looked at."; exit 2; fi
echo "Every check above passed. They look at the parts one by one, not at a question asked in the dashboard."
[ -n "$CALL" ] || echo "No model was called. To do that too: scripts/status.sh --call"
