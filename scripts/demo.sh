#!/usr/bin/env bash
# demo.sh : deploys the tool server and the advisor service, each by the digest of the image that was built from the one
# commit of this install, and asks the advisor for an answer. Without such an image nothing is changed: what runs stays.
# The way in is a Route to the sign-in proxy, and only the two groups get further. Needs REPO_URL and REPO_COMMIT. Safe to
# repeat.
set -euo pipefail
cd "$(dirname "$0")/.."
. scripts/owner.sh
. scripts/verified.sh
. scripts/answers.sh
NS=dust-build F=gitops/apps/demo.yaml
[[ "${REPO_URL:-}" =~ ^https://[A-Za-z0-9._:/-]+$ ]] || fail "REPO_URL is not an https address"
[[ "${REPO_COMMIT:-}" =~ ^[0-9a-f]{40}$ ]] || fail "REPO_COMMIT is not a commit"
files="$(<$F)"
for app in tools advisor; do
  verified "$app" || fail "$app: there is no image that is proven to be from commit $REPO_COMMIT, or it cannot be read. Nothing is changed. Run ./install.sh --step images, then --step demo"
  files="${files//@${app}_DIGEST@/$DIGEST}"
done
objects="$(objects_of - <<<"$files")" || fail "cannot read $F"
own_only <<<"$objects"
oc apply -f - <<<"$files"
bad=""
for app in tools advisor; do
  oc rollout status "deployment/$app" -n dust-app --timeout="${DEMO_WAIT_S:-300}s" || { bad="$bad $app"; echo "To see why: oc describe pods -n dust-app -l app=$app; oc logs deployment/$app -n dust-app -c $app"; }
done
[ -z "$bad" ] || fail "not up:$bad"
answers || fail "the advisor service is up, but gets no data from the tool server, or cannot be asked. See: oc logs deployment/advisor -n dust-app -c advisor"
echo "the two services are up, and the advisor gets data from the tool server"
host="$(oc get route advisor -n dust-app -o jsonpath='{.spec.host}')" && [ -n "$host" ] || fail "the services are up, but the address cannot be read"
echo "the advisor, behind the sign-in: https://$host"
