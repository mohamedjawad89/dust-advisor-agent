#!/usr/bin/env bash
# install-step.sh <step> : one step of the install. A Job in namespace dust-install runs it from a checked copy of one
# commit (gitops/bootstrap/templates/jobs.yaml). Its settings are written in the Job, and it never gets a key.
# A WARN names what to run again and the next steps still run, but install.sh ends with "not complete". Only a step that
# the next ones need stops them.
# Steps, in order: operators rhoai images demo showroom | gateway secrets model-key status (their own application, so that a fault in it never holds up the dashboard)
set -uo pipefail
cd "$(dirname "$0")/.."
STEP="${1:?usage: $0 <step>}"
log(){ printf '\n==> %s\n' "$*"; }
warn(){ printf 'WARN: %s\n  run again: ./install.sh --step %s\n' "$1" "$STEP"; }

# oc uses the account of this pod. The token stays in its file: it is not an argument and not copied.
if [ -n "${KUBERNETES_SERVICE_HOST:-}" ]; then
  t=/var/run/secrets/kubernetes.io/serviceaccount
  export KUBECONFIG="${HOME:?}/kubeconfig"
  cat > "$KUBECONFIG" <<YAML
apiVersion: v1
kind: Config
current-context: pod
clusters: [{name: pod, cluster: {server: "https://kubernetes.default.svc", certificate-authority: $t/ca.crt}}]
users: [{name: pod, user: {tokenFile: $t/token}}]
contexts: [{name: pod, context: {cluster: pod, user: pod, namespace: dust-install}}]
YAML
fi

case "$STEP" in
operators)
  log "Operators"
  oc kustomize gitops/bootstrap/operators | scripts/ensure-operators.py \
    || { echo "An operator is not ready, see FAILED above. Then run: ./install.sh --step operators"; exit 1; }
  ;;
rhoai)
  log "OpenShift AI: dashboard, model registry, MLflow"
  scripts/rhoai-enable.sh gitops/platform/rhoai/dsc-base.yaml || { warn "OpenShift AI is not complete"; exit 0; }
  log "Model registry"
  scripts/registry-enable.sh || warn "the model registry is not complete, see above"
  ;;
images)
  log "Images of the two services"
  scripts/images.sh || warn "the images are not complete, see above"
  ;;
demo)
  log "Who may use the demo"
  scripts/groups.sh || warn "the two groups are not complete, see above"
  log "The two services"
  scripts/demo.sh || warn "the services are not complete, see above"
  ;;
showroom)
  log "Guide"
  scripts/showroom.sh || warn "the guide is not complete, see above"
  ;;
gateway)
  log "Operator of the gateway policies"
  oc kustomize gitops/bootstrap/operators/gateway | scripts/ensure-operators.py \
    || { echo "The operator is not ready, see FAILED above. Then run: ./install.sh --step gateway"; exit 1; }
  log "Model gateway"
  scripts/gateway-enable.sh || { echo "The model gateway is not complete, see FAILED above. Then run: ./install.sh --step gateway"; exit 1; }
  ;;
secrets)
  log "Models behind the gateway, and the accounts of the gateway key"
  scripts/model-setup.sh || warn "the models are not complete, see FAILED above"
  ;;
model-key)
  log "Gateway key of the advisor"
  scripts/model-key.sh || warn "there may be no working gateway key, see FAILED above. The assistant is not ready without one"
  ;;
status)
  log "What works and what does not"
  scripts/status.sh --installing || warn "not everything works or could be looked at, see PROBLEM and unknown above"
  ;;
*) echo "unknown step: $STEP" >&2; exit 2;;
esac
exit 0
