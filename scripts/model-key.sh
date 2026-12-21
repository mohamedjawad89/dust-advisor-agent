#!/usr/bin/env bash
# model-key.sh [renew] : the gateway key of the advisor. Without renew it makes one only when there is none, when it is
# refused or when fewer than 7 days are left. This script starts Jobs and never sees a key. The Jobs have small rights
# (gitops/platform/model/accounts.yaml), and their code is that of the installed commit.
# The old key works until the backend runs with the new one, so a restart at any moment finds a working key.
set -euo pipefail
W="${GATEWAY_WAIT_S:-5}" MODE="${1:-}"
fail() { echo "FAILED: $*"; exit 1; }
command -v jq >/dev/null || fail "jq is missing"
job() {   # $1 namespace, $2 part of the work, $3 key to keep. Leaves the last lines in OUT. 1: it failed. Stops when it cannot tell
  local name="model-key-$2-$(date +%s)" i state=""
  oc create job "$name" -n "$1" --from=cronjob/model-key --dry-run=client -o json \
    | jq --arg mode "$2" --arg keep "${3:-}" '.spec.template.spec.containers[0].env += [{name: "MODE", value: $mode}, {name: "KEEP", value: $keep}]' \
    | oc create -f - >/dev/null || fail "cannot start Job $name in $1"
  for i in $(seq 1 90); do
    state="$(oc get job "$name" -n "$1" -o jsonpath='{.status.succeeded}/{.status.failed}' 2>/dev/null)" || state=""
    case "$state" in 1/*|*/1) break;; esac
    sleep "$W"
  done
  OUT="$(oc logs "job/$name" -n "$1" --tail=20 2>/dev/null)" || OUT="its log cannot be read"
  sed "s/^/  $2: /" <<<"$OUT"
  case "$state" in 1/*) return 0;; */1) return 1;; esac
  fail "cannot tell how Job $name in $1 ended. Nothing more is done"
}
key_id() { oc get secret advisor-model -n dust-app -o jsonpath='{.metadata.annotations.dust/key-id}'; }   # of the key in use
restart_backend() {   # it starts only when it is ready, and it is ready also without a model
  local there
  there="$(oc get deployment advisor -n dust-app --ignore-not-found -o name)" || return 1
  [ -n "$there" ] || { echo "the backend is not installed yet"; return 0; }
  oc rollout restart deployment/advisor -n dust-app >/dev/null && oc rollout status deployment/advisor -n dust-app --timeout=300s
}

models="$(oc get configmap dust-models -n dust-model -o jsonpath='{.data.names}')" || fail "the models are not set up. Run ./install.sh first"
[ -n "$models" ] || { echo "no model is set in install.env, so there is no key to make"; exit 0; }
if [ "$MODE" != renew ]; then
  job dust-app check || fail "the present key could not be checked. It is left as it is"
  case "$OUT" in *"result: ok"*) echo "the present key works and is kept"; exit 0;; *"result: renew"*) ;; *) fail "the check gave no result";; esac
fi
old="$(key_id)" || fail "cannot read the notes of Secret advisor-model"
job dust-model make || fail "there is no new key. The one in use has not changed"
job dust-app switch || fail "the new key was not put in place completely. Run ./install.sh --step model-key again"
new="$(key_id)" || fail "cannot read the notes of Secret advisor-model"
[ -n "$new" ] && [ "$new" != "$old" ] || fail "the new key is not in place"
if ! restart_backend; then
  [ -n "$old" ] || fail "the backend does not start with the new key, and there is no older one"
  job dust-app restore || fail "the backend does not start with the new key, and the old one could not be put back"
  restart_backend || fail "the backend starts with neither key. Both still work"
  job dust-model tidy "$old" || fail "the old key is back in use. The new one is not revoked: $new"
  fail "the backend does not start with the new key. The old one is back in use and the new one is revoked"
fi
job dust-model tidy "$new" || fail "the new key is in use, but older ones may still work: ${old:-unknown}. Run ./install.sh --step model-key again"
job dust-app settle || fail "the new key is in use and the old one is revoked, but a copy of the old one is left in Secret advisor-model-previous"
echo "the new gateway key is in use"
