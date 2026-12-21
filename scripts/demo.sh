#!/usr/bin/env bash
# demo.sh : deploys the tool server and the advisor service, each by the digest of the image that was built from the one
# commit of this install, and asks the advisor for an answer. Without such an image nothing is changed: what runs stays.
# The way in is a Route to the sign-in proxy, and only the two groups get further. It also stops when somebody else could get
# around the network policies. Needs REPO_URL and REPO_COMMIT. Safe to repeat.
set -euo pipefail
cd "$(dirname "$0")/.."
. scripts/owner.sh
. scripts/verified.sh
. scripts/answers.sh
. scripts/cluster-api.sh
. scripts/closed.sh
NS=dust-build F=gitops/apps/demo.yaml
[[ "${REPO_URL:-}" =~ ^https://[A-Za-z0-9._:/-]+$ ]] || fail "REPO_URL is not an https address"
[[ "${REPO_COMMIT:-}" =~ ^[0-9a-f]{40}$ ]] || fail "REPO_COMMIT is not a commit"
files="$(<$F)"
for app in tools advisor; do
  verified "$app" || fail "$app: there is no image that is proven to be from commit $REPO_COMMIT, or it cannot be read. Nothing is changed. Run ./install.sh --step images, then --step demo"
  files="${files//@${app}_DIGEST@/$DIGEST}"
done
files="$(with_api_servers <<<"$files")" || fail "the addresses of the cluster's API cannot be read, or its port is not 6443. Nothing is changed"
objects="$(objects_of - <<<"$files")" || fail "cannot read $F"
own_only <<<"$objects"
others="$(other_policies)" || fail "cannot read the network policies in dust-app. Nothing is changed"
[ -z "$others" ] || fail "there are other network policies in dust-app, which could let somebody in: ${others% }. Nothing is changed"
others="$({ objects_of gitops/platform/model/accounts.yaml && printf '%s\n' "$objects"; } | who_can)" || fail "cannot ask who has rights in dust-app. Nothing is changed"
[ -z "$others" ] || { sed 's/^/  /' <<<"$others"; fail "the accounts above could get around the sign-in. Take these rights away in dust-app. Nothing is changed"; }
oc apply -f - <<<"$files"
bad=""
for app in tools advisor sign-in; do
  oc rollout status "deployment/$app" -n dust-app --timeout="${DEMO_WAIT_S:-300}s" || { bad="$bad $app"; echo "To see why: oc describe pods -n dust-app -l app=$app; oc logs deployment/$app -n dust-app -c $app"; }
done
[ -z "$bad" ] || fail "not up:$bad"
answers || fail "the advisor service is up, but gets no data from the tool server, or cannot be asked. See: oc logs deployment/advisor -n dust-app -c advisor"
echo "the services are up, and the advisor gets data from the tool server"
host="$(oc get route advisor -n dust-app -o jsonpath='{.spec.host}')" && [ -n "$host" ] || fail "the services are up, but the address cannot be read"
echo "the advisor, behind the sign-in: https://$host"
