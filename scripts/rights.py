#!/usr/bin/env python3
"""Who could get around the sign-in in dust-app, by the cluster's own list of everybody who holds a right there.

  rights.py questions NAMES      prints a List of LocalResourceAccessReviews, for `oc create -f -`
  rights.py judge NAMES ADMINS ME   reads the answers on standard input, one line each: error|users,|groups,
                                    and prints who else holds one of these rights, one line each. Exit 1: no clear answer.

NAMES: lines "kind[.group]/name namespace" (what this step makes) or "Kind/name" (what is in dust-app now). A right that is
granted for one object by its name counts only when the question names that object, so each object is asked about by name too.
ADMINS: lines "Kind/namespace/name", the subjects of the cluster's bindings to cluster-admin. ME: who runs this.

Trusted are cluster admins, who runs this, the cluster itself (its own users, its nodes, the accounts in the namespaces
openshift, openshift-* and kube-*), and the accounts of dust-app that no pod of ours uses, such as deployer and builder. Those
can only be used by somebody who may make a pod or a build there, get a token or a Secret, or act as another account: exactly
the rights asked about here, so the check holds them only when nobody else may do any of it.
"""
import json, re, sys

NS = "dust-app"
OURS = {"default", "tools", "advisor", "sign-in", "model-key"}   # the accounts our pods run as, and the one any pod gets
CHANGE = ("create", "patch", "update")
# What makes or changes a pod, decides where the traffic goes, or holds a certificate, a key or a right.
KINDS = {"pod": ("", "pods"), "deployment": ("apps", "deployments"), "replicaset": ("apps", "replicasets"),
         "statefulset": ("apps", "statefulsets"), "daemonset": ("apps", "daemonsets"), "replicationcontroller": ("", "replicationcontrollers"),
         "job": ("batch", "jobs"), "cronjob": ("batch", "cronjobs"), "deploymentconfig": ("apps.openshift.io", "deploymentconfigs"),
         "buildconfig": ("build.openshift.io", "buildconfigs"), "build": ("build.openshift.io", "builds"),
         "service": ("", "services"), "endpoints": ("", "endpoints"), "endpointslice": ("discovery.k8s.io", "endpointslices"),
         "route": ("route.openshift.io", "routes"), "networkpolicy": ("networking.k8s.io", "networkpolicies"),
         "configmap": ("", "configmaps"), "secret": ("", "secrets"), "serviceaccount": ("", "serviceaccounts"),
         "role": ("rbac.authorization.k8s.io", "roles"), "rolebinding": ("rbac.authorization.k8s.io", "rolebindings")}


def names(text):
    """{kind: sorted names} of the objects in dust-app."""
    found = {}
    for line in text.splitlines():
        parts = line.split()
        if not parts or (len(parts) > 1 and parts[1] != NS):
            continue
        kind, _, name = parts[0].partition("/")
        kind = kind.split(".")[0].lower()
        if kind in KINDS and name:
            found.setdefault(kind, set()).add(name)
    return {k: sorted(v) for k, v in found.items()}


def questions(text):
    """(verb, group, resource, name) for each question, always in the same order."""
    have, asked = names(text), []
    for kind, (group, resource) in KINDS.items():
        asked += [(v, group, resource, "") for v in CHANGE]
        asked += [(v, group, resource, n) for n in have.get(kind, []) for v in ("patch", "update")]
    asked += [("delete", "networking.k8s.io", "networkpolicies", n) for n in [""] + have.get("networkpolicy", [])]
    for n in [""] + have.get("pod", []):
        asked += [("create", "", "pods/" + s, n) for s in ("exec", "attach", "portforward")]
        asked += [(v, "", "pods/ephemeralcontainers", n) for v in ("patch", "update")]
    asked += [(v, "", "secrets", n) for n in [""] + have.get("secret", []) for v in ("get", "list", "watch")]
    asked += [("create", "", "serviceaccounts/token", n) for n in [""] + have.get("serviceaccount", [])]
    asked += [("impersonate", "", "serviceaccounts", n) for n in [""] + have.get("serviceaccount", [])]
    asked += [("impersonate", g, r, "") for g, r in (("", "users"), ("", "groups"), ("authentication.k8s.io", "uids"), ("authentication.k8s.io", "userextras"))]
    return asked


def review(verb, group, resource, name):
    return {"apiVersion": "authorization.openshift.io/v1", "kind": "LocalResourceAccessReview", "namespace": NS,
            "verb": verb, "resourceAPIGroup": group, "resource": resource, "resourceName": name}


def platform(ns):
    return re.fullmatch(r"openshift|openshift-.+|kube-.+", ns) is not None


def judge(text, admins, me, said):
    users, groups = {me, "system:admin"}, {"system:masters", "system:cluster-admins", "system:nodes"}
    for line in admins.splitlines():
        kind, _, rest = line.partition("/")
        ns, _, name = rest.partition("/")
        if kind == "User" and name:
            users.add(name)
        elif kind == "Group" and name:
            groups.add(name)
        elif kind == "ServiceAccount" and ns and name:
            users.add("system:serviceaccount:%s:%s" % (ns, name))

    def user_ok(u):
        account = re.fullmatch(r"system:serviceaccount:([^:]+):([^:]+)", u)
        if account:
            return u in users or platform(account[1]) or (account[1] == NS and account[2] not in OURS)
        return u in users or re.fullmatch(r"system:(kube-[a-z-]+|node:[^:,|]+|apiserver)", u) is not None

    def group_ok(g):
        account = re.fullmatch(r"system:serviceaccounts:([^:]+)", g)
        return g in groups or (account is not None and platform(account[1]))

    asked, lines = questions(text), said.splitlines()
    if len(lines) != len(asked):
        return None
    found = []
    for (verb, _, resource, name), line in zip(asked, lines):
        parts = line.split("|")
        if len(parts) != 3 or parts[0]:
            return None
        what = " ".join(w for w in (verb, resource, name) if w)
        found += ["user %s may %s" % (u, what) for u in parts[1].split(",") if u and not user_ok(u)]
        found += ["group %s may %s" % (g, what) for g in parts[2].split(",") if g and not group_ok(g)]
    return sorted(set(found))


if __name__ == "__main__":
    if sys.argv[1:2] == ["questions"] and len(sys.argv) == 3:
        print(json.dumps({"apiVersion": "v1", "kind": "List", "items": [review(*q) for q in questions(sys.argv[2])]}))
    elif sys.argv[1:2] == ["judge"] and len(sys.argv) == 5 and sys.argv[4]:
        found = judge(sys.argv[2], sys.argv[3], sys.argv[4], sys.stdin.read())
        if found is None:
            sys.exit(1)
        print("".join(f + "\n" for f in found), end="")
    else:
        sys.exit("usage: rights.py questions NAMES | judge NAMES ADMINS ME")
