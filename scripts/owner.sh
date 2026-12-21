# Sourced by the step scripts. own_only reads "kind.group/name namespace" lines and stops when one of these objects is
# there and was not made by this installer, or cannot be read. objects_of prints such lines for files with objects.
fail() { echo "FAILED: $*"; exit 1; }
objects_of() {
  python3 -c '
import sys, yaml
for f in sys.argv[1:]:
    for d in yaml.safe_load_all(open(f) if f != "-" else sys.stdin):
        for d in d.get("items", [d]) if d else []:
            group = d["apiVersion"].rpartition("/")[0]
            print("%s/%s %s" % (d["kind"].lower() + ("." + group if group else ""), d["metadata"]["name"], d["metadata"].get("namespace", "")))' "$@"
}
own_only() {
  local name ns owner
  while read -r name ns; do
    [ -n "$name" ] || continue
    owner="$(oc get "$name" ${ns:+-n "$ns"} --ignore-not-found -o jsonpath='there {.metadata.labels.app\.kubernetes\.io/managed-by}')" || fail "cannot read $name${ns:+ in $ns}. Nothing is changed"
    case "$owner" in ""|"there dust-install") ;; *) fail "$name${ns:+ in $ns} was not made by this installer. Nothing is changed";; esac
  done
}
