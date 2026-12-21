#!/usr/bin/env bash
# images.sh : builds the images of the two services from the one commit of this install, and checks that they came from it.
# An image that is there for this commit is not built again. Needs REPO_URL and REPO_COMMIT. Safe to repeat.
set -euo pipefail
cd "$(dirname "$0")/.."
. scripts/owner.sh
NS=dust-build W="${BUILD_WAIT_S:-15}" F=gitops/platform/build/build.yaml
[[ "${REPO_URL:-}" =~ ^https://[A-Za-z0-9._:/-]+$ ]] || fail "REPO_URL is not an https address"
[[ "${REPO_COMMIT:-}" =~ ^[0-9a-f]{40}$ ]] || fail "REPO_COMMIT is not a commit"
files="$(sed -e "s|@REPO_URL@|$REPO_URL|" -e "s|@REPO_COMMIT@|$REPO_COMMIT|" $F)"
objects="$(objects_of - <<<"$files")" || fail "cannot read $F"
own_only <<<"$objects"
oc apply -f - <<<"$files"

builds=""
for app in tools advisor; do
  there="$(oc get istag "$app:$REPO_COMMIT" -n $NS --ignore-not-found -o name)" || fail "cannot read the images in $NS"
  if [ -n "$there" ]; then echo "$app: the image of this commit is there"; continue; fi
  build="$(oc start-build "$app" -n $NS -o name)" && [ -n "$build" ] || fail "cannot start the build of $app"
  echo "$app: building (${build##*/})"; builds="$builds $app=${build##*/}"
done
bad="" i=0
while [ -n "$builds" ]; do
  left=""
  for b in $builds; do
    app="${b%%=*}" build="${b#*=}"
    now="$(oc get build "$build" -n $NS -o jsonpath='{.status.phase}|{.spec.revision.git.commit}' 2>/dev/null)" || now=""
    case "$now" in
      Complete\|"$REPO_COMMIT") echo "$app: built";;
      Complete\|*) echo "$app: the build used commit ${now#*|}, not the one asked for"; bad="$bad $app"
        oc delete istag "$app:$REPO_COMMIT" -n $NS --ignore-not-found || echo "$app: the wrong image could not be removed";;
      Failed\|*|Error\|*|Cancelled\|*) echo "$app: the build ended with ${now%%|*}. Its last lines:"; bad="$bad $app"
        oc logs "build/$build" -n $NS --tail=30 || true;;
      *) left="$left $b";;
    esac
  done
  builds="$left" i=$((i + 1))
  [ -n "$builds" ] || break
  [ $i -lt "${BUILD_TRIES:-120}" ] || { echo "not finished:$builds"; bad="$bad$builds"; break; }
  echo "$(date +%T) waiting for the builds ($i/${BUILD_TRIES:-120}):$builds"; sleep "$W"
done
[ -z "$bad" ] || fail "no image for:$bad"
echo "the images of commit $REPO_COMMIT are ready"
