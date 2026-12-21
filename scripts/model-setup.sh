#!/usr/bin/env bash
# model-setup.sh : the step secrets. The namespaces and accounts of the gateway key, its three empty Secrets, and the
# models behind the gateway. The provider keys are written by install.sh, not here. Safe to repeat.
set -euo pipefail
cd "$(dirname "$0")/.."
KEYNS=models-as-a-service W="${GATEWAY_WAIT_S:-15}"
fail() { echo "FAILED: $*"; exit 1; }

oc apply -f gitops/platform/model/accounts.yaml
for ns in dust-model dust-app; do
  oc create configmap model-key-code -n $ns --from-file=gitops/platform/model/model-key.py --dry-run=client -o yaml | oc apply -f -
done
for s in advisor-model advisor-model-next advisor-model-previous; do   # never over one that is there: it can hold a key
  there="$(oc get secret $s -n dust-app --ignore-not-found -o name)" || fail "cannot read Secret $s in dust-app"
  [ -n "$there" ] || oc create secret generic $s -n dust-app
done

names=""; [ -z "${MAIN_HOST:-}" ] || names=dust-main
[ -z "$names" ] || [ -z "${SECOND_HOST:-}" ] || names="$names dust-second"
oc create configmap dust-models -n dust-model --from-literal=names="$names" --dry-run=client -o yaml | oc apply -f -
KINDS="externalproviders.inference.opendatahub.io externalmodels.inference.opendatahub.io maasmodelrefs.maas.opendatahub.io"
for n in dust-main dust-second; do   # a model that was taken out of install.env
  case " $names " in *" $n "*) continue;; esac
  for k in maasmodelrefs.maas.opendatahub.io externalmodels.inference.opendatahub.io externalproviders.inference.opendatahub.io; do
    oc delete "$k" "$n" -n $KEYNS --ignore-not-found
  done
done
if [ -z "$names" ]; then
  oc delete maassubscriptions.maas.opendatahub.io,maasauthpolicies.maas.opendatahub.io dust -n $KEYNS --ignore-not-found
  echo "no model is set in install.env, so the assistant will not be ready"; exit 0
fi
for n in $names; do
  [ -n "$(oc get secret "maas-upstream-${n#dust-}" -n $KEYNS --ignore-not-found -o name)" ] || fail "Secret maas-upstream-${n#dust-} is missing. Run ./install.sh --step secrets"
done
python3 scripts/model-objects.py | oc apply -f -

ready() {   # $1 model: every one of its objects says Ready
  local k state
  for k in $KINDS; do
    state="$(oc get "$k" "$1" -n $KEYNS -o jsonpath='{.status.phase}/{.status.conditions[?(@.type=="Ready")].status}' 2>/dev/null)" || return 1
    case "$state" in Ready/*|*/True) ;; *) return 1;; esac
  done
}
for n in $names; do
  for i in $(seq 1 20); do
    ready "$n" && { echo "$n: ready"; break; }
    [ "$i" != 20 ] || { echo "$n is not ready:"; for k in $KINDS; do oc get "$k" "$n" -n $KEYNS || true; done; fail "the gateway does not take model $n"; }
    echo "$(date +%T) waiting for model $n ($i/20)"; sleep "$W"
  done
done
