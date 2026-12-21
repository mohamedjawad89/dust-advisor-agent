# Sourced, with NS, REPO_URL and REPO_COMMIT set. A tag alone proves nothing: the image under it counts only when its digest
# is that of a finished build of this service, address and commit.
verified() {   # $1 service. Leaves the digest in DIGEST. 1: there is no image, or it is not from such a build. 2: cannot tell
  local all line
  DIGEST="$(oc get istag "$1:$REPO_COMMIT" -n $NS --ignore-not-found -o jsonpath='{.image.metadata.name}')" || return 2
  [ -n "$DIGEST" ] || return 1
  [[ "$DIGEST" =~ ^sha256:[0-9a-f]{64}$ ]] || return 2
  # last: files sent from somebody's machine or a Dockerfile of its own instead of the commit. Both must be empty
  all="$(oc get builds -n $NS -l "buildconfig=$1" -o jsonpath='{range .items[*]}{.status.phase}|{.status.output.to.imageDigest}|{.spec.output.to.name}|{.spec.source.git.uri}|{.spec.source.git.ref}|{.spec.revision.git.commit}|{.spec.strategy.dockerStrategy.dockerfilePath}|{range .spec.strategy.dockerStrategy.buildArgs[*]}{.name}={.value},{end}|{.spec.source.binary}{.spec.source.dockerfile}{"\n"}{end}')" || return 2
  while IFS= read -r line; do
    [ "$line" != "Complete|$DIGEST|$1:$REPO_COMMIT|$REPO_URL|$REPO_COMMIT|$REPO_COMMIT|apps/Containerfile|APP=$1,|" ] || return 0
  done <<<"$all"
  return 1
}
