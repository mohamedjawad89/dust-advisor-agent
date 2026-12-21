#!/usr/bin/env bash
# status.sh         : what works and what does not, before every demo: install, dashboard, gateway and assistant, each apart
# status.sh --call  : also one call to every model with a small tool. This costs a few tokens
# It changes nothing in the demo. For the gateway key it starts up to three small Jobs (scripts/model-key.sh status).
# ok, PROBLEM (with what to do), unknown (it could not look, which does not mean fine) or not yet (not installed).
# Ends with 0 when there is no problem and nothing unknown, 1 with a problem, 2 when something is only unknown.
set -uo pipefail
cd "$(dirname "$0")/.."
. scripts/outside.sh
CALL="" INSTALLING=""
for a in "$@"; do case "$a" in --call) CALL=call;; --installing) INSTALLING=yes;; *) echo "usage: $0 [--call]" >&2; exit 2;; esac; done
GW=maas-default-gateway GWNS=openshift-ingress SVC=maas-default-gateway-openshift-default KNS=kuadrant-system INFRA=redhat-ai-gateway-infra KEYNS=models-as-a-service
bad="" dark=""
say() { printf '  %-8s %s\n' "$1" "$2"; case "$1" in PROBLEM) bad=yes;; unknown) dark=yes;; esac; }
is() {   # $1 what, $2 the good answer, $3 what to do, then what to ask with oc get
  local what="$1" good="$2" todo="$3" now; shift 3
  if ! now="$(oc get "$@" --ignore-not-found 2>/dev/null)"; then say unknown "$what: cannot be read"
  elif [ "$now" = "$good" ]; then say ok "$what"
  else say PROBLEM "$what: ${now:-not there, or without a state}. $todo"; fi
}
AVAILABLE='jsonpath={.status.conditions[?(@.type=="Available")].status}' READY='jsonpath={.status.conditions[?(@.type=="Ready")].status}'

if [ -z "$INSTALLING" ]; then
  echo "Install"
  for part in base gateway; do
    app=dust; [ $part = base ] || app=dust-gateway
    is "application $app" Succeeded "Look at it in Argo CD, then run ./install.sh" application $app -n openshift-gitops -o 'jsonpath={.status.operationState.phase}'
  done
  if left="$(oc get clusterrolebindings -o name 2>/dev/null)"; then
    left="$(grep -o 'dust-installer-[a-z]*$' <<<"$left" | tr '\n' ' ')" || left=""
    if [ -z "$left" ]; then say ok "the installer has no admin right"
    else say PROBLEM "the installer still is cluster admin. When no install runs: oc delete clusterrolebinding ${left% }"; fi
  else say unknown "admin right of the installer: cannot be read"; fi
fi

echo "Dashboard"
is "OpenShift AI" True "Run ./install.sh --step rhoai" datasciencecluster -o 'jsonpath={.items[*].status.conditions[?(@.type=="Ready")].status}'
is "model registry" True "Run ./install.sh --step rhoai" modelregistries.modelregistry.opendatahub.io dust-model-registry -n rhoai-model-registries -o "$AVAILABLE"
is "guide" True "Run ./install.sh --step showroom" deployment showroom -n dust-showroom -o "$AVAILABLE"
if ! there="$(oc get deployment advisor -n dust-app --ignore-not-found -o name 2>/dev/null)"; then say unknown "dashboard: cannot be read"
elif [ -z "$there" ]; then say "not yet" "dashboard: it is not installed"
else is "dashboard" True "See: oc get pods -n dust-app" deployment advisor -n dust-app -o "$AVAILABLE"; fi

echo "Gateway"
again="Run ./install.sh --step gateway"
is "gateway" True "$again" gateway.gateway.networking.k8s.io $GW -n $GWNS -o 'jsonpath={.status.conditions[?(@.type=="Programmed")].status}'
is "Kuadrant (the policies)" True "$again" kuadrant kuadrant -n $KNS -o "$READY"
is "Authorino (the key check)" True "$again" deployment authorino -n $KNS -o "$AVAILABLE"
is "database of the keys" True "See: oc get pods -n $INFRA" deployment maas-postgres -n $INFRA -o "$AVAILABLE"
is "Models-as-a-Service" True "$again" datasciencecluster -o 'jsonpath={.items[*].status.conditions[?(@.type=="ModelsAsAServiceReady")].status}'
if ! open="$(ways_in 2>/dev/null)"; then say unknown "whether the gateway can be reached from outside: cannot be read"
elif [ -n "$open" ]; then say PROBLEM "the gateway can be reached from outside, or its Service is missing: ${open//$'\n'/, }"
else say ok "the gateway cannot be reached through a Service or Route from outside"; fi
# Each gateway pod loads the policy plugin once, when it starts. One that missed it answers every call with 503.
if ! pods="$(oc get pods -n $GWNS -l gateway.networking.k8s.io/gateway-name=$GW -o jsonpath='{range .items[*]}{.metadata.name}{"\n"}{end}' 2>/dev/null)"; then say unknown "pods of the gateway: cannot be read"
elif [ -z "$pods" ]; then say PROBLEM "the gateway has no pod. $again"
else
  for p in $pods; do
    if ! stats="$(oc exec -n $GWNS "$p" -- pilot-agent request GET 'stats?filter=wasmcustom.kuadrant.configs' </dev/null 2>/dev/null)"; then say unknown "policies in gateway pod $p: cannot be read"
    elif [[ "$stats" =~ configs:\ [1-9] ]]; then say ok "policies are loaded in gateway pod $p"
    else say PROBLEM "gateway pod $p has not loaded the policies and answers 503. A new pod helps: oc delete pod $p -n $GWNS"; fi
  done
fi

echo "Assistant"
if ! names="$(oc get configmap dust-models -n dust-model --ignore-not-found -o jsonpath='there {.data.names}' 2>/dev/null)"; then say unknown "models: cannot be read"
elif [ -z "$names" ]; then say PROBLEM "the models are not set up. Run ./install.sh"
elif [ "$names" = "there " ]; then say "not yet" "no model is set in install.env, so the assistant is not ready"
else
  names="${names#there }"
  for n in $names; do
    for kind in externalmodels.inference.opendatahub.io maasmodelrefs.maas.opendatahub.io; do   # they say it in one way or the other
      if ! now="$(oc get $kind "$n" -n $KEYNS --ignore-not-found -o jsonpath='{.status.phase}/{.status.conditions[?(@.type=="Ready")].status}' 2>/dev/null)"; then say unknown "${kind%%.*} $n: cannot be read"
      else case "$now" in Ready/*|*/True) say ok "${kind%%.*} $n";; *) say PROBLEM "${kind%%.*} $n: ${now:-not there}. Run ./install.sh --step secrets";; esac; fi
    done
    for kind in maasauthpolicies:policy maassubscriptions:subscription; do   # both must name the model, or its calls are refused
      if ! in="$(oc get "${kind%:*}.maas.opendatahub.io" dust -n $KEYNS --ignore-not-found -o jsonpath='{range .spec.modelRefs[*]}{.name} {end}' 2>/dev/null)"; then say unknown "${kind#*:} for $n: cannot be read"
      elif [[ " $in" == *" $n "* ]]; then say ok "the ${kind#*:} allows $n"
      else say PROBLEM "the ${kind#*:} does not name $n, so the gateway refuses it. Run ./install.sh --step secrets"; fi
    done
  done
  out="$(scripts/model-key.sh status $CALL 2>&1)"; rc=$?
  while IFS= read -r line; do
    case "$line" in "ok: "*|"PROBLEM: "*|"unknown: "*) say "${line%%: *}" "${line#*: }";; esac
  done <<<"$out"
  [ $rc = 0 ] || say unknown "gateway key: $(tail -n 1 <<<"$out")"
fi

echo
if [ -n "$bad" ]; then echo "There are problems, see above."; exit 1; fi
if [ -n "$dark" ]; then echo "No problem was found, but not everything could be looked at."; exit 2; fi
echo "Everything that is installed works."
[ -n "$CALL" ] || echo "No model was called. To do that too: scripts/status.sh --call"
