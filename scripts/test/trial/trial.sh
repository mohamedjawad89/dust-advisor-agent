#!/usr/bin/env bash
# The trial of the model gateway on a new cluster, before the demo is installed. Test keys only: they are made here, and
# nobody needs to know them. Needs oc, signed in as a cluster admin, jq, and Python with PyYAML. The gateway must be there.
#   export CLUSTER=https://api.example.com:6443    the cluster that is meant. Every command stops on another one
#   export RESULTS=<folder>                        where calls, logs and verdicts go. Not in this repository. They hold no key
#   trial.sh up       the made-up model service, two test models, and a gateway key made by the usual Job. A call must work
#   trial.sh calls | tls | limit | key             one part, see gateway_check.py. Ends with 0 only when all of it passed
#   trial.sh run      the four parts in this order. Stops at the first one that did not pass
#   trial.sh down     revokes the keys and removes what the trial made. "down leave-keys" when the gateway does not answer
# PYTHON=<path> names another Python. SETTLE=<seconds>: how long a change may take to reach the gateway, 30 if not set.
set -euo pipefail
export LC_ALL=C
cd "$(dirname "$0")/../../.."
PY="${PYTHON:-python3}" SETTLE="${SETTLE:-30}" HERE=scripts/test/trial HOST=trial-model.dust-trial.svc.cluster.local
KEYNS=models-as-a-service INF=inference.opendatahub.io MAAS=maas.opendatahub.io OURS=app.kubernetes.io/managed-by=dust-install
fail() { echo "FAILED: $*"; exit 1; }
address_id() { "$PY" -c 'import hashlib, sys; print(hashlib.sha256(sys.argv[1].encode()).hexdigest()[:10])' "$HOST:$1/v1/chat/completions"; }   # as install.sh does

# ---- where we are ------------------------------------------------------------------------------------------------
right_cluster() {
  local at
  for c in oc jq "$PY"; do command -v "$c" >/dev/null || fail "$c is missing"; done
  "$PY" -c 'import yaml' 2>/dev/null || fail "Python has no PyYAML"
  [ -n "${CLUSTER:-}" ] || fail "CLUSTER is not set: the address of the cluster that is meant"
  at="$(oc whoami --show-server)" || fail "oc is not signed in"
  [ "$at" = "$CLUSTER" ] || fail "oc is signed in to $at, not to $CLUSTER. Nothing is changed"
  [ "$(oc auth can-i '*' '*' --all-namespaces 2>/dev/null)" = yes ] || fail "sign in with oc as a cluster admin first"
}
no_demo() {   # the demo has real keys, and the same names
  local crd app
  crd="$(oc get crd applications.argoproj.io --ignore-not-found -o name)" || fail "cannot read the cluster. Nothing is changed"
  [ -n "$crd" ] || return 0
  app="$(oc get applications.argoproj.io dust dust-gateway -n openshift-gitops --ignore-not-found -o name)" || fail "cannot look for the demo. Nothing is changed"
  [ -z "$app" ] || fail "the demo is installed here. The trial is for a cluster without it. Nothing is changed"
}
ours() {   # whether namespace dust-trial is there and was made by this script
  local mark
  mark="$(oc get namespace dust-trial --ignore-not-found -o jsonpath='there {.metadata.annotations.dust/trial}')" || fail "cannot read namespace dust-trial. Nothing is changed"
  case "$mark" in "") return 1;; "there yes") return 0;; *) fail "namespace dust-trial was not made by this script. Nothing is changed";; esac
}
only_trial_models() {   # every model of ours in the gateway leads to the made-up service
  local all
  all="$(oc get externalproviders.$INF -n $KEYNS -l $OURS -o jsonpath='{range .items[*]}{.spec.endpoint}{"\n"}{end}')" || fail "cannot read the models. Nothing is changed"
  all="$(grep -vxF "$HOST" <<<"$all" | grep -v '^$' || true)"
  [ -z "$all" ] || fail "a model in the gateway leads to another address than the made-up service. Nothing is changed"
}
RESULT_DIR=""
results() {
  [ -n "${RESULTS:-}" ] || fail "RESULTS is not set: a folder outside this repository"
  mkdir -p "$RESULTS" && RESULT_DIR="$(cd "$RESULTS" && pwd -P)" || fail "cannot use the folder $RESULTS"
  case "$RESULT_DIR/" in "$(pwd -P)"/*) fail "RESULTS must be outside this repository";; esac
}

# ---- set up ------------------------------------------------------------------------------------------------------
code() {   # $1 namespace
  oc create configmap trial-code -n "$1" --from-file=$HERE/model_service.py --from-file=$HERE/gateway_check.py --dry-run=client -o json | oc apply -f - >/dev/null
}
provider_key() {   # $1 main or second, $2 port, $3 which test key. The key goes from Secret to Secret and is never shown
  local name; name="maas-upstream-$1-$(address_id "$2")" || return 1
  oc get secret trial-keys -n dust-trial -o json \
    | jq --arg name "$name" --arg ns $KEYNS --arg key "$3" '{apiVersion: "v1", kind: "Secret", type: "Opaque", data: {("api-key"): .data[$key]},
        metadata: {name: $name, namespace: $ns, labels: {"inference.llm-d.ai/ipp-managed": "true", "app.kubernetes.io/managed-by": "dust-install"}}}' \
    | oc apply --server-side --field-manager=dust-install -f - >/dev/null 2>&1 || fail "could not write Secret $name"
}
settings() {   # $1 port of dust-main. The settings that install.sh would give to the step
  MAIN_ID="$(address_id "$1")" || fail "cannot name the addresses"
  SECOND_ID="$(address_id 8443)" || fail "cannot name the addresses"
  export MAIN_HOST=$HOST MAIN_PORT="$1" MAIN_PATH=/v1/chat/completions MAIN_MODEL=trial-main MAIN_ID
  export SECOND_HOST=$HOST SECOND_PORT=8443 SECOND_PATH=/v1/chat/completions SECOND_MODEL=trial-second SECOND_ID
}
models() {   # $1 port of dust-main. Also puts the first test key and the usual limits back
  settings "$1"
  provider_key main "$1" first
  provider_key second 8443 second
  scripts/model-setup.sh || fail "the gateway does not take the models"
  sleep "$SETTLE"
}
up() {
  local there ns kind
  no_demo
  if ours; then fail "a trial is there already. Remove it first: trial.sh down"; fi
  there="$(oc get namespace dust-install dust-app dust-model --ignore-not-found -o name)" || fail "cannot read the namespaces. Nothing is changed"
  [ -z "$there" ] || fail "these are there already: $(echo $there). The trial starts without them. Nothing is changed"
  there="$(oc get gateways.gateway.networking.k8s.io maas-default-gateway -n openshift-ingress --ignore-not-found -o name)" || fail "cannot read the gateway. Nothing is changed"
  [ -n "$there" ] || fail "there is no model gateway. Set it up first: scripts/gateway-enable.sh"
  for kind in externalproviders.$INF externalmodels.$INF maasmodelrefs.$MAAS maassubscriptions.$MAAS maasauthpolicies.$MAAS secrets; do
    there="$(oc get $kind -n $KEYNS -l $OURS -o name)" || fail "cannot read the $kind in $KEYNS. Nothing is changed"
    [ -z "$there" ] || fail "these are there already in $KEYNS: $(echo $there). Nothing is changed"
  done
  # First our own namespace: from here on "down" knows that a trial was started, however it ends
  oc create -f - >/dev/null <<<'{"apiVersion":"v1","kind":"Namespace","metadata":{"name":"dust-trial","labels":{"app.kubernetes.io/managed-by":"dust-trial"},"annotations":{"dust/trial":"yes"}}}' || fail "cannot create namespace dust-trial"
  echo "started. To remove everything again, also after a failure: trial.sh down"
  for ns in dust-install dust-app dust-model; do
    oc create -f - >/dev/null <<<'{"apiVersion":"v1","kind":"Namespace","metadata":{"name":"'$ns'","labels":{"app.kubernetes.io/managed-by":"dust-install"},"annotations":{"dust/trial":"yes"}}}' || fail "cannot create namespace $ns"
  done
  echo "==> Image, as the installer builds it"
  "$PY" - <<'P' | oc apply -f - || fail "cannot write the build of the image"
text = open("gitops/bootstrap/templates/installer.yaml").read()
wanted = [d for d in text.split("\n---\n") if "\nkind: ImageStream\n" in "\n" + d or "\nkind: BuildConfig\n" in "\n" + d]
assert len(wanted) == 2
print("\n---\n".join("\n".join(line for line in d.split("\n") if not line.startswith("{{")) for d in wanted))
P
  oc start-build installer -n dust-install --wait >/dev/null || fail "the image could not be built. See: oc logs build/installer-1 -n dust-install"
  echo "==> Made-up model service"
  "$PY" -c 'import json, secrets
print(json.dumps({"apiVersion": "v1", "kind": "Secret", "type": "Opaque", "metadata": {"name": "trial-keys", "namespace": "dust-trial", "labels": {"app.kubernetes.io/managed-by": "dust-trial"}},
                  "stringData": {n: "trial-key-" + secrets.token_hex(16) for n in ("first", "second")}}))' | oc create -f - >/dev/null 2>&1 || fail "cannot write the test keys"
  code dust-trial && code dust-app || fail "cannot write the code"
  oc apply -f $HERE/service.yaml || fail "cannot write the made-up service"
  oc rollout status deployment/trial-model -n dust-trial --timeout=300s || fail "the made-up service does not start. See: oc describe pods -n dust-trial"
  echo "==> Test models and gateway key"
  models 8443
  scripts/model-key.sh || fail "there is no working gateway key, so nothing else can be tried"
  echo "ready"
}

# ---- one part ----------------------------------------------------------------------------------------------------
service_log() {   # $1 file. POD: the pod it is from, which must be one that never started again
  POD="$(oc get pods -n dust-trial -l app=trial-model -o jsonpath='{range .items[*]}{.metadata.name}/{.status.containerStatuses[0].restartCount} {end}')" || fail "cannot find the made-up service"
  [[ "$POD" =~ ^[a-z0-9-]+/0\ $ ]] || fail "the made-up service is not one pod that has run all the time, so its log is not complete: ${POD:-no pod}"
  oc logs "pod/${POD%%/*}" -n dust-trial > "$1" || fail "cannot read the log of the made-up service"
}
part() {   # $1 plan, the rest: for the judge. The calls run in a pod with the gateway key, and nothing here sees that key
  local plan="$1" name state="" i since before rc=0; shift
  name="$RESULT_DIR/$(date -u +%Y%m%dT%H%M%SZ)-$plan"; [ -z "${1:-}" ] || [ "$plan" != tls ] || name="$name-${1#port=}"
  oc delete job trial-calls -n dust-app --ignore-not-found --cascade=foreground --wait --timeout=60s >/dev/null || fail "cannot remove the last Job trial-calls"
  service_log "$name-before.log"; before="$POD"
  since="$(wc -l < "$name-before.log" | tr -d ' ')"
  oc create -f - >/dev/null <<J || fail "cannot start the calls"
{"apiVersion": "batch/v1", "kind": "Job", "metadata": {"name": "trial-calls", "namespace": "dust-app", "labels": {"app.kubernetes.io/managed-by": "dust-trial"}},
 "spec": {"backoffLimit": 0, "activeDeadlineSeconds": 1200, "template": {"metadata": {"labels": {"dust/job": "model-key"}}, "spec": {
  "restartPolicy": "Never", "serviceAccountName": "model-key", "automountServiceAccountToken": false,
  "containers": [{"name": "calls", "image": "image-registry.openshift-image-registry.svc:5000/dust-install/installer:latest",
    "command": ["python3", "-I", "/code/gateway_check.py", "call", "$plan"],
    "env": [{"name": "GATEWAY", "value": "https://maas-default-gateway-openshift-default.openshift-ingress.svc.cluster.local"}, {"name": "KEY", "value": "/key/key"}, {"name": "CA", "value": "/ca/service-ca.crt"}],
    "resources": {"requests": {"cpu": "50m", "memory": "64Mi"}, "limits": {"memory": "256Mi"}},
    "securityContext": {"allowPrivilegeEscalation": false, "capabilities": {"drop": ["ALL"]}, "readOnlyRootFilesystem": true, "runAsNonRoot": true, "seccompProfile": {"type": "RuntimeDefault"}},
    "volumeMounts": [{"name": "code", "mountPath": "/code", "readOnly": true}, {"name": "key", "mountPath": "/key", "readOnly": true}, {"name": "ca", "mountPath": "/ca", "readOnly": true}]}],
  "volumes": [{"name": "code", "configMap": {"name": "trial-code"}}, {"name": "key", "secret": {"secretName": "advisor-model"}}, {"name": "ca", "configMap": {"name": "openshift-service-ca.crt"}}]}}}}
J
  for i in $(seq 1 260); do
    state="$(oc get job trial-calls -n dust-app -o jsonpath='there {range .status.conditions[?(@.status=="True")]}{.type} {end}' 2>/dev/null)" || state=""
    case "$state" in *" Complete "*|*" Failed "*) break;; esac
    sleep "${WAIT_S:-5}"
  done
  case "$state" in *" Complete "*) ;; *) fail "the calls did not come to their end: ${state:-the Job cannot be read}. See: oc describe job trial-calls -n dust-app";; esac
  oc logs job/trial-calls -n dust-app > "$name-calls.jsonl" || fail "cannot read what the calls got"
  sleep "$SETTLE"   # a repeat can come late
  service_log "$name-after.log"
  [ "$POD" = "$before" ] || fail "the made-up service was replaced during the calls, so its log is not complete"
  echo "==> $plan $* ($(date -u +%Y-%m-%dT%H:%M:%SZ))" | tee "$name-verdict.txt"
  "$PY" -I $HERE/gateway_check.py judge "$plan" "$name-calls.jsonl" "$name-after.log" "since=$since" "$@" > "$name-judge.txt" || rc=$?
  tee -a "$name-verdict.txt" < "$name-judge.txt"; rm -f "$name-judge.txt"
  case $rc in 0) echo "passed: $name-verdict.txt";; *) echo "NOT PASSED: $name-verdict.txt"; return 1;; esac
}
run_part() {
  local rc=0 port window
  case "$1" in
    calls) models 8443; part calls || rc=1;;
    tls)
      for port in unknown-authority:8444 other-name:8445; do models "${port#*:}"; part tls "port=${port%:*}" || rc=1; done
      models 8443;;
    limit)   # a window that was not used before, else the tokens of earlier calls count
      models 8443; window="$((60 + RANDOM % 1300))m"
      "$PY" scripts/model-objects.py | jq --arg window "$window" '.items |= (map(select(.kind == "MaaSSubscription")) | map(.spec.modelRefs |= map(.tokenRateLimits = [{limit: 10, window: $window}])))' \
        | oc apply -f - || fail "cannot set the small limit"
      sleep "$SETTLE"
      part limit || rc=1
      models 8443;;
    key)
      models 8443; provider_key main 8443 second; sleep "$SETTLE"
      part key dust-main=second || rc=1
      models 8443;;
  esac
  return $rc
}

# ---- clean up ----------------------------------------------------------------------------------------------------
key_job() {   # $1 what, $2 id. Its answer in OUT. The Job of the gateway key, started once more
  local i state=""
  oc delete job trial-key -n dust-model --ignore-not-found --cascade=foreground --wait --timeout=60s >/dev/null || return 1
  oc create job trial-key -n dust-model --from=cronjob/model-key --dry-run=client -o json \
    | jq --arg mode "$1" --arg id "${2:-}" '.spec.template.spec.containers[0].env += [{name: "MODE", value: $mode}, {name: "ID", value: $id}]' | oc create -f - >/dev/null || return 1
  for i in $(seq 1 70); do
    state="$(oc get job trial-key -n dust-model -o jsonpath='there {range .status.conditions[?(@.status=="True")]}{.type} {end}' 2>/dev/null)" || state=""
    case "$state" in *" Complete "*|*" Failed "*) break;; esac
    sleep "${WAIT_S:-5}"
  done
  OUT="$(oc logs job/trial-key -n dust-model --tail=20 2>/dev/null)" || return 1
  case "$state" in *" Complete "*) return 0;; *) return 1;; esac
}
down() {
  local there id ns kind name mark p s="" ids left
  no_demo
  ours || fail "there is no trial. Nothing is changed"
  for ns in dust-install dust-app dust-model; do
    mark="$(oc get namespace $ns --ignore-not-found -o jsonpath='there {.metadata.annotations.dust/trial}')" || fail "cannot read namespace $ns. Nothing is changed"
    case "$mark" in ""|"there yes") ;; *) fail "namespace $ns was not made by the trial. Nothing is changed";; esac
  done
  only_trial_models
  if [ "${1:-}" = leave-keys ]; then echo "WARN: the gateway keys of the trial are not revoked. They work until they end, 30 days at most"
  else
    there="$(oc get cronjob model-key -n dust-model --ignore-not-found -o name)" || fail "cannot look for the Job of the gateway key"
    if [ -n "$there" ]; then   # else no key was ever made
      key_job list && [[ "$OUT" == *"keys: "* || "$OUT" == *"keys:" ]] || fail "the gateway does not list its keys, so nothing is removed. To go on without revoking them: trial.sh down leave-keys"
      ids="${OUT##*keys:}"
      for id in $ids; do key_job drop "$id" || fail "key $id is not revoked, so nothing is removed. To go on without that: trial.sh down leave-keys"; done
      echo "gateway keys revoked: $(wc -w <<<"$ids" | tr -d ' ')"
    fi
  fi
  # by name: only what "up" and the parts can have made
  for name in dust-main dust-second; do oc delete maasmodelrefs.$MAAS "$name" -n $KEYNS --ignore-not-found || fail "cannot remove $name"; done
  for kind in maassubscriptions maasauthpolicies; do oc delete $kind.$MAAS dust -n $KEYNS --ignore-not-found || fail "cannot remove the $kind"; done
  for name in dust-main dust-second; do oc delete externalmodels.$INF "$name" -n $KEYNS --ignore-not-found || fail "cannot remove $name"; done
  for p in main:8443 main:8444 main:8445 second:8443; do
    s="${p%:*}-$(address_id "${p#*:}")" || fail "cannot name the addresses"
    oc delete externalproviders.$INF "dust-$s" -n $KEYNS --ignore-not-found || fail "cannot remove dust-$s"
    oc delete secret "maas-upstream-$s" -n $KEYNS --ignore-not-found || fail "cannot remove maas-upstream-$s"
  done
  for kind in externalproviders.$INF externalmodels.$INF maasmodelrefs.$MAAS maassubscriptions.$MAAS maasauthpolicies.$MAAS secrets; do
    left="$(oc get $kind -n $KEYNS -l $OURS -o name)" || fail "cannot look for what is left in $KEYNS"
    [ -z "$left" ] || fail "still there in $KEYNS: $(echo $left). Run trial.sh down again"
  done
  for ns in dust-app dust-model dust-install dust-trial; do   # dust-trial last: it is the mark that a trial is there
    oc delete namespace $ns --ignore-not-found --wait --timeout=300s || fail "namespace $ns is not gone yet. Run trial.sh down again"
  done
  echo "removed. The gateway itself is as it was before"
}

COMMAND="${1:-}"
case "$COMMAND ${2:-}" in "up "|"calls "|"tls "|"limit "|"key "|"run "|"down "|"down leave-keys") ;; *) echo "usage: see the top of this file" >&2; exit 3;; esac
right_cluster
case "$COMMAND" in
  up) up;;
  down) down "${2:-}";;
  *)
    results; no_demo
    ours || fail "there is no trial. Start it with: trial.sh up"
    only_trial_models
    [ "$COMMAND" != run ] || COMMAND="calls tls limit key"
    for p in $COMMAND; do run_part "$p" || fail "$p did not pass, so the trial stops here. No real key goes into the cluster"; done
    echo "passed: $COMMAND";;
esac
