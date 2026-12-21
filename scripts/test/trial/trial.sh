#!/usr/bin/env bash
# The trial of the model gateway on a new cluster, before the demo is installed. Test keys only: they are made here, and
# nobody needs to know them. Needs oc, signed in as a cluster admin, jq, and Python with PyYAML. The gateway must be there.
#   export CLUSTER=https://api.example.com:6443    the cluster that is meant. Every command stops on another one
#   export RESULTS=<folder>                        where calls, logs and verdicts go. Not in this repository. They hold no key
#   trial.sh up       the made-up model service, two test models, and a gateway key made by the usual Job. A call must work
#   trial.sh closed   who has no right is refused: routes, new keys, calls. See refused_check.py
#   trial.sh calls | tls | limit | key             one part, see gateway_check.py
#   trial.sh renew    a renewal of the gateway key that fails when the backend restarts, a cold restart with the old key, a
#                     search for keys, and the new key revoked. client.py is in place of the backend. Takes about 10 minutes
#   trial.sh search   looks for keys in arguments, settings, events and logs, see key_search.py. renew does it too, while
#                     both gateway keys are there
#   trial.sh measure  what the parts of the gateway use, idle and in use, and how long a call takes. See measure.py. Not in run:
#                     its numbers are for choosing the workers, and stop nothing
#                     Each part ends with 0 only when all of it passed
#   trial.sh run      closed, calls, tls, limit, key and renew. Stops at the first one that did not pass
#   trial.sh restore  puts the usual settings back, if a part could not do that itself
#   trial.sh down     revokes the keys and removes what the trial made. "down leave-keys" when the gateway does not answer
# Everything it makes carries the note dust/trial=yes. Before each change it looks at all names that it uses, and stops when
# something there does not carry the note.
# PYTHON=<path> names another Python. SETTLE=<seconds>: how long to wait after a change and after the last call, 30 if not
# set. That is a time, not a proof that the gateway has the change. The verdicts say what was seen during the calls. A part
# that did not pass can mean a change that came late: repeat it with a longer time before you decide anything. A part that
# passed shows the refusal or the key that was seen, and not which setting caused it. The part limit, for example, does not
# show whether the small limit or an earlier one stopped the model.
set -euo pipefail
export LC_ALL=C
cd "$(dirname "$0")/../../.."
PY="${PYTHON:-python3}" SETTLE="${SETTLE:-30}" HERE=scripts/test/trial HOST=trial-model.dust-trial.svc.cluster.local
KEYNS=models-as-a-service INF=inference.opendatahub.io MAAS=maas.opendatahub.io OURS=app.kubernetes.io/managed-by=dust-install
fail() { echo "FAILED: $*" >&2; exit 1; }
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
KINDS="externalproviders.$INF externalmodels.$INF maasmodelrefs.$MAAS maassubscriptions.$MAAS maasauthpolicies.$MAAS secrets"
NAMES='^(dust|dust-(main|second)(-[0-9a-f]{10})?|maas-upstream-(main|second)-[0-9a-f]{10})$'
taken() {   # what has one of our names or our label in the namespace of the models. $1 foreign: only what is not of the trial
  local kind all name owner mark
  for kind in $KINDS; do
    all="$(oc get $kind -n $KEYNS -o jsonpath='{range .items[*]}{.metadata.name}|{.metadata.labels.app\.kubernetes\.io/managed-by}|{.metadata.annotations.dust/trial}{"\n"}{end}')" || return 1
    while IFS='|' read -r name owner mark; do
      [[ "$name" =~ $NAMES ]] || [ "$owner" = dust-install ] || continue
      [ "$1" = foreign ] && [ "$mark" = yes ] || echo "$kind/$name"
    done <<<"$all"
  done
}
owned() {   # stops unless everything we use is of the trial. $1 all: the four namespaces must also be there
  local ns mark other
  no_demo
  for ns in dust-trial dust-install dust-app dust-model; do
    mark="$(oc get namespace $ns --ignore-not-found -o jsonpath='there {.metadata.annotations.dust/trial}')" || fail "cannot read namespace $ns. Nothing more is changed"
    case "$mark" in
      "there yes") ;;
      "") [ "${1:-}" != all ] || fail "namespace $ns is missing. Nothing more is changed";;
      *) fail "namespace $ns was not made by the trial. Nothing more is changed";;
    esac
  done
  other="$(taken foreign)" || fail "cannot read the objects in $KEYNS. Nothing more is changed"
  [ -z "$other" ] || fail "not made by the trial, in $KEYNS: $(echo $other). Nothing more is changed"
  other="$(oc get externalproviders.$INF -n $KEYNS -o jsonpath='{range .items[*]}{.metadata.annotations.dust/trial}|{.spec.endpoint}{"\n"}{end}')" || fail "cannot read the models. Nothing more is changed"
  ! grep '^yes|' <<<"$other" | grep -qvxF "yes|$HOST" || fail "a model of the trial leads to another address than the made-up service. Nothing more is changed"
}
RESULT_DIR=""
results() {
  [ -n "${RESULTS:-}" ] || fail "RESULTS is not set: a folder outside this repository"
  mkdir -p "$RESULTS" && RESULT_DIR="$(cd "$RESULTS" && pwd -P)" || fail "cannot use the folder $RESULTS"
  case "$RESULT_DIR/" in "$(pwd -P)"/*) fail "RESULTS must be outside this repository";; esac
}

# ---- set up ------------------------------------------------------------------------------------------------------
code() {   # $1 namespace
  oc create configmap trial-code -n "$1" --from-file=$HERE/model_service.py --from-file=$HERE/gateway_check.py --from-file=$HERE/refused_check.py --from-file=$HERE/client.py --dry-run=client -o json | oc apply -f - >/dev/null
}
provider_key() {   # $1 main or second, $2 port, $3 which test key. The key goes from Secret to Secret and is never shown
  local name; name="maas-upstream-$1-$(address_id "$2")" || return 1
  oc get secret trial-keys -n dust-trial -o json \
    | jq --arg name "$name" --arg ns $KEYNS --arg key "$3" '{apiVersion: "v1", kind: "Secret", type: "Opaque", data: {("api-key"): .data[$key]},
        metadata: {name: $name, namespace: $ns, annotations: {"dust/trial": "yes"}, labels: {"inference.llm-d.ai/ipp-managed": "true", "app.kubernetes.io/managed-by": "dust-install"}}}' \
    | oc apply --server-side --field-manager=dust-install -f - >/dev/null 2>&1 || fail "could not write Secret $name"
}
settings() {   # $1 port of dust-main. The settings that install.sh would give to the step
  MAIN_ID="$(address_id "$1")" || fail "cannot name the addresses"
  SECOND_ID="$(address_id 8443)" || fail "cannot name the addresses"
  export TRIAL=yes MAIN_HOST=$HOST MAIN_PORT="$1" MAIN_PATH=/v1/chat/completions MAIN_MODEL=trial-main MAIN_ID
  export SECOND_HOST=$HOST SECOND_PORT=8443 SECOND_PATH=/v1/chat/completions SECOND_MODEL=trial-second SECOND_ID
}
models() {   # $1 port of dust-main. Also puts the first test key and the usual limits back
  settings "$1"
  owned all   # also because the step removes providers and Secrets with our names that are not used any more
  provider_key main "$1" first
  provider_key second 8443 second
  scripts/model-setup.sh || fail "the gateway does not take the models"
  sleep "$SETTLE"
}
up() {
  local there ns before
  no_demo
  if ours; then fail "a trial is there already. Remove it first: trial.sh down"; fi
  there="$(oc get namespace dust-install dust-app dust-model --ignore-not-found -o name)" || fail "cannot read the namespaces. Nothing is changed"
  [ -z "$there" ] || fail "these are there already: $(echo $there). The trial starts without them. Nothing is changed"
  there="$(oc get gateways.gateway.networking.k8s.io maas-default-gateway -n openshift-ingress --ignore-not-found -o name)" || fail "cannot read the gateway. Nothing is changed"
  [ -n "$there" ] || fail "there is no model gateway. Set it up first: scripts/gateway-enable.sh"
  there="$(taken any)" || fail "cannot read the objects in $KEYNS. Nothing is changed"
  [ -z "$there" ] || fail "these are there already in $KEYNS: $(echo $there). Nothing is changed"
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
  key_job list || fail "the gateway does not list the keys of our account, so no key is made"
  # On the namespace, and before the first key: whether there can be keys, and which ones are not of this trial
  before="$(listed)" || fail "the list of keys cannot be understood, so no key is made"
  oc annotate namespace dust-trial --overwrite dust/keys=possible "dust/keys-before=${before:-none}" >/dev/null || fail "cannot write down that there will be a key, so none is made"
  [ -z "$before" ] || echo "WARN: the account has working keys from before. They are left alone: $before"
  scripts/model-key.sh || fail "there is no working gateway key, so nothing else can be tried"
  echo "ready"
}

# ---- one part ----------------------------------------------------------------------------------------------------
service_log() {   # $1 file. POD: the pod it is from, which must be one that never started again
  POD="$(oc get pods -n dust-trial -l app=trial-model -o jsonpath='{range .items[*]}{.metadata.name}/{.status.containerStatuses[0].restartCount} {end}')" || fail "cannot find the made-up service"
  [[ "$POD" =~ ^[a-z0-9-]+/0\ $ ]] || fail "the made-up service is not one pod that has run all the time, so its log is not complete: ${POD:-no pod}"
  oc logs "pod/${POD%%/*}" -n dust-trial > "$1" || fail "cannot read the log of the made-up service"
}
settings_now() {   # what the gateway is told, with the revision of each object. No content of a Secret
  local kind number
  for kind in $KINDS; do
    number=generation; [ "$kind" != secrets ] || number=resourceVersion   # the other one also moves when a controller writes a status
    oc get $kind -n $KEYNS -o jsonpath='{range .items[*]}{.metadata.annotations.dust/trial}|{.metadata.name}@{.metadata.'$number'}{"\n"}{end}' | sed -n "s#^yes|#${kind%%.*}/#p" || return 1
  done
}
part() {   # $1 plan, the rest: for the judge. The calls run in a pod with the gateway key, and nothing here sees that key
  local plan="$1" name state="" i since before revisions end rc=0; shift
  name="$RESULT_DIR/$(date -u +%Y%m%dT%H%M%SZ)-$plan"; [ -z "${1:-}" ] || [ "$plan" != tls ] || name="$name-${1#port=}"
  owned all
  revisions="$(settings_now)" || fail "cannot read the settings of the gateway"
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
  CALLS="$name-calls.jsonl"
  oc logs job/trial-calls -n dust-app > "$name-calls.jsonl" || fail "cannot read what the calls got"
  sleep "$SETTLE"   # a repeat can come late
  service_log "$name-after.log"; end="$(date -u +%Y-%m-%dT%H:%M:%SZ)"
  [ "$POD" = "$before" ] || fail "the made-up service was replaced during the calls, so its log is not complete"
  [ "$(settings_now)" = "$revisions" ] || fail "the settings of the gateway were changed during the calls, so they prove nothing"
  { echo "==> $plan $*"
    echo "waited $SETTLE seconds after the last change and after the last call. The log was read at $end${WINDOW:+. Window of the small limit: $WINDOW}"
    echo "settings: $(echo $revisions)"; } | tee "$name-verdict.txt"
  "$PY" -I $HERE/gateway_check.py judge "$plan" "$name-calls.jsonl" "$name-after.log" "since=$since" "$@" > "$name-judge.txt" || rc=$?
  tee -a "$name-verdict.txt" < "$name-judge.txt"; rm -f "$name-judge.txt"
  case $rc in 0) echo "passed: $name-verdict.txt";; *) echo "NOT PASSED: $name-verdict.txt. A change that reached the gateway late can look like this too. Repeat it with a longer SETTLE"; return 1;; esac
}

# ---- who has no right --------------------------------------------------------------------------------------------
ROUTES=httproutes.gateway.networking.k8s.io ENTITLED=dust-model/dust-model-client
STRANGERS="dust-model/default dust-app/default dust-app/advisor dust-app/model-key dust-install/default"   # advisor: the backend, later
route() {   # $1 namespace. A route to nothing: also where it is accepted, it leads nowhere
  echo '{"apiVersion": "gateway.networking.k8s.io/v1", "kind": "HTTPRoute", "metadata": {"name": "trial-route", "namespace": "'"$1"'", "labels": {"app.kubernetes.io/managed-by": "dust-trial"}},
    "spec": {"parentRefs": [{"name": "maas-default-gateway", "namespace": "openshift-ingress"}], "rules": [{"matches": [{"path": {"type": "Exact", "value": "/trial-closed"}}]}]}}'
}
routes_closed() {   # one line for each question, as the judge writes them. $1 where the answers about rights go
  local i state="" ns who user out names="" got
  oc delete $ROUTES trial-route -n dust-trial --ignore-not-found --wait --timeout=60s >/dev/null || fail "cannot remove the last trial-route"
  route dust-trial | oc create -f - >/dev/null || fail "cannot write a route in dust-trial"
  for i in $(seq 1 24); do
    state="$(oc get $ROUTES trial-route -n dust-trial -o jsonpath='{range .status.parents[*].conditions[?(@.type=="Accepted")]}{.status}/{.reason} {end}' 2>/dev/null)" || state=""
    [ -z "$state" ] || break
    sleep "${WAIT_S:-5}"
  done
  case "$state" in
    "False/NotAllowedByListeners ") echo "ok: route from a namespace without the label: the gateway does not take it (NotAllowedByListeners)";;
    *True/*) echo "PROBLEM: route from a namespace without the label: the gateway takes it";;
    *) echo "unknown: route from a namespace without the label: the gateway says ${state:-nothing about it}";;
  esac
  oc delete $ROUTES trial-route -n dust-trial --wait --timeout=60s >/dev/null || fail "cannot remove trial-route in dust-trial"
  for ns in $KEYNS redhat-ai-gateway-infra; do   # tried with --dry-run=server: rights and rules are looked at, nothing is written
    got="$(oc get $ROUTES -n $ns -o name)" || fail "cannot read the routes in $ns"
    for i in $got; do names="$names route=$ns/${i##*/}"; done
    if ! route $ns | oc create --dry-run=server -f - >/dev/null 2>&1; then echo "unknown: route in $ns: an admin cannot make one either, so a refusal shows nothing"; continue; fi
    for who in $STRANGERS $ENTITLED person; do
      if [ $who = person ]; then user=trial-person; set -- --as-group=system:authenticated --as-group=system:authenticated:oauth
      else user="system:serviceaccount:${who/\//:}"; set -- --as-group=system:authenticated --as-group=system:serviceaccounts "--as-group=system:serviceaccounts:${who%/*}"; fi
      if out="$(route $ns | oc create --dry-run=server "--as=$user" "$@" -f - 2>&1)"; then echo "PROBLEM: route in $ns: $who may make one"
      else case "$out" in
        *"(Forbidden)"*"User \"$user\" cannot create resource \"httproutes\""*) echo "ok: route in $ns: $who may not make one";;
        *) echo "unknown: route in $ns: whether $who may make one. It failed for another reason";;
      esac; fi
    done
  done
  # Every verb and every name by itself, in one request
  "$PY" -I $HERE/refused_check.py ask $STRANGERS $ENTITLED person $names | oc create -f - -o json > "$1" || fail "the cluster does not answer the questions about rights"
  "$PY" -I $HERE/refused_check.py rights "$1" $STRANGERS $ENTITLED person $names || true   # its lines say it
}
refused_job() {   # $1 Job, $2 <namespace>/<account>, $3 try, allow or clean. Its own token and nothing else is in the pod
  local ns="${2%/*}"
  oc create -f - >/dev/null <<J
{"apiVersion": "batch/v1", "kind": "Job", "metadata": {"name": "$1", "namespace": "$ns", "labels": {"app.kubernetes.io/managed-by": "dust-trial"}},
 "spec": {"backoffLimit": 0, "activeDeadlineSeconds": 300, "template": {"metadata": {"labels": {"dust/job": "model-key"}}, "spec": {"restartPolicy": "Never", "serviceAccountName": "${2#*/}",
  "containers": [{"name": "tries", "image": "image-registry.openshift-image-registry.svc:5000/dust-install/installer:latest",
    "command": ["python3", "-I", "/code/refused_check.py", "$3"],
    "env": [{"name": "GATEWAY", "value": "https://maas-default-gateway-openshift-default.openshift-ingress.svc.cluster.local"}, {"name": "ACCOUNT", "value": "$2"}],
    "resources": {"requests": {"cpu": "50m", "memory": "64Mi"}, "limits": {"memory": "256Mi"}},
    "securityContext": {"allowPrivilegeEscalation": false, "capabilities": {"drop": ["ALL"]}, "readOnlyRootFilesystem": true, "runAsNonRoot": true, "seccompProfile": {"type": "RuntimeDefault"}},
    "volumeMounts": [{"name": "code", "mountPath": "/code", "readOnly": true}]}],
  "volumes": [{"name": "code", "configMap": {"name": "trial-code"}}]}}}}
J
}
job_ended() {   # $1 Job, $2 namespace. Waits. Also true when there is none
  local i state
  for i in $(seq 1 70); do
    state="$(oc get job "$1" -n "$2" --ignore-not-found -o jsonpath='there {range .status.conditions[?(@.status=="True")]}{.type} {end}')" || return 1
    case "$state" in ""|*" Complete "*|*" Failed "*) return 0;; esac
    sleep "${WAIT_S:-5}"
  done
  return 1
}
no_job() { oc delete job "$1" -n "$2" --ignore-not-found --cascade=foreground --wait --timeout=60s >/dev/null; }
# The note dust/unsettled on namespace dust-trial: the accounts of which a key can be left. An account is written there before
# its tries start, and taken off only when it is known that none is left. As long as one is there, "down" removes nothing
unsettled() { oc get namespace dust-trial -o jsonpath='{.metadata.annotations.dust/unsettled}'; }
unsettled_is() { oc annotate namespace dust-trial --overwrite "dust/unsettled=$1" >/dev/null; }
tries() {   # $1 <namespace>/<account>, $2 try or allow, $3 file for what it printed
  local ns="${1%/*}" part
  part="$(mktemp "${TMPDIR:-/tmp}/trial.XXXXXX")" || fail "cannot write a temporary file"
  no_job trial-refused "$ns" || fail "cannot remove the last Job trial-refused in $ns"
  unsettled_is "$1" || fail "cannot write down that $1 may get a key, so it does not try"
  refused_job trial-refused "$1" "$2" || fail "cannot start the tries of $1"
  job_ended trial-refused "$ns" || fail "the tries of $1 did not come to their end"
  oc logs job/trial-refused -n "$ns" > "$part" || fail "cannot read what $1 got"
  cat "$part" >> "$3"
  if "$PY" -I $HERE/refused_check.py settled "$part" >/dev/null; then unsettled_is "" || fail "cannot write on namespace dust-trial"
  else rm -f "$part"; settle || fail "so no other account tries. When the gateway answers run the part closed again, or trial.sh down"; fi
  rm -f "$part"
}
settle() {   # the accounts in the note: revokes what they got. 1: it is not known that nothing is left
  local who ns part rc=0
  who="$(unsettled)" || return 1
  [ -n "$who" ] || return 0
  [[ "$who" =~ ^[a-z0-9-]+/[a-z0-9-]+$ ]] || { echo "the note dust/unsettled on namespace dust-trial cannot be understood"; return 1; }
  ns="${who%/*}"
  job_ended trial-refused "$ns" || { echo "the tries of $who are still running, or cannot be read"; return 1; }
  echo "the tries of $who did not end well. What they wrote:"
  oc logs job/trial-refused -n "$ns" 2>/dev/null || echo "nothing that can be read"
  part="$(mktemp "${TMPDIR:-/tmp}/trial.XXXXXX")" || return 1
  if code "$ns" && no_job trial-clean "$ns" && refused_job trial-clean "$who" clean && job_ended trial-clean "$ns" && oc logs job/trial-clean -n "$ns" > "$part" \
    && "$PY" -I $HERE/refused_check.py settled "$part" >/dev/null && unsettled_is ""; then echo "no key of $who is left"
  else echo "it is not known whether a key of $who is left"; rc=1; fi
  rm -f "$part"
  return $rc
}
closed() {
  local name who ns rc=0 since before bound="" all
  part unchanged || return 1   # the gateway works, and with the right key it answers
  owned all
  settle || fail "an earlier try is not settled, so no new one is made"
  key_job list && all="$(sorted)" || fail "the gateway does not list the keys of the account that has the right, so a refusal of the others shows nothing"
  name="$RESULT_DIR/$(date -u +%Y%m%dT%H%M%SZ)-closed"
  oc apply -f - >/dev/null <<<'{"apiVersion": "v1", "kind": "ServiceAccount", "metadata": {"name": "advisor", "namespace": "dust-app", "labels": {"app.kubernetes.io/managed-by": "dust-trial"}}}' || fail "cannot make the account of the backend"
  routes_closed "$name-rights.json" > "$name-routes.txt"
  for who in $STRANGERS; do bound="$bound${bound:+, }{\"kind\": \"ServiceAccount\", \"namespace\": \"${who%/*}\", \"name\": \"${who#*/}\"}"; done
  oc apply -f - >/dev/null <<<'{"apiVersion": "rbac.authorization.k8s.io/v1", "kind": "RoleBinding", "metadata": {"name": "trial-refused-image", "namespace": "dust-install", "labels": {"app.kubernetes.io/managed-by": "dust-trial"}},
    "roleRef": {"apiGroup": "rbac.authorization.k8s.io", "kind": "ClusterRole", "name": "system:image-puller"}, "subjects": ['"$bound"']}' || fail "cannot give the accounts the image"
  for ns in dust-app dust-model dust-install; do code $ns || fail "cannot write the code in $ns"; done
  # The account that has the right gets a key too, before and after the others. "down" must know that
  oc annotate namespace dust-trial --overwrite dust/keys=possible >/dev/null || fail "cannot write down that there will be a key, so none is made"
  service_log "$name-before.log"; before="$POD"; since="$(wc -l < "$name-before.log" | tr -d ' ')"
  : > "$name-tries.jsonl"
  tries $ENTITLED allow "$name-tries.jsonl"
  for who in $STRANGERS; do tries "$who" try "$name-tries.jsonl"; done
  tries $ENTITLED allow "$name-tries.jsonl"
  sleep "$SETTLE"
  service_log "$name-after.log"
  [ "$POD" = "$before" ] || fail "the made-up service was replaced during the tries, so its log is not complete"
  "$PY" -I $HERE/refused_check.py judge "$name-tries.jsonl" "$name-after.log" "since=$since" "allowed=$ENTITLED" $STRANGERS > "$name-judge.txt" || rc=$?
  { echo "==> closed"; cat "$name-routes.txt" "$name-judge.txt"; } | tee "$name-verdict.txt"; rm -f "$name-routes.txt" "$name-judge.txt"
  grep -q '^ok: route from a namespace without the label' "$name-verdict.txt" && ! grep -Eq '^(PROBLEM|unknown):' "$name-verdict.txt" || rc=1
  # and still: so a gateway that broke in between, and refuses everybody, does not pass
  key_job list && [ "$(sorted)" = "$all" ] || { echo "the account that has the right has other keys than before, or the gateway does not list them"; rc=1; }
  part unchanged || { echo "the gateway does not work any more for the account that has the right, so the refusals show nothing"; rc=1; }
  [ $rc = 0 ] && echo "passed: $name-verdict.txt" || { echo "NOT PASSED: $name-verdict.txt"; return 1; }
}

# ---- renewing and revoking the gateway key, and the search for keys ----------------------------------------------
key_notes() {   # NOW, NEXT, OLD, PENDING: the notes of the three Secrets, never the keys
  local all name id pending n=0
  all="$(oc get secret advisor-model advisor-model-next advisor-model-previous -n dust-app -o jsonpath='{range .items[*]}{.metadata.name}|{.metadata.annotations.dust/key-id}|{.metadata.annotations.dust/key-pending}{"\n"}{end}')" || fail "cannot read the notes of the gateway key"
  NOW="" NEXT="" OLD="" PENDING=""
  while IFS='|' read -r name id pending; do
    case "$name" in
      advisor-model) NOW="$id" PENDING="$pending" n=$((n + 1));;
      advisor-model-next) NEXT="$id" n=$((n + 1));;
      advisor-model-previous) OLD="$id" n=$((n + 1));;
    esac
  done <<<"$all"
  [ $n = 3 ] || fail "the three Secrets of the gateway key are not all there"
}
pod_with_key() {   # $1 serve or watch, $2 Secret, $3 ONLY. The part of the pod that is the same for both
  echo '"automountServiceAccountToken": false, "serviceAccountName": "model-key",
    "containers": [{"name": "client", "image": "image-registry.openshift-image-registry.svc:5000/dust-install/installer:latest", "command": ["python3", "-I", "/code/client.py", "'"$1"'"],
      '"$([ "$1" = watch ] || echo '"readinessProbe": {"exec": {"command": ["python3", "-I", "/code/client.py", "--ready"]}, "periodSeconds": 5, "timeoutSeconds": 5},')"'
      "env": [{"name": "GATEWAY", "value": "https://maas-default-gateway-openshift-default.openshift-ingress.svc.cluster.local"}, {"name": "KEY", "value": "/key/key"}, {"name": "CA", "value": "/ca/service-ca.crt"}, {"name": "ONLY", "value": "'"${3:-}"'"}],
      "resources": {"requests": {"cpu": "50m", "memory": "64Mi"}, "limits": {"memory": "256Mi"}},
      "securityContext": {"allowPrivilegeEscalation": false, "capabilities": {"drop": ["ALL"]}, "readOnlyRootFilesystem": true, "runAsNonRoot": true, "seccompProfile": {"type": "RuntimeDefault"}},
      "volumeMounts": [{"name": "code", "mountPath": "/code", "readOnly": true}, {"name": "key", "mountPath": "/key", "readOnly": true}, {"name": "ca", "mountPath": "/ca", "readOnly": true}, {"name": "tmp", "mountPath": "/tmp"}]}],
    "volumes": [{"name": "code", "configMap": {"name": "trial-code"}}, {"name": "key", "secret": {"secretName": "'"$2"'"}}, {"name": "ca", "configMap": {"name": "openshift-service-ca.crt"}}, {"name": "tmp", "emptyDir": {}}]'
}
client() {   # $1 ONLY. Starts it, or starts it again, and waits until it is ready
  oc apply -f - >/dev/null <<J || fail "cannot start the program in place of the backend"
{"apiVersion": "apps/v1", "kind": "Deployment", "metadata": {"name": "advisor", "namespace": "dust-app", "labels": {"app.kubernetes.io/managed-by": "dust-trial"}},
 "spec": {"replicas": 1, "selector": {"matchLabels": {"app": "advisor"}}, "template": {"metadata": {"labels": {"app": "advisor", "dust/job": "model-key"}}, "spec": {"terminationGracePeriodSeconds": 5, $(pod_with_key serve advisor-model "$1")}}}}
J
  oc rollout status deployment/advisor -n dust-app --timeout=180s >/dev/null || fail "the program in place of the backend does not get an answer. See: oc logs deployment/advisor -n dust-app"
}
client_stop() {   # all of it is gone afterwards, also the pod
  local i pods=x
  oc scale deployment/advisor -n dust-app --replicas=0 >/dev/null || fail "cannot stop the program in place of the backend"
  for i in $(seq 1 30); do
    pods="$(oc get pods -n dust-app -l app=advisor -o name)" || fail "cannot look for the pods in dust-app"
    [ -n "$pods" ] || return 0
    sleep "${WAIT_S:-5}"
  done
  fail "the program in place of the backend does not end"
}
client_says() {   # MARK: of the key it was answered with. Only for one pod, else it is not clear which one speaks
  local pods last
  pods="$(oc get pods -n dust-app -l app=advisor -o name)" || fail "cannot look for the pods in dust-app"
  [[ "$pods" =~ ^pod/[a-z0-9-]+$ ]] || fail "the program in place of the backend is not one pod"
  last="$(oc logs "$pods" -n dust-app | tail -n 1)" || fail "cannot read the log of the program in place of the backend"
  MARK="$(jq -r 'select(.what == "client" and .is == "answered" and .status == 200) | .mark' <<<"$last" 2>/dev/null)" || MARK=""
}
sorted() { local ids; ids="$(listed)" && echo $(tr ' ' '\n' <<<"$ids" | sort); }   # the order of the list says nothing
watch_says() { oc logs job/trial-watch -n dust-app 2>/dev/null | jq -r --arg what "${1:-is}" 'select(.what == "watch") | .[$what]' 2>/dev/null | tail -n 1; }   # is or mark
OBSERVER=""
observe() {   # which pods of the backend refuse their key while a renewal runs: afterwards they are gone, with their logs
  local i pod
  for i in $(seq 1 400); do
    for pod in $(oc get pods -n dust-app -l app=advisor -o name 2>/dev/null); do
      oc logs "$pod" -n dust-app 2>/dev/null | jq -c --arg pod "$pod" 'select(.what == "client" and .is == "not the key it wants") | {pod: $pod, mark: .mark}' 2>/dev/null
    done
    sleep "${WAIT_S:-5}"
  done
}
observed() { [ -z "$OBSERVER" ] || { kill "$OBSERVER" 2>/dev/null; wait "$OBSERVER" 2>/dev/null; } || true; OBSERVER=""; }
renewal_end() {   # what an earlier try left. Without a backend model-key.sh brings it to its end by itself
  oc delete job trial-watch -n dust-app --ignore-not-found --cascade=foreground --wait --timeout=60s >/dev/null || fail "cannot remove Job trial-watch"
  oc delete deployment advisor -n dust-app --ignore-not-found --cascade=foreground --wait --timeout=120s >/dev/null || fail "cannot remove the program in place of the backend"
  scripts/model-key.sh >> "$1" 2>&1 || fail "the gateway key is not in order. See $1"
}
renew() {
  local name now marked all new refusing i is="" rc=0
  part unchanged || return 1
  owned all
  name="$RESULT_DIR/$(date -u +%Y%m%dT%H%M%SZ)-renew"
  # Before a key can be made: "down" must know that there can be keys, also when an earlier "down" has revoked the first one
  oc annotate namespace dust-trial --overwrite dust/keys=possible >/dev/null || fail "cannot write down that there will be a key, so none is made"
  code dust-app || fail "cannot write the code"
  renewal_end "$name-keys.txt"
  key_notes; now="$NOW"
  [ -n "$now" ] && [ -z "$NEXT$OLD$PENDING" ] || fail "the gateway key is in the middle of a renewal"
  key_job list && all="$(sorted)" || fail "the gateway does not list the keys"
  client ""; client_says; marked="$MARK"
  [ -n "$marked" ] || fail "the program in place of the backend was not answered with the key in use"
  client "$marked"

  say() { echo "$1: $2" | tee -a "$name-verdict.txt"; case "$1" in PROBLEM|unknown) rc=1;; esac; }
  echo "==> renew" | tee "$name-verdict.txt"
  # 1. The restart with the new key fails. It takes the five minutes that model-key.sh waits
  observe > "$name-refusing.jsonl" & OBSERVER=$!
  if scripts/model-key.sh renew > "$name-renewal.txt" 2>&1; then is=well; fi
  observed
  refusing="$(jq -r .mark "$name-refusing.jsonl" 2>/dev/null | sort -u)" || refusing=""   # of this attempt: before it there was no such pod
  if [ "$is" = well ]; then say PROBLEM "renewal: it ended well, although the backend does not start with the new key"; fi
  key_notes; new="$NEXT"
  if ! grep -q '^  restore: done' "$name-renewal.txt" || grep -q 'so the old one is used again' "$name-renewal.txt" || [ -z "$new" ] || [ "$new" = "$now" ]; then
    say unknown "renewal: it did not fail at the restart, so this case did not take place. See $name-renewal.txt"
  elif ! [[ "$refusing" =~ ^[a-zA-Z0-9-]+$ ]] || [ "$refusing" = "$marked" ]; then
    say unknown "renewal: no pod was seen that started with the new key and refused it, so it can have failed for another reason. See $name-renewal.txt"
  elif [ "$NOW" = "$now" ]; then say ok "renewal: a pod started with another key and refused it, the restart failed, and the old key is in place again"
  else say PROBLEM "renewal: the restart failed, but the old key is not in place"; fi
  # 2. A cold start, when nothing of before is running
  if [ $rc = 0 ]; then
    client_stop
    oc scale deployment/advisor -n dust-app --replicas=1 >/dev/null || fail "cannot start the program in place of the backend"
    if oc rollout status deployment/advisor -n dust-app --timeout=180s >/dev/null; then client_says; else MARK=""; fi
    if [ "$MARK" = "$marked" ]; then say ok "cold restart: a model answers the old key"; else say PROBLEM "cold restart: no model answers the old key"; fi
  fi
  # 3. The new key works, then it is revoked, then it is refused
  if [ $rc = 0 ]; then
    oc create -f - >/dev/null <<J || fail "cannot start the calls with the new key"
{"apiVersion": "batch/v1", "kind": "Job", "metadata": {"name": "trial-watch", "namespace": "dust-app", "labels": {"app.kubernetes.io/managed-by": "dust-trial"}},
 "spec": {"backoffLimit": 0, "activeDeadlineSeconds": 1200, "template": {"metadata": {"labels": {"dust/job": "model-key"}}, "spec": {"restartPolicy": "Never", $(pod_with_key watch advisor-model-next)}}}}
J
    for i in $(seq 1 24); do is="$(watch_says)" || is=""; [ -z "$is" ] || break; sleep "${WAIT_S:-5}"; done
    if [ "$is" = works ] && [ "$(watch_says mark)" != "$refusing" ]; then say unknown "new key: it is not the one that the pod refused at the restart"
    elif [ "$is" = works ]; then
      say ok "new key: a model answers it, and it is the one that the pod refused at the restart"
      "$PY" -I $HERE/key_search.py > "$name-search.txt" || rc=1   # now: both gateway keys, all pods and their logs are there
      tee -a "$name-verdict.txt" < "$name-search.txt"; rm -f "$name-search.txt"
      oc delete deployment advisor -n dust-app --cascade=foreground --wait --timeout=120s >/dev/null || fail "cannot remove the program in place of the backend"
      if scripts/model-key.sh > "$name-again.txt" 2>&1 && scripts/model-key.sh >> "$name-again.txt" 2>&1 && [ "$(grep -c '^the present key works and is kept$' "$name-again.txt")" = 2 ]; then
        key_notes
        key_job list && is="$(sorted)" || is="?"
        if [ "$NOW|$NEXT$OLD$PENDING|$is" = "$now||$all" ]; then say ok "run again, twice: the key in use is the same, the gateway has no other one than before, and the new key is gone"
        else say PROBLEM "run again: another key is in use, one was made, or the new one is still there"; fi
      else say unknown "run again: it did not end as it must. See $name-again.txt"; fi
      for i in $(seq 1 60); do is="$(watch_says)" || is=""; case "$is" in refused|"still works"|unclear) break;; esac; sleep "${WAIT_S:-5}"; done
      if [ "$is" = refused ]; then say ok "revoked key: it is refused"; else say PROBLEM "revoked key: five minutes later it is not refused (${is:-no word about it})"; fi
    else say unknown "new key: it is not shown that it worked, so a refusal would show nothing"; fi
  fi
  oc logs job/trial-watch -n dust-app > "$name-watch.jsonl" 2>/dev/null || true
  renewal_end "$name-keys.txt"
  part unchanged || rc=1   # and the key in use still works: else the gateway refuses everybody
  [ $rc = 0 ] && echo "passed: $name-verdict.txt" || { echo "NOT PASSED: $name-verdict.txt"; return 1; }
}
measure() {
  local name rc=0
  owned all
  name="$RESULT_DIR/$(date -u +%Y%m%dT%H%M%SZ)-measure"
  echo "waiting $((SETTLE * 3)) seconds without a call, so that the numbers are those of an idle gateway"
  sleep $((SETTLE * 3))
  measure_for "$name-idle.jsonl" sleep "$((SETTLE + 5 * ${WAIT_S:-5}))"
  measure_for "$name-in-use.jsonl" part delay || rc=1
  "$PY" -I $HERE/measure.py report "$name-idle.jsonl" "$name-in-use.jsonl" > "$name-verdict.txt" || rc=1
  cat "$name-verdict.txt"
  [ $rc = 0 ] && echo "all measured: $name-verdict.txt" || { echo "NOT ALL MEASURED: $name-verdict.txt"; return 1; }
}
measure_for() {   # $1 file, the rest: what is done meanwhile
  local file="$1" rc=0 i; shift
  "$PY" -I $HERE/measure.py watch > "$file" & OBSERVER=$!
  "$@" || rc=1
  for i in $(seq 1 60); do [ "$(wc -l < "$file")" -lt 2 ] || break; sleep 1; done   # two readings. Each asks for many things
  observed
  return $rc
}
search() {
  local name rc=0
  name="$RESULT_DIR/$(date -u +%Y%m%dT%H%M%SZ)-search-verdict.txt"
  "$PY" -I $HERE/key_search.py > "$name" || rc=1
  cat "$name"
  [ $rc = 0 ] && echo "passed: $name" || { echo "NOT PASSED: $name"; return 1; }
}

RESTORE=""
at_exit() {   # whatever happened: a changed port, key or limit does not stay
  local rc=$?
  observed
  [ -n "$RESTORE" ] || exit $rc
  trap '' INT TERM HUP
  echo "==> The usual settings again"
  if (models 8443); then echo "the usual settings are back"
  else echo "FAILED: the usual settings are NOT back. A changed port, key or limit may still be there. When the cause is gone run: trial.sh restore"; [ $rc != 0 ] || rc=1; fi
  exit $rc
}
trap at_exit EXIT
trap 'exit 130' INT
trap 'exit 143' TERM HUP
back() { models 8443; RESTORE=""; }
next_window() {   # one that this trial has not used, so that no earlier token counts. The first call shows whether that is so
  local n
  n="$(oc get namespace dust-trial -o jsonpath='{.metadata.annotations.dust/windows}')" || fail "cannot read namespace dust-trial"
  [[ "$n" =~ ^[0-9]{0,3}$ ]] || fail "the note dust/windows on namespace dust-trial is not a number"
  WINDOW="$((61 + 10#0$n))m"
  oc annotate namespace dust-trial --overwrite "dust/windows=$((1 + 10#0$n))" >/dev/null || fail "cannot write on namespace dust-trial"
}
run_part() {
  local rc=0 port
  WINDOW=""
  [ "$1" = search ] || models 8443
  case "$1" in
    closed) closed || rc=1;;
    calls) part calls || rc=1;;
    renew) renew || rc=1;;
    search) search || rc=1;;
    measure) measure || rc=1;;
    tls)
      RESTORE=yes
      for port in unknown-authority:8444 other-name:8445; do models "${port#*:}"; part tls "port=${port%:*}" || rc=1; done
      back;;
    limit)
      next_window
      owned all; RESTORE=yes
      "$PY" scripts/model-objects.py | jq --arg window "$WINDOW" '.items |= (map(select(.kind == "MaaSSubscription")) | map(.spec.modelRefs |= map(.tokenRateLimits = [{limit: 10, window: $window}])))' \
        | oc apply -f - || fail "cannot set the small limit"
      sleep "$SETTLE"
      part limit || rc=1
      back;;
    key)
      # First the old key, in this same attempt: else a gateway that already has the second one from before looks changed
      if part unchanged; then
        owned all; RESTORE=yes
        provider_key main 8443 second; sleep "$SETTLE"
        part key dust-main=second "before=$CALLS" || rc=1
      else rc=1; fi
      back;;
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
listed() { grep -q '^keys:' <<<"$OUT" && sed -n 's/^keys: *//p' <<<"$OUT"; }   # from the answer of key_job list
revoke_keys() {   # all that were made since "up" started. Then the list must show none of them
  local ids id old found="" n=0
  ids="$(oc get namespace dust-trial -o jsonpath='{.metadata.annotations.dust/keys-before}')" || return 1
  old=" $ids "
  id="$(oc get job model-key -n dust-model --ignore-not-found -o jsonpath='there {range .status.conditions[?(@.status=="True")]}{.type} {end}')" || return 1
  case "$id" in ""|*" Complete "*|*" Failed "*) ;; *) echo "a Job that makes a key is still running. It ends after five minutes at most"; return 1;; esac
  key_job list && ids="$(listed)" || return 1
  for id in $ids; do
    case "$old" in *" $id "*) continue;; esac
    key_job drop "$id" || { echo "key $id is not revoked"; return 1; }
    n=$((n + 1))
  done
  key_job list && ids="$(listed)" || return 1
  for id in $ids; do case "$old" in *" $id "*) ;; *) found="$found $id";; esac; done
  [ -z "$found" ] || { echo "still working:$found"; return 1; }
  oc annotate namespace dust-trial --overwrite dust/keys=revoked >/dev/null || return 1
  echo "gateway keys revoked: $n"
  [ "$old" = " none " ] || echo "WARN: keys from before the trial are left alone:$old"
}
down() {
  local keys kind name p s="" ns left
  ours || fail "there is no trial. Nothing is changed"
  owned
  keys="$(oc get namespace dust-trial -o jsonpath='{.metadata.annotations.dust/keys}')" || fail "cannot read namespace dust-trial. Nothing is changed"
  settle || { [ "${1:-}" = leave-keys ] && echo "WARN: a key that an account without the right got can be left. It works until it ends, 30 days at most"; } \
    || fail "it is not known whether all keys of the trial are revoked, so nothing is removed. To go on without that: trial.sh down leave-keys"
  case "$keys" in
    ""|revoked) ;;   # none was ever made, or an earlier run got this far
    *)
      if [ "${1:-}" = leave-keys ]; then echo "WARN: the gateway keys of the trial are not revoked. They work until they end, 30 days at most"
      else revoke_keys || fail "not all gateway keys of the trial are revoked, so nothing is removed. To go on without that: trial.sh down leave-keys"; fi;;
  esac
  owned
  # by name: only what "up" and the parts can have made
  for name in dust-main dust-second; do oc delete maasmodelrefs.$MAAS "$name" -n $KEYNS --ignore-not-found || fail "cannot remove $name"; done
  for kind in maassubscriptions maasauthpolicies; do oc delete $kind.$MAAS dust -n $KEYNS --ignore-not-found || fail "cannot remove the $kind"; done
  for name in dust-main dust-second; do oc delete externalmodels.$INF "$name" -n $KEYNS --ignore-not-found || fail "cannot remove $name"; done
  for p in main:8443 main:8444 main:8445 second:8443; do
    s="$(address_id "${p#*:}")" || fail "cannot name the addresses"
    s="${p%:*}-$s"
    oc delete externalproviders.$INF "dust-$s" -n $KEYNS --ignore-not-found || fail "cannot remove dust-$s"
    oc delete secret "maas-upstream-$s" -n $KEYNS --ignore-not-found || fail "cannot remove maas-upstream-$s"
  done
  left="$(taken any)" || fail "cannot look for what is left in $KEYNS"
  [ -z "$left" ] || fail "still there in $KEYNS: $(echo $left). Run trial.sh down again"
  for ns in dust-app dust-model dust-install dust-trial; do   # dust-trial last: it is the mark that a trial is there
    owned
    oc delete namespace $ns --ignore-not-found --wait --timeout=300s || fail "namespace $ns is not gone yet. Run trial.sh down again"
  done
  echo "removed. The gateway itself is as it was before"
}

COMMAND="${1:-}"
case "$COMMAND ${2:-}" in "up "|"closed "|"calls "|"tls "|"limit "|"key "|"renew "|"search "|"measure "|"run "|"restore "|"down "|"down leave-keys") ;; *) echo "usage: see the top of this file" >&2; exit 3;; esac
right_cluster
case "$COMMAND" in
  up) up;;
  down) down "${2:-}";;
  restore)
    ours || fail "there is no trial. Nothing is changed"
    models 8443; echo "the usual settings are back";;
  *)
    results
    ours || fail "there is no trial. Start it with: trial.sh up"
    owned all
    [ "$COMMAND" != run ] || COMMAND="closed calls tls limit key renew"
    [ "$COMMAND" != measure ] || { run_part measure || fail "not all numbers are there. The verdicts of the other parts stay as they are"; exit 0; }
    for p in $COMMAND; do run_part "$p" || fail "$p did not pass, so the trial stops here. No real key goes into the cluster"; done
    echo "passed: $COMMAND";;
esac
