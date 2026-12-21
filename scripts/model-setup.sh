#!/usr/bin/env bash
# model-setup.sh : the step secrets. The namespaces and accounts of the gateway key, its three empty Secrets, and the
# models behind the gateway. The provider keys are written by install.sh, not here. Safe to repeat.
# Things with the same names that this installer did not make stop it before anything is written.
set -euo pipefail
cd "$(dirname "$0")/.."
. scripts/owner.sh
KEYNS=models-as-a-service W="${GATEWAY_WAIT_S:-15}" F=gitops/platform/model/accounts.yaml OURS=app.kubernetes.io/managed-by=dust-install
PROVIDERS=externalproviders.inference.opendatahub.io MODELS=externalmodels.inference.opendatahub.io REFS=maasmodelrefs.maas.opendatahub.io
SECRETS="advisor-model advisor-model-next advisor-model-previous"
names="" providers="" keys=""
for n in main second; do
  host="$(tr a-z A-Z <<<"$n")_HOST" id="$(tr a-z A-Z <<<"$n")_ID"
  [ -n "${!host:-}" ] && { [ $n = main ] || [ -n "$names" ]; } || continue
  names="$names dust-$n" providers="$providers dust-$n-${!id}" keys="$keys maas-upstream-$n-${!id}"
done
names="${names# }"

# ---- look first --------------------------------------------------------------------------------------------------
models="$(python3 scripts/model-objects.py)" || fail "cannot make the objects of the models"
objects="$(objects_of $F && objects_of - <<<"$models")" || fail "cannot read the objects of this step"
for s in $SECRETS; do objects="$objects"$'\n'"secret/$s dust-app"; done
for k in $keys; do objects="$objects"$'\n'"secret/$k $KEYNS"; done
for n in dust-main dust-second; do objects="$objects"$'\n'"$MODELS/$n $KEYNS"$'\n'"$REFS/$n $KEYNS"; done   # also one that is to go
objects="$objects
configmap/model-key-code dust-model
configmap/model-key-code dust-app
configmap/dust-models dust-model
maassubscriptions.maas.opendatahub.io/dust $KEYNS
maasauthpolicies.maas.opendatahub.io/dust $KEYNS"
own_only <<<"$objects"
for k in $keys; do
  [ -n "$(oc get secret "$k" -n $KEYNS --ignore-not-found -o name)" ] || fail "Secret $k is missing. Run ./install.sh"
done

# ---- accounts, Secrets, code of the Jobs -------------------------------------------------------------------------
oc apply -f $F
config() {   # $1 name, $2 namespace, $3 where the content comes from. With our label, so that the next run knows it
  oc create configmap "$1" -n "$2" "$3" --dry-run=client -o json \
    | jq '.metadata.labels = {"app.kubernetes.io/managed-by": "dust-install"}' | oc apply -f -
}
for ns in dust-model dust-app; do config model-key-code $ns --from-file=gitops/platform/model/model-key.py; done
for s in $SECRETS; do   # never over one that is there: it can hold a key
  there="$(oc get secret "$s" -n dust-app --ignore-not-found -o name)" || fail "cannot read Secret $s in dust-app"
  [ -n "$there" ] || oc create -f - <<<'{"apiVersion":"v1","kind":"Secret","type":"Opaque","metadata":{"name":"'"$s"'","namespace":"dust-app","labels":{"app.kubernetes.io/managed-by":"dust-install"}}}'
done

# ---- models ------------------------------------------------------------------------------------------------------
config dust-models dust-model --from-literal=names="$names"
if [ -n "$names" ]; then oc apply -f - <<<"$models"
else oc delete maassubscriptions.maas.opendatahub.io,maasauthpolicies.maas.opendatahub.io dust -n $KEYNS --ignore-not-found; fi
for n in dust-main dust-second; do   # a model that was taken out of install.env
  case " $names " in *" $n "*) continue;; esac
  oc delete $REFS "$n" -n $KEYNS --ignore-not-found
  oc delete $MODELS "$n" -n $KEYNS --ignore-not-found
done
parts=""   # every one of them must say Ready
for n in $providers; do parts="$parts $PROVIDERS/$n"; done
for n in $names; do parts="$parts $MODELS/$n $REFS/$n"; done
ready() {
  local state
  for NOT in $parts; do
    state="$(oc get "$NOT" -n $KEYNS -o jsonpath='{.status.phase}/{.status.conditions[?(@.type=="Ready")].status}' 2>/dev/null)" || return 1
    case "$state" in Ready/*|*/True) ;; *) return 1;; esac
  done
}
if [ -n "$names" ]; then
  for i in $(seq 1 20); do
    ready && { echo "ready: $names"; break; }
    [ "$i" != 20 ] || fail "the gateway does not take the models: $NOT is not ready"
    echo "$(date +%T) waiting for the models ($i/20)"; sleep "$W"
  done
else echo "no model is set in install.env, so the assistant will not be ready"; fi

# ---- addresses that are not used any more, with their keys. Only now, when the models use the new ones ------------
drop_old() {   # $1 kind, $2 start of the name, $3 names in use
  local all n
  all="$(oc get "$1" -n $KEYNS -l $OURS -o jsonpath='{range .items[*]}{.metadata.name}{"\n"}{end}')" || fail "cannot list $1"
  for n in $all; do
    [[ "$n" =~ ^$2-(main|second)-[0-9a-f]{10}$ ]] || continue
    case " $3 " in *" $n "*) ;; *) oc delete "$1" "$n" -n $KEYNS;; esac
  done
}
drop_old $PROVIDERS dust "$providers"
drop_old secret maas-upstream "$keys"
