#!/usr/bin/env bash
# images.sh : builds the images of the two services from the one commit of this install, and checks that they came from it.
# A tag alone proves nothing. The image under it counts only when its digest is that of a finished build of this service,
# address and commit. Such an image is not built again. Any other one is. Needs REPO_URL and REPO_COMMIT. Safe to repeat.
set -euo pipefail
cd "$(dirname "$0")/.."
. scripts/owner.sh
. scripts/verified.sh
NS=dust-build W="${BUILD_WAIT_S:-15}" F=gitops/platform/build/build.yaml
[[ "${REPO_URL:-}" =~ ^https://[A-Za-z0-9._:/-]+$ ]] || fail "REPO_URL is not an https address"
[[ "${REPO_COMMIT:-}" =~ ^[0-9a-f]{40}$ ]] || fail "REPO_COMMIT is not a commit"
files="$(sed -e "s|@REPO_URL@|$REPO_URL|" -e "s|@REPO_COMMIT@|$REPO_COMMIT|" $F)"
objects="$(objects_of - <<<"$files")" || fail "cannot read $F"
own_only <<<"$objects"
oc apply -f - <<<"$files"

builds="" new=""
for app in tools advisor; do
  rc=0; verified "$app" || rc=$?
  case $rc in
    0) echo "$app: the image of this commit is there ($DIGEST)"; continue;;
    2) fail "cannot read the images and builds in $NS";;
  esac
  [ -z "$DIGEST" ] || echo "$app: there is an image with the tag of this commit, but no build that proves where it is from. It is built again"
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
      Complete\|"$REPO_COMMIT") new="$new $app";;
      Complete\|*) echo "$app: the build used commit ${now#*|}, not the one asked for. Its image is not used"; bad="$bad $app";;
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
for app in $new; do
  for i in 1 2 3 4 5 6 7 8; do   # the tag can come a moment after the end of the build
    if verified "$app"; then echo "$app: built ($DIGEST)"; continue 2; fi
    [ $i = 8 ] || sleep "$W"
  done
  echo "$app: the build is complete, but the image with the tag of this commit is ${DIGEST:-missing}${DIGEST:+, which is not from it, or its builds cannot be read}"; bad="$bad $app"
done
[ -z "$bad" ] || fail "no image for:$bad"
echo "the images of commit $REPO_COMMIT are ready"
