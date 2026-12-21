#!/usr/bin/env bash
# showroom.sh : deploys the guide from the one commit of this install and waits until it is up.
# Needs REPO_URL, REPO_COMMIT and CLUSTER_DOMAIN. Safe to repeat.
set -euo pipefail
cd "$(dirname "$0")/.."
. scripts/owner.sh
NS=dust-showroom F=gitops/platform/showroom/showroom.yaml
[[ "${REPO_URL:-}" =~ ^https://[A-Za-z0-9._:/-]+$ ]] || fail "REPO_URL is not an https address"
[[ "${REPO_COMMIT:-}" =~ ^[0-9a-f]{40}$ ]] || fail "REPO_COMMIT is not a commit"
[[ "${CLUSTER_DOMAIN:-}" =~ ^[A-Za-z0-9.-]+$ ]] || fail "CLUSTER_DOMAIN is not a domain"
files="$(sed -e "s|@REPO_URL@|$REPO_URL|g" -e "s|@REPO_COMMIT@|$REPO_COMMIT|g" -e "s|@CLUSTER_DOMAIN@|$CLUSTER_DOMAIN|g" $F)"
objects="$(objects_of - <<<"$files")" || fail "cannot read $F"
own_only <<<"$objects"
oc apply -f - <<<"$files"
if ! oc rollout status deployment/showroom -n $NS --timeout="${SHOWROOM_WAIT_S:-900}s"; then
  oc get pods -n $NS || true
  for c in source antora guide nginx sign-in; do echo "--- $c:"; oc logs deployment/showroom -n $NS -c "$c" --tail=8 2>&1 || true; done
  fail "the guide is not up"
fi
host="$(oc get route showroom -n $NS -o jsonpath='{.spec.host}')" && [ -n "$host" ] || fail "the guide is up, but its address cannot be read"
echo "the guide: https://$host"
