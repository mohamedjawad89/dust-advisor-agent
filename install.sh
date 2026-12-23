#!/usr/bin/env bash
# Installs the dust advisor demo on OpenShift 4.22. Needs oc, signed in as a cluster admin, and git.
#   ./install.sh                 install, or run every step again
#   ./install.sh --step <name>   run one step again: operators rhoai images demo showroom gateway secrets model-key status
#                                secrets writes the model keys from install.env to the cluster again. After a change of
#                                an address or a model name run ./install.sh without --step
#                                model-key makes a new gateway key, switches to it and revokes the old one. It also
#                                finishes one that was cut short
# It starts two Argo CD applications and watches them. Their steps run as Jobs in the cluster (scripts/install-step.sh).
# Settings: install.env (see install.env.example), or the file named in INSTALL_ENV.
# A model key goes from install.env to one Secret, through standard input. It is never an argument, a setting of Argo CD,
# or part of any output, and no Job of the installer gets it.
# Rights: the account of the steps is cluster admin while they run. The CronJob install-guard takes that away in the
# cluster, also when this script is gone. Argo CD's controller becomes cluster admin and stays it: it creates the demo's
# namespaces, roles and operators' objects.
{ set +xva; } 2>/dev/null   # tracing would print the keys, and exporting would hand them to every program
set -euo pipefail
export LC_ALL=C   # else the language of the computer decides which characters a range like a-z holds
cd "$(dirname "$0")"
NS=dust-install GNS=openshift-gitops KEYNS=models-as-a-service
PARTS="base gateway"
ADMIN_S=14400   # seconds: how long this script watches, and the age at which install-guard removes the admin right (also in templates/installer.yaml)
die() { echo "install.sh: $*" >&2; exit 1; }

MODE=all STEP=""
case "${1:-}" in
  "") ;;
  --step) MODE=step STEP="${2:-}"; [[ "$STEP" =~ ^[a-z-]+$ ]] || die "usage: ./install.sh --step <name>";;
  *) die "unknown option. See the top of this file";;
esac

# ---- settings ----------------------------------------------------------------------------------------------------
NAMES="REPO_URL REPO_REVISION PROVIDER_ENDPOINT PROVIDER_KEY PROVIDER_MODEL
PROVIDER_FALLBACK_ENDPOINT PROVIDER_FALLBACK_KEY PROVIDER_FALLBACK_MODEL DUST_VIEWERS DUST_PRESENTERS"
unset $NAMES   # only the file counts, and nothing from it is exported to the programs started here
read_settings() {   # reads, never runs, the file. A bad line is named by its number: it may hold a key
  local f="$1" n=0 line name value mode
  [ -f "$f" ] || die "$f is not there. Copy install.env.example to install.env and fill it in"
  mode="$(stat -L -c %a "$f" 2>/dev/null || stat -L -f %Lp "$f")"
  [ -O "$f" ] || die "$f belongs to somebody else"
  case "$mode" in 600|400) ;; *) die "$f can be read by others (mode $mode). Run: chmod 600 $f";; esac
  while IFS= read -r line || [ -n "$line" ]; do
    n=$((n + 1)); line="${line%$'\r'}"
    [[ "$line" =~ ^[[:space:]]*(#.*)?$ ]] && continue
    [[ "$line" =~ ^([A-Z_]+)=(.*)$ ]] || die "$f line $n is not NAME=value"
    name="${BASH_REMATCH[1]}" value="${BASH_REMATCH[2]}"
    case " $(echo $NAMES) " in *" $name "*) ;; *) die "$f line $n: unknown setting";; esac
    if [[ "$value" =~ ^\"([^\"]*)\"[[:space:]]*$ || "$value" =~ ^\'([^\']*)\'[[:space:]]*$ ]]; then value="${BASH_REMATCH[1]}"; fi
    value="${value%"${value##*[![:space:]]}"}"
    case "$value" in *[!\ -~]*|*\"*|*\\*|*"<"*) die "$f line $n: $name holds a character that is not allowed, or is not filled in";; esac
    printf -v "$name" '%s' "$value"
  done < "$f"
}
SETTINGS="${INSTALL_ENV:-install.env}"
read_settings "$SETTINGS"

VALUES=""
add() { VALUES="$VALUES
          $1: \"$2\""; }
model_settings() {   # $1 prefix of the settings, $2 of the values: 1 when it is not filled in, stops when it is wrong
  local e="$1_ENDPOINT" k="$1_KEY" m="$1_MODEL" path
  # as the example has it, which names the models but no address: not filled in
  [ -n "${!k:-}" ] || { [ -n "${!e:-}" ] && [ -n "${!m:-}" ]; } || return 1
  [ -n "${!e:-}" ] && [ -n "${!k:-}" ] && [ -n "${!m:-}" ] || die "$e, $k and $m belong together: set all three"
  [[ "${!k}" != *" "* ]] || die "$k has a space in it"
  [[ "${!m}" =~ ^[A-Za-z0-9._:/-]+$ ]] || die "$m holds a character that is not allowed"
  [[ "${!e}" =~ ^https://([A-Za-z0-9.-]+)(:([0-9]+))?(/[A-Za-z0-9._/-]*)?$ ]] || die "$e must look like https://host/v1, without a name or key in it"
  path="${BASH_REMATCH[4]:-}"
  local host="${BASH_REMATCH[1]}" port="${BASH_REMATCH[3]:-443}" id
  path="${path%/}/chat/completions"
  add "$2_HOST" "$host"; add "$2_PORT" "$port"; add "$2_PATH" "$path"; add "$2_MODEL" "${!m}"
  # A short name for this destination. The Secret of the key carries it, so a key can only go where it was meant to go:
  # another address gets another Secret, and the gateway changes both at once.
  id="$(printf '%s' "$host:$port$path" | { sha256sum 2>/dev/null || shasum -a 256; } | cut -c1-10)"
  [[ "$id" =~ ^[0-9a-f]{10}$ ]] || die "sha256sum and shasum are missing"
  add "$2_ID" "$id"
  printf -v "$2_ID" '%s' "$id"; printf -v "$2_HOST" '%s' "$host"; printf -v "$2_PORT" '%s' "$port"; printf -v "$2_PATH" '%s' "$path"
}
no_secret_name() {   # $1 a setting with a model name, which is shown and goes into the Application: never a key or an address
  local x name; name="$(printf '%s' "${!1:-}" | tr '[:upper:]' '[:lower:]')"
  for x in "://" "${PROVIDER_KEY:-}" "${PROVIDER_FALLBACK_KEY:-}" "${MAIN_HOST:-}" "${SECOND_HOST:-}"; do
    x="$(printf '%s' "$x" | tr '[:upper:]' '[:lower:]')"
    [ -z "$x" ] || [[ "$name" != *"$x"* ]] || die "$1 holds a key or an address"
  done
}
MAIN="" SECOND="" MAIN_ID="" SECOND_ID="" MAIN_HOST="" SECOND_HOST=""
if model_settings PROVIDER MAIN; then MAIN=yes; fi
if model_settings PROVIDER_FALLBACK SECOND; then SECOND=yes; fi
[ -z "$SECOND" ] || [ -n "$MAIN" ] || die "PROVIDER_FALLBACK_* is set but PROVIDER_* is not"
[ -z "$MAIN" ] || no_secret_name PROVIDER_MODEL
[ -z "$SECOND" ] || no_secret_name PROVIDER_FALLBACK_MODEL
[ "$STEP" != secrets ] || [ -n "$MAIN" ] || die "PROVIDER_* is not filled in"
REPO_REVISION="${REPO_REVISION:-main}"
[[ "${REPO_URL:-}" =~ ^https://[A-Za-z0-9._:/-]+$ ]] || die "REPO_URL must be an https address without a name or key in it"
[[ "$REPO_REVISION" =~ ^[A-Za-z0-9][A-Za-z0-9._/-]*$ ]] || die "REPO_REVISION is not a branch, tag or commit"

command -v oc >/dev/null || die "oc is missing"
[ "$(oc auth can-i '*' '*' --all-namespaces 2>/dev/null)" = yes ] || die "sign in with oc as a cluster admin first"

# ---- one run at a time, and what the cluster says ----------------------------------------------------------------
# Every run has its own name. It is in the settings of the application, in every Job and in the sync itself, so a result
# or a Job of another run is never taken for this one.
RUN="$(date -u +%Y%m%d%H%M%S)-$RANDOM$RANDOM" LOCKED=""
look() {   # $1 application: one reading of it, into the variables below. 1 when it cannot be read
  local all first
  SEEN="" PHASE="" SRUN="" SREV="" ARUN="" AREV="" OP="" MSG=""   # S: of the last sync, A: in the settings, OP: a sync that waits or runs
  all="$(oc get application "$1" -n $GNS --ignore-not-found -o jsonpath='seen|{.status.operationState.phase}|{.status.operationState.operation.info[?(@.name=="run")].value}|{.status.operationState.syncResult.revision}|{.spec.source.helm.valuesObject.env.RUN}|{.spec.source.targetRevision}{"\n"}operation:{.operation}{"\n"}message:{.status.operationState.message}' 2>/dev/null)" || return 1
  [ -n "$all" ] || return 0   # not there
  first="${all%%$'\n'*}"; IFS='|' read -r SEEN PHASE SRUN SREV ARUN AREV <<<"$first"
  case "$all" in *$'\n'operation:*$'\n'message:*) ;; *) return 1;; esac
  OP="${all#*$'\n'operation:}"; MSG="${OP#*$'\n'message:}"; OP="${OP%%$'\n'message:*}"
}
at_rest() { [ -z "$OP" ] && case "$PHASE" in ""|Succeeded|Failed|Error) true;; *) false;; esac; }   # any other phase is still at work
right_note() {   # $1 binding: what becomes of the admin right when this script does not see the end
  echo "The CronJob install-guard looks every five minutes and takes the admin right away when the work is over, or when it is older than four hours."
  echo "To check:  oc get clusterrolebinding $1"
  echo "To remove: oc delete clusterrolebinding $1"
}
lock() {
  local out app jobs
  oc get ns $NS >/dev/null 2>&1 || oc create ns $NS >/dev/null || die "cannot create namespace $NS"
  oc create configmap install-lock -n $NS --from-literal=run="$RUN" >/dev/null 2>&1 \
    || die "another install.sh is at work, or one was killed. If none is: oc delete configmap install-lock -n $NS"
  LOCKED=yes
  out="$(oc get crd applications.argoproj.io --ignore-not-found -o name)" || die "cannot read the cluster"
  if [ -n "$out" ]; then
    for app in dust dust-gateway; do
      look "$app" || die "cannot read application $app"
      at_rest || die "application $app is still being installed. Try again when that ends"
    done
  fi
  jobs="$(oc get jobs -n $NS -l dust-install/again -o jsonpath='{.items[*].status.active}')" || die "cannot read the Jobs in $NS"
  [ -z "$jobs" ] || die "a single step is still running. Try again when it ends"
}
on_exit() { [ -z "$LOCKED" ] || oc delete configmap install-lock -n $NS --ignore-not-found >/dev/null 2>&1 || true; }
trap on_exit EXIT
STARTED=""
interrupted() {
  [ -z "$STARTED" ] || { echo "Stopped watching. The work goes on in the cluster."; right_note "$STARTED"; } >&2
  exit 130
}
trap interrupted INT TERM HUP
release() {   # $1 binding: takes the admin right away and makes sure
  local left
  if oc delete clusterrolebinding "$1" --ignore-not-found >/dev/null 2>&1 \
    && left="$(oc get clusterrolebinding "$1" --ignore-not-found -o name 2>/dev/null)" && [ -z "$left" ]; then return 0; fi
  echo "install.sh: could not confirm that the installer's admin right is gone. Run: oc delete clusterrolebinding $1" >&2
  return 1
}
warnings() {   # $1 Job: prints its warnings. 1 when there are some or the log cannot be read
  local log
  log="$(oc logs "job/$1" -n $NS 2>/dev/null)" || { echo "WARN: the log of Job $1 cannot be read"; return 1; }
  log="$(grep -A1 '^WARN:' <<<"$log" | grep -v '^--$')" || return 0
  printf '%s\n' "$log"; return 1
}

# ---- the model keys ----------------------------------------------------------------------------------------------
own_secret() {   # $1 Secret: stops when somebody else made it
  local owner
  owner="$(oc get secret "$1" -n $KEYNS --ignore-not-found -o jsonpath='there {.metadata.labels.app\.kubernetes\.io/managed-by}' 2>/dev/null)" \
    || die "cannot read Secret $1 in $KEYNS"
  case "$owner" in ""|"there dust-install") ;; *) die "Secret $1 in $KEYNS was not made by this installer. Nothing is changed";; esac
}
put_key() {   # $1 Secret, $2 name of the setting. The answer of oc can hold the key, so none of it is shown
  printf '{"apiVersion":"v1","kind":"Secret","type":"Opaque","metadata":{"name":"%s","namespace":"%s","labels":{"inference.llm-d.ai/ipp-managed":"true","app.kubernetes.io/managed-by":"dust-install"}},"stringData":{"api-key":"%s"}}' \
    "$1" "$KEYNS" "${!2}" | oc apply --server-side --field-manager=dust-install -f - >/dev/null 2>&1 \
    || die "could not write Secret $1 in $KEYNS (no right to, or something else changed it)"
  echo "Secret $1: written"
}
own_addresses() {   # stops unless everything in the gateway that uses a Secret we write sends its key to the address it is for
  # $1 keys: this run writes only the keys, so the gateway must also use these addresses already
  local kind all="" out n id host port path provider secret found type name owner one two models="" want=""
  local bad="does not fit the address in $SETTINGS, or was not made by this installer. No key is written. Look at it with"
  local start='{range .items[*]}{.kind}|{.metadata.name}|{.metadata.labels.app\.kubernetes\.io/managed-by}|'
  for kind in externalproviders externalmodels; do
    out="$(oc get crd $kind.inference.opendatahub.io --ignore-not-found -o name)" || die "cannot read the cluster"
    [ -n "$out" ] || continue
    case $kind in
      externalproviders) out='{.spec.endpoint}|{.spec.auth.secretRef.name}';;
      *) out='{.metadata.annotations.maas\.opendatahub\.io/port}|{range .spec.externalProviderRefs[*]}{.ref.name}={.path},{end}';;
    esac
    out="$(oc get $kind.inference.opendatahub.io -n $KEYNS -o jsonpath="$start$out{\"\\n\"}{end}")" || die "cannot read the $kind in $KEYNS. No key is written"
    all="$all$out"$'\n'
  done
  for n in main second; do
    id=MAIN; [ $n = main ] || id=SECOND
    host="${id}_HOST" port="${id}_PORT" path="${id}_PATH" id="${id}_ID"
    [ -n "${!id}" ] || continue
    provider="dust-$n-${!id}" secret="maas-upstream-$n-${!id}" found=""
    want="${want}dust-$n|$provider=${!path}, "
    while IFS='|' read -r type name owner one two; do
      if [ "$type" = ExternalProvider ] && { [ "$name" = "$provider" ] || [ "$two" = "$secret" ]; }; then
        [ "$name|$owner|$one|$two" = "$provider|dust-install|${!host}|$secret" ] || die "$type $name $bad: oc get externalprovider.inference.opendatahub.io $name -n $KEYNS -o yaml"
        found=yes
      elif [ "$type" = ExternalModel ] && [[ ",$two" == *",$provider="* ]]; then
        [ "$name|$owner|$one|$two" = "dust-$n|dust-install|${!port}|$provider=${!path}," ] || die "$type $name $bad: oc get externalmodel.inference.opendatahub.io $name -n $KEYNS -o yaml"
      fi
    done <<<"$all"
    [ -n "$found" ] || want="${want}not there "
  done
  [ "${1:-}" = keys ] || return 0
  while IFS='|' read -r type name owner one two; do   # in the order of their names, main first
    case "$type|$name" in "ExternalModel|dust-main"|"ExternalModel|dust-second") models="$models$name|$two ";; esac
  done <<<"$all"
  [ -z "$models" ] || [ "$models" = "$want" ] \
    || die "the address of a model in $SETTINGS is not the one in the cluster. Nothing is changed. Run ./install.sh without --step"
}
write_keys() {   # $1 keys: see own_addresses
  if [ -z "$MAIN" ]; then
    echo "WARN: PROVIDER_* is not filled in. The install goes on; the assistant will say that it is not ready."; return
  fi
  own_addresses "${1:-}"
  own_secret "maas-upstream-main-$MAIN_ID"
  [ -z "$SECOND" ] || own_secret "maas-upstream-second-$SECOND_ID"
  oc get ns "$KEYNS" >/dev/null 2>&1 || oc create ns "$KEYNS" >/dev/null
  put_key "maas-upstream-main-$MAIN_ID" PROVIDER_KEY
  [ -z "$SECOND" ] || put_key "maas-upstream-second-$SECOND_ID" PROVIDER_FALLBACK_KEY
}

# ---- one step ----------------------------------------------------------------------------------------------------
if [ "$MODE" = step ]; then
  # The Job of the last install, started again: same commit, same settings.
  lock
  if [ "$STEP" = model-key ]; then scripts/model-key.sh renew; exit; fi   # small Jobs of its own, without the admin right
  if [ "$STEP" = secrets ]; then
    write_keys keys
    there="$(oc get job install-secrets -n $NS --ignore-not-found -o name)" || die "cannot read the Jobs in $NS"
    [ -n "$there" ] || exit 0
  fi
  old="$(oc get job "install-$STEP" -n $NS --ignore-not-found -o jsonpath='{.metadata.annotations.dust-install/part}|{.metadata.annotations.dust-install/run}|{.metadata.annotations.dust-install/commit}|{.spec.activeDeadlineSeconds}')" \
    || die "cannot read the Jobs in $NS"
  IFS='|' read -r part run commit deadline <<<"$old"
  case "$part" in base) app=dust;; gateway) app=dust-gateway;; *) die "there is no step $STEP in the cluster. Run ./install.sh first";; esac
  look "$app" || die "cannot read application $app"
  [ "$SEEN" = seen ] && [ -n "$run" ] && [ -n "$commit" ] && [ "$run|$commit" = "$SRUN|$SREV" ] && [ "$run|$commit" = "$ARUN|$AREV" ] \
    || die "step $STEP in the cluster is not from the last install. Run ./install.sh"
  suspended="$(oc get cronjob install-guard -n $NS -o jsonpath='{.spec.suspend}')" && [ "$suspended" != true ] \
    || die "the CronJob install-guard is missing or off, so nothing would take the admin right away. Run ./install.sh"
  pod="$(oc get job "install-$STEP" -n $NS -o jsonpath='{.spec.template.spec}')" && [ -n "$pod" ] || die "cannot read Job install-$STEP"
  j="again-$STEP" b=dust-installer-again
  oc delete job "$j" -n $NS --ignore-not-found --wait >/dev/null || die "cannot remove the old Job $j"
  release $b || exit 1   # a new binding, so that its age is that of this run
  STARTED=$b
  oc create clusterrolebinding $b --clusterrole=cluster-admin --serviceaccount=$NS:installer >/dev/null || die "cannot give the installer its right"
  printf '{"apiVersion":"batch/v1","kind":"Job","metadata":{"name":"%s","namespace":"%s","labels":{"dust-install/again":"%s"}},"spec":{"backoffLimit":0,"activeDeadlineSeconds":%s,"template":{"metadata":{"labels":{"dust-install/step":"%s"}},"spec":%s}}}' \
    "$j" "$NS" "$STEP" "$deadline" "$STEP" "$pod" | oc create -f - >/dev/null || { release $b || true; die "cannot start Job $j"; }
  echo "step $STEP runs again (Job $j, commit $commit)"
  for i in $(seq 1 60); do oc logs "job/$j" -n $NS --tail=1 >/dev/null 2>&1 && break; sleep 5; done
  oc logs -f "job/$j" -n $NS 2>/dev/null || true
  missed=0 result=""
  while [ -z "$result" ]; do
    if st="$(oc get job "$j" -n $NS -o jsonpath='{.status.succeeded}/{.status.failed}' 2>/dev/null)"; then
      missed=0; case "$st" in 1/*) result=done;; */1) result=failed;; esac
    elif missed=$((missed + 1)); [ $missed -ge 5 ]; then result=unknown; fi
    [ "$SECONDS" -lt "${WATCH_LIMIT_S:-$ADMIN_S}" ] || result=unknown
    [ -n "$result" ] || sleep 5
  done
  [ "$result" != unknown ] || { right_note $b >&2; die "cannot tell how step $STEP ended: oc get job $j -n $NS"; }
  release $b || result="$result, but its admin right may still be there"
  [ "$result" = done ] || die "step $STEP: $result. See: oc logs job/$j -n $NS"
  warnings "$j" >/dev/null || die "step $STEP is not complete, see its WARN above"
  echo "step $STEP: done"; exit 0
fi

# ---- the commit --------------------------------------------------------------------------------------------------
if [[ "$REPO_REVISION" =~ ^[0-9a-f]{40}$ ]]; then REPO_COMMIT="$REPO_REVISION"
else
  command -v git >/dev/null || die "git is missing"
  refs="$(GIT_TERMINAL_PROMPT=0 git ls-remote "$REPO_URL" "refs/heads/$REPO_REVISION" "refs/tags/$REPO_REVISION" "refs/tags/$REPO_REVISION^{}")" \
    || die "cannot read $REPO_URL without a sign-in"
  heads="$(awk '$2 ~ /^refs\/heads\// {print $1}' <<<"$refs")"
  tags="$(awk '$2 ~ /^refs\/tags\// {c=$1} END {print c}' <<<"$refs")"   # the last line is the commit of a signed tag
  [ -z "$heads" ] || [ -z "$tags" ] || die "$REPO_REVISION is a branch and a tag. Name the commit instead"
  REPO_COMMIT="$heads$tags"
  [[ "$REPO_COMMIT" =~ ^[0-9a-f]{40}$ ]] || die "$REPO_URL has no branch or tag $REPO_REVISION"
fi
CLUSTER_DOMAIN="$(oc get ingresses.config.openshift.io cluster -o jsonpath='{.spec.domain}')"
[ -n "$CLUSTER_DOMAIN" ] || die "cannot read the domain of the cluster"
echo "Repository $REPO_URL, commit $REPO_COMMIT, run $RUN"
lock

# ---- OpenShift GitOps --------------------------------------------------------------------------------------------
echo "==> OpenShift GitOps"
if oc get deploy openshift-gitops-server -n $GNS >/dev/null 2>&1; then echo "already installed"
else
  oc apply -f - >/dev/null <<'YAML'
apiVersion: operators.coreos.com/v1alpha1
kind: Subscription
metadata: {name: openshift-gitops-operator, namespace: openshift-operators}
spec: {channel: latest, installPlanApproval: Automatic, name: openshift-gitops-operator, source: redhat-operators, sourceNamespace: openshift-marketplace}
YAML
  for i in $(seq 1 45); do oc get deploy openshift-gitops-server -n $GNS >/dev/null 2>&1 && break
    echo "$(date +%T) waiting for the operator ($i/45)"; sleep 20; done
fi
oc rollout status deploy/openshift-gitops-server -n $GNS --timeout=600s
echo "Argo CD's controller is cluster admin from now on, also after this install."
oc adm policy add-cluster-role-to-user cluster-admin -z openshift-gitops-argocd-application-controller -n $GNS >/dev/null
# With OpenShift AI on the cluster the controller stalls at its default of 2 GB.
limit="$(oc get argocd openshift-gitops -n $GNS -o jsonpath='{.spec.controller.resources.limits.memory}')" small=""
case "$limit" in *Gi) [ "${limit%Gi}" -ge 4 ] 2>/dev/null || small=yes;; *Mi) [ "${limit%Mi}" -ge 4096 ] 2>/dev/null || small=yes;; "") small=yes;; esac
if [ -n "$small" ]; then
  echo "memory of the Argo CD controller: ${limit:-not set} to 4Gi"
  oc patch argocd openshift-gitops -n $GNS --type merge -p '{"spec":{"controller":{"resources":{"limits":{"cpu":"2","memory":"4Gi"},"requests":{"cpu":"500m","memory":"2Gi"}}}}}' >/dev/null
  for i in $(seq 1 20); do
    [ "$(oc get sts openshift-gitops-application-controller -n $GNS -o jsonpath='{.spec.template.spec.containers[0].resources.limits.memory}')" = 4Gi ] && break; sleep 5; done
  oc delete pod openshift-gitops-application-controller-0 -n $GNS --ignore-not-found >/dev/null   # else a pod that is not ready stays
  oc rollout status sts/openshift-gitops-application-controller -n $GNS --timeout=300s
fi

echo "==> Model keys"
write_keys

# ---- the applications --------------------------------------------------------------------------------------------
add REPO_URL "$REPO_URL"; add REPO_COMMIT "$REPO_COMMIT"; add RUN "$RUN"; add CLUSTER_DOMAIN "$CLUSTER_DOMAIN"
add DUST_VIEWERS "${DUST_VIEWERS:-}"; add DUST_PRESENTERS "${DUST_PRESENTERS:-}"
start() {   # $1 application, $2 part
  oc apply -f - >/dev/null <<YAML || die "cannot write application $1"
apiVersion: argoproj.io/v1alpha1
kind: Application
metadata: {name: $1, namespace: $GNS}
spec:
  project: default
  destination: {server: https://kubernetes.default.svc, namespace: $NS}
  source:
    repoURL: "$REPO_URL"
    targetRevision: "$REPO_COMMIT"
    path: gitops/bootstrap
    helm:
      valuesObject:
        part: $2
        env:$VALUES
  # No automatic sync: a sync runs every step, so only install.sh starts one.
YAML
  STARTED="dust-installer-$2"
  oc patch application "$1" -n $GNS --type merge \
    -p '{"operation":{"initiatedBy":{"username":"install.sh"},"info":[{"name":"run","value":"'"$RUN"'"}],"sync":{"revision":"'"$REPO_COMMIT"'","syncStrategy":{"hook":{}}}}}' >/dev/null \
    || die "cannot start the sync of $1"
}
job_state() { oc get job "$1" -n $NS -o jsonpath='{.metadata.annotations.dust-install/run}/{.status.succeeded}/{.status.failed}/{.status.active}' 2>/dev/null || true; }   # for the screen only
watch() {   # $1 application, $2 part. 0: this run succeeded. 1: it failed. 2: cannot tell
  local missed=0 line s st cur last=""
  while :; do
    if look "$1" && [ "$SEEN" = seen ]; then
      if at_rest; then
        if [ "$SRUN" = "$RUN" ]; then
          case "$PHASE" in
            Succeeded)
              [ "$SREV" = "$REPO_COMMIT" ] || { echo "$1 was installed from commit ${SREV:-unknown}, not from the one asked for"; return 1; }
              [ "$ARUN|$AREV" = "$RUN|$REPO_COMMIT" ] || { echo "the settings of $1 were changed during the install"; return 1; }
              return 0;;
            Failed|Error)
              echo "$1 stopped: $MSG"
              for s in $(steps "$2"); do
                case "$(job_state "install-$s")" in "$RUN"/1/*) ;; "$RUN"/*/1/*) echo "--- step $s, last lines:"; oc logs "job/install-$s" -n $NS --tail=30 2>/dev/null || true;; esac
              done
              return 1;;
          esac
        fi
        missed=$((missed + 1))   # nothing waits and the result is not ours: right after the start, or another sync
      else missed=0; fi
    else missed=$((missed + 1)); PHASE=unknown; fi
    [ "$missed" -lt 6 ] || { echo "the status of $1 cannot be read, or belongs to another run"; return 2; }
    [ "$SECONDS" -lt "${WATCH_LIMIT_S:-$ADMIN_S}" ] || { echo "$1 is not finished after $((SECONDS / 60)) minutes"; return 2; }
    line="" cur=""
    for s in $(steps "$2"); do
      st="$(job_state "install-$s")"
      case "$st" in "$RUN"/1/*) line="$line $s:done";; "$RUN"/*/1/*) line="$line $s:FAILED";; "$RUN"/*/*/1) line="$line $s:running"; cur=$s;; esac
    done
    st="${PHASE:-Pending}:${line:- starting}"
    [ -z "$cur" ] || st="$st | $(oc logs "job/install-$cur" -n $NS --tail=1 2>/dev/null | cut -c1-120)"
    [ "$st" = "$last" ] || echo "$(date +%T) $st"; last="$st"
    sleep "${WATCH_S:-20}"
  done
}
steps() { [ "$1" != base ] || echo image; sed -n "s/^ *- {part: $1, name: \([a-z-]*\),.*/\1/p" gitops/bootstrap/values.yaml; }
bad=""
for part in $PARTS; do
  app=dust; [ "$part" = base ] || app="dust-$part"
  echo "==> Application $app, https://$(oc get route openshift-gitops-server -n $GNS -o jsonpath='{.spec.host}')/applications/$GNS/$app"
  start "$app" "$part"
  rc=0; watch "$app" "$part" || rc=$?
  # Unknown end: the work may still go on, so the right stays until install-guard sees that it is over.
  [ $rc != 2 ] || { right_note "dust-installer-$part" >&2; die "cannot tell how $app ended. Look at it in Argo CD"; }
  release "dust-installer-$part" || bad="$bad admin-right"
  if [ $rc != 0 ]; then bad="$bad $app"; [ "$part" != base ] || break; fi
  for s in $(steps "$part"); do [ $rc != 0 ] || warnings "install-$s" || bad="$bad $s"; done
done
[ -z "$bad" ] || die "not complete:$bad. Fix the cause and run ./install.sh again, or one step with --step"
echo "Installed."
