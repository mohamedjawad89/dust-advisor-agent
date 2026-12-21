#!/usr/bin/env bash
# groups.sh : the two groups of the demo, with the people from DUST_VIEWERS and DUST_PRESENTERS (OpenShift user names with
# commas). They get exactly these members: a name that is no longer in the setting loses its place, also one that was added
# by hand. An empty group lets nobody in. The output names no person. Safe to repeat.
set -euo pipefail
cd "$(dirname "$0")/.."
. scripts/owner.sh
files="$(python3 -c '
import json, os, sys
for setting, group in (("DUST_VIEWERS", "dust-viewers"), ("DUST_PRESENTERS", "dust-presenters")):
    text = os.environ.get(setting, "")
    names = [n.strip() for n in text.split(",")] if text.strip() else []
    for i, n in enumerate(names, 1):   # what OpenShift does not take as a user name. With it system:anonymous stays out too
        if not n or n in (".", "..", "~") or set(n) & set(":/% "):
            sys.exit("%s: name %d is empty or holds a character that a user name cannot have. kube:admin cannot be in a group" % (setting, i))
    print("---\n" + json.dumps({"apiVersion": "user.openshift.io/v1", "kind": "Group", "metadata": {"name": group, "labels": {"app.kubernetes.io/managed-by": "dust-install"}}, "users": sorted(set(names))}))
    print("%s: %s" % (group, "%d people" % len(set(names)) if names else "nobody. Fill in %s in install.env and run ./install.sh again" % setting), file=sys.stderr)
')" || fail "nothing is changed"
objects="$(objects_of - <<<"$files")" || fail "cannot read the groups"
own_only <<<"$objects"
oc apply -f - <<<"$files"
