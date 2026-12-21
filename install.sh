#!/usr/bin/env bash
# Installs the dust advisor demo on OpenShift 4.22. Needs oc, signed in as a cluster admin, and git.
#   ./install.sh                 install, or run every step again
#   ./install.sh --step <name>   run one step again: operators rhoai secrets
#                                (secrets writes the model keys from install.env to the cluster again)
# It starts two Argo CD applications and watches them. Their steps run as Jobs in the cluster (scripts/install-step.sh).
# Settings: install.env (see install.env.example), or the file named in INSTALL_ENV.
# A model key goes from install.env to one Secret, through standard input. It is never an argument, a setting of Argo CD,
# or part of any output, and no Job of the installer gets it.
{ set +xva; } 2>/dev/null   # tracing would print the keys, and exporting would hand them to every program
set -euo pipefail
cd "$(dirname "$0")"
NS=dust-install GNS=openshift-gitops KEYNS=models-as-a-service
PARTS="base"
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

HOST="" PORT="" BASEPATH=""
split_endpoint() {   # $1 name of the setting: sets HOST, PORT and BASEPATH
  local v="${!1}"
  [[ "$v" =~ ^https://([A-Za-z0-9.-]+)(:([0-9]+))?(/[A-Za-z0-9._/-]*)?$ ]] || die "$1 must look like https://host/v1, without a name or key in it"
  HOST="${BASH_REMATCH[1]}" PORT="${BASH_REMATCH[3]:-443}" BASEPATH="${BASH_REMATCH[4]:-}"
  BASEPATH="${BASEPATH%/}"
}
model_settings() {   # $1 prefix: 0 when all three are set, 1 when none is, stops when some are missing
  local e="$1_ENDPOINT" k="$1_KEY" m="$1_MODEL"
  [ -n "${!k:-}${!m:-}" ] || return 1   # the example fills in only the address
  [ -n "${!e:-}" ] && [ -n "${!k:-}" ] && [ -n "${!m:-}" ] || die "$e, $k and $m belong together: set all three"
  [[ "${!k}" != *" "* ]] || die "$k has a space in it"
  [[ "${!m}" =~ ^[A-Za-z0-9._:/-]+$ ]] || die "$m holds a character that is not allowed"
}
MAIN="" SECOND=""
if model_settings PROVIDER; then MAIN=yes; fi
if model_settings PROVIDER_FALLBACK; then SECOND=yes; fi
[ -z "$SECOND" ] || [ -n "$MAIN" ] || die "PROVIDER_FALLBACK_* is set but PROVIDER_* is not"

command -v oc >/dev/null || die "oc is missing"
[ "$(oc auth can-i '*' '*' --all-namespaces 2>/dev/null)" = yes ] || die "sign in with oc as a cluster admin first"

# ---- the model keys ----------------------------------------------------------------------------------------------
put_key() {   # $1 Secret, $2 name of the setting. The answer of oc can hold the key, so none of it is shown
  printf '{"apiVersion":"v1","kind":"Secret","type":"Opaque","metadata":{"name":"%s","namespace":"%s","labels":{"inference.llm-d.ai/ipp-managed":"true"}},"stringData":{"api-key":"%s"}}' \
    "$1" "$KEYNS" "${!2}" | oc apply --server-side --force-conflicts --field-manager=dust-install -f - >/dev/null 2>&1 \
    || die "could not write Secret $1 in $KEYNS"
  echo "Secret $1: written"
}
write_keys() {
  if [ -z "$MAIN" ]; then
    echo "WARN: PROVIDER_* is not filled in. The install goes on; the assistant will say that it is not ready."; return
  fi
  oc get ns "$KEYNS" >/dev/null 2>&1 || oc create ns "$KEYNS" >/dev/null
  put_key maas-upstream-main PROVIDER_KEY
  [ -z "$SECOND" ] || put_key maas-upstream-second PROVIDER_FALLBACK_KEY
}
if [ "$STEP" = secrets ]; then
  [ -n "$MAIN" ] || die "PROVIDER_* is not filled in"
  write_keys
  oc get job install-secrets -n $NS >/dev/null 2>&1 || exit 0
fi

# ---- one step ----------------------------------------------------------------------------------------------------
job_done() { oc get job "$1" -n $NS -o jsonpath='{.status.succeeded}/{.status.failed}/{.status.active}' 2>/dev/null || true; }
if [ "$MODE" = step ]; then
  # The Job of the last install, started again: same commit, same settings.
  part="$(oc get job "install-$STEP" -n $NS -o jsonpath='{.metadata.annotations.dust-install/part}' 2>/dev/null)" \
    || die "there is no step $STEP in the cluster. Run ./install.sh first"
  case "$part" in base|gateway) ;; *) die "$STEP is not a step of the installer";; esac
  j="again-$STEP" b="dust-installer-again"
  get() { oc get job "install-$STEP" -n $NS -o jsonpath="$1"; }
  spec="$(printf '{"apiVersion":"batch/v1","kind":"Job","metadata":{"name":"%s","namespace":"%s"},"spec":{"backoffLimit":0,"activeDeadlineSeconds":%s,"template":{"metadata":{"labels":{"dust-install/step":"%s"}},"spec":%s}}}' \
    "$j" "$NS" "$(get '{.spec.activeDeadlineSeconds}')" "$STEP" "$(get '{.spec.template.spec}')")"
  oc delete job "$j" -n $NS --ignore-not-found --wait >/dev/null
  trap 'oc delete clusterrolebinding $b --ignore-not-found >/dev/null' EXIT   # the step is over: no admin right left
  trap 'exit 130' INT TERM
  oc create clusterrolebinding $b --clusterrole=cluster-admin --serviceaccount=$NS:installer --dry-run=client -o yaml | oc apply -f - >/dev/null
  printf '%s' "$spec" | oc create -f - >/dev/null
  echo "step $STEP runs again (Job $j)"
  for i in $(seq 1 60); do oc logs "job/$j" -n $NS --tail=1 >/dev/null 2>&1 && break; sleep 5; done
  oc logs -f "job/$j" -n $NS || true
  while :; do
    case "$(job_done "$j")" in 1/*) echo "step $STEP: done"; exit 0;; */1/*) die "step $STEP failed: oc logs job/$j -n $NS";; esac
    [ -n "$(oc get job "$j" -n $NS -o name 2>/dev/null)" ] || die "Job $j is gone"
    sleep 5
  done
fi

# ---- the commit --------------------------------------------------------------------------------------------------
REPO_REVISION="${REPO_REVISION:-main}"
[[ "${REPO_URL:-}" =~ ^https://[A-Za-z0-9._:/-]+$ ]] || die "REPO_URL must be an https address without a name or key in it"
[[ "$REPO_REVISION" =~ ^[A-Za-z0-9][A-Za-z0-9._/-]*$ ]] || die "REPO_REVISION is not a branch, tag or commit"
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
echo "Repository $REPO_URL, commit $REPO_COMMIT"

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
oc get ns $NS >/dev/null 2>&1 || oc create ns $NS >/dev/null

# ---- the applications --------------------------------------------------------------------------------------------
VALUES=""
add() { VALUES="$VALUES
          $1: \"$2\""; }
add REPO_URL "$REPO_URL"; add REPO_COMMIT "$REPO_COMMIT"; add CLUSTER_DOMAIN "$CLUSTER_DOMAIN"
add DUST_VIEWERS "${DUST_VIEWERS:-}"; add DUST_PRESENTERS "${DUST_PRESENTERS:-}"
if [ -n "$MAIN" ]; then
  split_endpoint PROVIDER_ENDPOINT
  add MAIN_HOST "$HOST"; add MAIN_PORT "$PORT"; add MAIN_PATH "$BASEPATH/chat/completions"; add MAIN_MODEL "$PROVIDER_MODEL"
fi
if [ -n "$SECOND" ]; then
  split_endpoint PROVIDER_FALLBACK_ENDPOINT
  add SECOND_HOST "$HOST"; add SECOND_PORT "$PORT"; add SECOND_PATH "$BASEPATH/chat/completions"; add SECOND_MODEL "$PROVIDER_FALLBACK_MODEL"
fi
start() {   # $1 application, $2 part
  local running="$(oc get application "$1" -n $GNS -o jsonpath='{.operation}' 2>/dev/null || true)"
  [ -z "$running" ] || { echo "$1 is already being installed: watching that one"; return; }
  oc apply -f - >/dev/null <<YAML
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
  oc patch application "$1" -n $GNS --type merge \
    -p '{"operation":{"initiatedBy":{"username":"install.sh"},"sync":{"syncStrategy":{"hook":{}}}}}' >/dev/null
}
watch() {   # $1 application, $2 part: returns 1 when it failed
  local op phase line s st cur msg last=""
  while :; do
    op="$(oc get application "$1" -n $GNS -o jsonpath='{.operation.sync}')"
    phase="$(oc get application "$1" -n $GNS -o jsonpath='{.status.operationState.phase}')"
    line="" cur=""
    for s in $(steps "$2"); do
      st="$(job_done "install-$s")"
      case "$st" in 1/*) line="$line $s:done";; */1/*) line="$line $s:FAILED";; */*/1) line="$line $s:running"; cur=$s;; esac
    done
    msg="$(date +%T) ${phase:-Pending}:${line:- starting}"
    [ -z "$cur" ] || msg="$msg | $(oc logs "job/install-$cur" -n $NS --tail=1 2>/dev/null | cut -c1-120)"
    [ "$msg" = "$last" ] || echo "$msg"; last="$msg"
    if [ -z "$op" ]; then
      case "$phase" in
        Succeeded) return 0;;
        Failed|Error)
          echo "$1 stopped: $(oc get application "$1" -n $GNS -o jsonpath='{.status.operationState.message}')"
          for s in $(steps "$2"); do
            case "$(job_done "install-$s")" in 1/*|*/*/1) ;; */1/*) echo "--- step $s, last lines:"; oc logs "job/install-$s" -n $NS --tail=30 2>/dev/null || true;; esac
          done
          return 1;;
      esac
    fi
    sleep "${WATCH_S:-20}"
  done
}
steps() { [ "$1" != base ] || echo image; sed -n "s/^ *- {part: $1, name: \([a-z-]*\),.*/\1/p" gitops/bootstrap/values.yaml; }
bad=""
for part in $PARTS; do
  app=dust; [ "$part" = base ] || app="dust-$part"
  echo "==> Application $app, https://$(oc get route openshift-gitops-server -n $GNS -o jsonpath='{.spec.host}')/applications/$GNS/$app"
  start "$app" "$part"
  watch "$app" "$part" || bad="$bad $app"
  oc delete clusterrolebinding "dust-installer-$part" --ignore-not-found >/dev/null   # the last Job does this too
  [ -z "$bad" ] || [ "$part" != base ] || break
done
for part in $PARTS; do for s in $(steps "$part"); do oc logs "job/install-$s" -n $NS 2>/dev/null | grep -A1 '^WARN:' | grep -v '^--$' || true; done; done
[ -z "$bad" ] || die "not complete:$bad. Fix the cause and run ./install.sh again, or one step with --step"
echo "Installed."
