#!/usr/bin/env bash
# model-key.sh            the gateway key of the advisor: finishes what an earlier run left, then makes a key only when
#                         there is none, when the gateway says it is gone, or when fewer than 7 days are left
# model-key.sh renew      the same, and always makes a new one
# model-key.sh drop <id>  revokes a key that nothing uses
# model-key.sh status     says how the key is and changes nothing. With "call" it also calls every model (scripts/status.sh)
# This script starts Jobs and never sees a key. The Jobs have small rights (gitops/platform/model/accounts.yaml), and
# their code is that of the installed commit. The notes on the three Secrets say how far a renewal is:
#   advisor-model-next: a new key, marked when tested. advisor-model: the key in use, marked as pending until the backend
#   runs with it and the old key is revoked. advisor-model-previous: the old key, until it is revoked.
# The old key works until then, so a restart at any moment finds a working key. Only keys named in these notes are revoked.
set -euo pipefail
W="${GATEWAY_WAIT_S:-5}" MODE="${1:-}" OURS=dust-install models="" SEEN=" " RESTARTED=""   # SEEN: when each key ends that this run has tried
fail() { echo "FAILED: $*"; exit 1; }
command -v jq >/dev/null || fail "jq is missing"
idle() {   # $1 namespace. One Job at a time: its fixed name is the lock. A finished one is removed
  local state
  state="$(oc get job model-key -n "$1" --ignore-not-found -o jsonpath='there|{.metadata.labels.app\.kubernetes\.io/managed-by}| {range .status.conditions[?(@.status=="True")]}{.type} {end}')" || fail "cannot read Job model-key in $1"
  case "$state" in
    "") ;;
    "there|$OURS|"*) ;;
    *) fail "Job model-key in $1 was not made by this installer. Nothing is changed";;
  esac
  case "$state" in
    "") ;;
    *" Complete "*|*" Failed "*) oc delete job model-key -n "$1" --cascade=foreground --wait --timeout=60s >/dev/null || fail "cannot remove the finished Job model-key in $1";;
    *) fail "Job model-key in $1 from another run is not finished. It ends after five minutes at most. Try again then";;
  esac
}
job() {   # $1 namespace, $2 part of the work, $3 id of a key. Leaves the last lines in OUT. 1: it failed. Stops when it cannot tell
  local i state=""
  idle "$1"
  oc create job model-key -n "$1" --from=cronjob/model-key --dry-run=client -o json \
    | jq --arg mode "$2" --arg id "${3:-}" --arg models "$models" --arg ours $OURS '.metadata.labels["app.kubernetes.io/managed-by"] = $ours
        | .spec.template.spec.containers[0].env += [{name: "MODE", value: $mode}, {name: "ID", value: $id}, {name: "MODELS", value: $models}]' \
    | oc create -f - >/dev/null || fail "cannot start Job model-key ($2) in $1"
  for i in $(seq 1 90); do
    state="$(oc get job model-key -n "$1" -o jsonpath='there {range .status.conditions[?(@.status=="True")]}{.type} {end}' 2>/dev/null)" || state=""
    case "$state" in *" Complete "*|*" Failed "*) break;; esac
    sleep "$W"
  done
  OUT="$(oc logs job/model-key -n "$1" --tail=20 2>/dev/null)" || OUT="its log cannot be read"
  sed "s/^/  $2: /" <<<"$OUT"
  case "$state" in *" Complete "*) return 0;; *" Failed "*) return 1;; esac
  fail "cannot tell how Job model-key ($2) in $1 ended. Nothing more is done"
}
look() {   # how far the renewal is: the notes of the three Secrets in one reading, never the keys
  local all name id tested pending n=0
  all="$(oc get secret advisor-model advisor-model-next advisor-model-previous -n dust-app \
    -o jsonpath='{range .items[*]}{.metadata.name}|{.metadata.annotations.dust/key-id}|{.metadata.annotations.dust/key-tested}|{.metadata.annotations.dust/key-pending}{"\n"}{end}')" \
    || fail "cannot read the notes of the Secrets in dust-app"
  NOW="" PENDING="" NEXT="" TESTED="" OLD=""
  while IFS='|' read -r name id tested pending; do
    case "$name" in
      advisor-model) NOW="$id" PENDING="$pending" n=$((n + 1));;
      advisor-model-next) NEXT="$id" TESTED="$tested" n=$((n + 1));;
      advisor-model-previous) OLD="$id" n=$((n + 1));;
    esac
  done <<<"$all"
  [ $n = 3 ] || fail "the three Secrets of the key are not all in dust-app. Run ./install.sh --step secrets"
}
backend() { oc get deployment advisor -n dust-app --ignore-not-found -o name; }
restart_backend() {
  local there
  [ -z "$RESTARTED" ] || [ "$RESTARTED" != "$NOW" ] || return 0   # this run has done it with this key
  there="$(backend)" || fail "cannot look for the backend"
  [ -n "$there" ] || { echo "the backend is not installed yet"; return 0; }
  oc rollout restart deployment/advisor -n dust-app >/dev/null && oc rollout status deployment/advisor -n dust-app --timeout=300s && RESTARTED="$NOW"
}
# The backend is ready also when no model answers it, so a restart proves nothing about the key. Asked from inside its pod, it
# calls each model with the key it started with, for at most 28 seconds (advisor.limit.second), and says "ok" or a fixed word for each. One "ok" proves the key.
backend_answers() {
  local there said i
  there="$(backend)" || return 1
  [ -n "$there" ] || return 0
  for i in 1 2 3; do
    [ $i = 1 ] || sleep "$W"
    said="$(oc exec deployment/advisor -n dust-app -c advisor -- timeout 35 bash -c \
      'exec 3<>/dev/tcp/127.0.0.1/8082 || exit 0; printf "GET /models HTTP/1.0\r\n\r\n" >&3; cat <&3' </dev/null 2>/dev/null)" || said=""
    case "$said" in "HTTP/1."[01]" 200"*) ;; *) said="";; esac
    said="$(sed -nE 's/^((first|second): [a-z_]+)$/\1/p' <<<"$said")"
    echo "  the backend calls the models: ${said:-it cannot be asked}" | tr '\n' ' '; echo
    case $'\n'"$said"$'\n' in *": ok"$'\n'*) return 0;; esac
  done
  return 1
}

# Notes can be old. So a key takes over, and another one is revoked, only after a call in this run showed which one works.
# While both work, the one with 7 days or more is kept, the newer one first. If neither has that, the one that lasts longer.
ends() {   # $1 id of a key in one of the three Secrets. ENDS: its last second, or -1 when no model answers it
  ENDS=-1
  [ -n "$1" ] || return 0
  case "$SEEN" in *" $1="*) ;; *)
    job dust-app prove "$1" || fail "it is not known whether key $1 works. Nothing more is changed"
    if [[ "$OUT" =~ "result: ok, ends: "([0-9]+) ]]; then SEEN="$SEEN$1=${BASH_REMATCH[1]} "; else SEEN="$SEEN$1=-1 "; fi;;
  esac
  ENDS="${SEEN#* $1=}"; ENDS="${ENDS%% *}"
}
works() { ends "$1"; [ "$ENDS" -ge 0 ]; }
better() {   # $1 the newer key, $2 the older one: whether the newer one is to be kept
  local newer
  ends "$1"; newer=$ENDS
  [ "$newer" -ge 0 ] || return 1
  [ $((newer - $(date +%s))) -lt 604800 ] || return 0   # 7 days
  ends "$2"; [ "$newer" -ge "$ENDS" ]
}
gone() { job dust-model state "$1" || return 1; case "$OUT" in *"result: gone"*) return 0;; *) return 1;; esac; }
takes_over() {   # whether the key in advisor-model-next is to be used. If not, it can be revoked. Stops when neither is safe
  [ "$TESTED" = yes ] || [ -n "$PENDING" ] || return 1
  if better "$NEXT" "$NOW"; then return 0; fi
  if works "$NOW"; then return 1; fi
  gone "$NEXT" || fail "no model answers a call with a key that is there, so none is changed or revoked. Try again when the models answer"
  return 1
}

recover() {   # brings what the notes show to its end. Afterwards one key is in use and nothing is left over
  look
  if [ -n "$NEXT" ]; then
    if [ "$NEXT" = "$NOW" ]; then job dust-app clear || fail "Secret advisor-model-next could not be emptied"
    elif [ -n "$PENDING" ] && works "$NOW"; then   # on the way back: the backend may still run with the key in advisor-model-next
      restart_backend || fail "the older key $NOW is in place again, but the backend does not start with it. Key $NEXT is not revoked"
      backend_answers || fail "the older key $NOW is in use again, but it is not proven that the backend can call a model with it. So key $NEXT is not revoked yet"
      drop_next
    elif takes_over; then job dust-app switch || fail "the new key was not put in place completely"
    else drop_next; fi
    look
  fi
  if [ -n "$PENDING" ] || [ -n "$OLD" ]; then finish; fi
}
drop_next() {
  job dust-model drop "$NEXT" || fail "a key that is not used could not be revoked: $NEXT"
  job dust-app clear || fail "Secret advisor-model-next could not be emptied"
}
finish() {
  local lost=""
  if [ -n "$OLD" ] && [ "$OLD" != "$NOW" ] && ! better "$NOW" "$OLD"; then
    if works "$OLD"; then
      job dust-app restore || fail "the new key does not work or ends sooner, and the old one could not be put back"
      echo "the new key does not work or ends sooner, so the old one is used again"
      recover; return
    fi
    gone "$OLD" || fail "no model answers a call with the new key or the old one, so none is changed or revoked. Try again when the models answer"
    lost=yes
  fi
  if ! restart_backend; then
    [ -n "$OLD" ] && [ "$OLD" != "$NOW" ] || fail "the backend does not start, and there is no older key to go back to"
    works "$OLD" || fail "the backend does not start with the new key. No model answers the old one, so the new one stays"
    job dust-app restore || fail "the backend does not start with the new key, and the old one could not be put back"
    recover
    fail "the backend does not start with the new key. The old one is back in use and the new one is revoked"
  fi
  if [ -n "$OLD" ] && [ "$OLD" != "$NOW" ]; then
    [ -n "$lost" ] || backend_answers || fail "the new key is in use, but it is not proven that the backend can call a model with it. So the old key $OLD is not revoked yet"
    job dust-model drop "$OLD" || fail "the new key is in use, but the old one may still work: $OLD"
  fi
  job dust-app settle || fail "the new key is in use and the old one does not work any more, but a copy of it may be left in Secret advisor-model-previous"
}

idle dust-app; idle dust-model
if [ "$MODE" = drop ]; then
  look; id="${2:-}"
  [[ "$id" =~ ^[A-Za-z0-9._-]+$ ]] || fail "usage: $0 drop <id>"
  case " $NOW $NEXT $OLD " in *" $id "*) fail "key $id is in use or part of a renewal";; esac
  job dust-model drop "$id" || fail "key $id is not revoked"
  exit 0
fi
models="$(oc get configmap dust-models -n dust-model -o jsonpath='{.data.names}')" || fail "the models are not set up. Run ./install.sh first"
[ -n "$models" ] || { echo "no model is set in install.env, so there is no key to make"; exit 0; }
if [ "$MODE" = status ]; then   # each line: how it is, what was looked at, what was found. scripts/status.sh reads them
  renew="To make a new one: ./install.sh --step model-key" record=""
  look
  [ -z "$NEXT$PENDING$OLD" ] || echo "PROBLEM: renewal: it is not finished. Run ./install.sh --step model-key"
  [ -n "$NOW" ] || { echo "PROBLEM: gateway key: there is none. $renew"; exit 0; }
  # First what the gateway has on record for this key. A refusal further down can also come from a policy, so only this
  # record says whether a new key would help
  if job dust-model state "$NOW"; then case "$OUT" in "result: active") record=active;; "result: gone") record=gone;; esac; fi
  case "$record" in
    active) echo "ok: gateway key: the gateway has it on record as active";;
    gone) echo "PROBLEM: gateway key: it is revoked or has ended. $renew";;
    *) echo "unknown: gateway key: whether it is still active. The gateway does not say, or the log of the Job cannot be read";;
  esac
  refused() {   # why, as far as it is known
    case "$record" in gone) echo "The key is revoked or has ended";; *) echo "Cause unknown: look at the policy, the subscription and the address of the model";; esac
  }
  if job dust-app check; then
    days=""; [[ "$OUT" =~ "days left: "([0-9]+) ]] && days="${BASH_REMATCH[1]}"
    case $'\n'"$OUT"$'\n' in
      *$'\n'"result: ok"$'\n'*)
        if [ -n "$days" ]; then echo "ok: model list: the gateway gives it for this key, which has $days more days"
        else echo "unknown: model list: when the key ends"; fi
        if [[ "$OUT" =~ "models: "([^$'\n']*) ]]; then
          listed=" ${BASH_REMATCH[1]} "
          for n in $models; do
            case "$listed" in *" $n "*) echo "ok: name $n: the gateway lists it";; *) echo "PROBLEM: name $n: the gateway does not list it for this key. Run ./install.sh --step secrets";; esac
          done
        else echo "unknown: model list: it cannot be understood"; fi;;
      *$'\n'"no key yet"$'\n'*) echo "PROBLEM: gateway key: Secret advisor-model has no usable key or end date. $renew";;
      *$'\n'"result: renew"$'\n'*) echo "PROBLEM: gateway key: it ends in ${days:-less than 7} days. $renew";;
      *$'\n'"result: refused"$'\n'*) echo "PROBLEM: model list: the gateway refuses it. $(refused)";;
      *) echo "unknown: model list: the check gave no result";;
    esac
  else
    case "$OUT" in
      *"FAILED: the gateway does not answer"*) echo "PROBLEM: model list: ${OUT##*FAILED: }";;
      *) echo "unknown: model list: the check did not end well: $(tail -n 1 <<<"$OUT")";;
    esac
  fi
  if [ "${2:-}" = call ]; then
    job dust-app ask || { echo "unknown: call: the models could not be called: $(tail -n 1 <<<"$OUT")"; exit 0; }
    for n in $models; do
      did="$(sed -n "s/^$n: //p" <<<"$OUT")"
      case "$did" in
        "tool call") echo "ok: call $n: it answers and asks for a tool with the right numbers";;
        "no tool call") echo "PROBLEM: call $n: it answers, but does not ask for the tool";;
        "a tool call that cannot be used") echo "PROBLEM: call $n: it answers, but with $did";;
        "status 401"|"status 403") echo "PROBLEM: call $n: it is refused ($did). $(refused)";;
        "status 0") echo "PROBLEM: call $n: no answer";;
        "status "[1-9]*) echo "PROBLEM: call $n: no usable answer ($did)";;
        *) echo "unknown: call $n: the Job says nothing about it";;
      esac
    done
  fi
  exit 0
fi
recover
if [ "$MODE" != renew ]; then
  job dust-app check || fail "the present key could not be checked. It is left as it is"
  case "$OUT" in
    *"result: ok"*) echo "the present key works and is kept"; exit 0;;
    *"result: renew"*) ;;
    *"result: refused"*)
      job dust-model state "$NOW" || fail "the gateway refuses the present key and does not say why. It is left as it is"
      case "$OUT" in
        "result: gone") ;;
        "result: active") fail "the gateway refuses the present key, but has it on record as active. Cause unknown: look at the policy and the subscription. The key is left as it is";;
        *) fail "the gateway refuses the present key, and its record of the key cannot be read. It is left as it is";;
      esac;;
    *) fail "the check gave no result";;
  esac
fi
job dust-model make || fail "there is no new key. The one in use has not changed"
look; SEEN="$SEEN$NEXT=9999999999 "   # make has just called a model with it, and it has 7 days or more
recover
look
[ -n "$NOW" ] && [ -z "$NEXT$OLD$PENDING" ] || fail "the renewal is not complete. Run this step again"
echo "the new gateway key is in use"
if job dust-model list; then
  for id in ${OUT#*keys: }; do [ "$id" = "$NOW" ] || echo "key $id also works, and nothing here uses it. To revoke it: scripts/model-key.sh drop $id"; done
else echo "whether other keys are left over is not known"; fi
