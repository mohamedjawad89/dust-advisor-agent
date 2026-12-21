#!/usr/bin/env python3
"""Who could get around the sign-in in dust-app, by the cluster's own list of everybody who holds a right there.

  rights.py questions THERE ADMINS ME   reads the objects this step makes (YAML) on standard input and prints a List of
                                        LocalResourceAccessReviews, for `oc create -f - -o json`
  rights.py judge ADMINS ME             reads those questions on file descriptor 3 and the cluster's answers (JSON) on standard
                                        input, and prints who else holds one of these rights, one line each. Exit 1: no clear answer.

THERE: lines "Kind/name", what is in dust-app now. ADMINS: lines "Kind/namespace/name", the subjects of the cluster's bindings
to cluster-admin. ME: who runs this.

A right that is granted for one object by its name shows only when the question names that object. So each object is asked about
by name too: what is there, what this step makes, and what it names without making it, such as the Secret the cluster makes for a
certificate. Impersonation is asked about for each trusted name as well.

Trusted are cluster admins, who runs this, and the cluster itself: system:admin, its components (system:kube-*), its nodes, and
the accounts of the namespaces openshift, openshift-* and kube-*. Those names are kept for the platform and for what a cluster
admin installs: nobody else can make such a namespace. No account of dust-app is trusted, also not deployer and builder, which
OpenShift makes in every namespace: nothing here proves who already holds a token of one. When one of them holds such a right,
the step stops and prints it.
"""
import json, re, sys

import yaml

NS = "dust-app"
CHANGE = ("create", "patch", "update")
PLATFORM_GROUPS = ("system:masters", "system:cluster-admins", "system:nodes")
# What makes or changes a pod, decides where the traffic goes, or holds a certificate, a key or a right.
KINDS = {"pod": ("", "pods"), "deployment": ("apps", "deployments"), "replicaset": ("apps", "replicasets"),
         "statefulset": ("apps", "statefulsets"), "daemonset": ("apps", "daemonsets"), "replicationcontroller": ("", "replicationcontrollers"),
         "job": ("batch", "jobs"), "cronjob": ("batch", "cronjobs"), "deploymentconfig": ("apps.openshift.io", "deploymentconfigs"),
         "buildconfig": ("build.openshift.io", "buildconfigs"), "build": ("build.openshift.io", "builds"),
         "service": ("", "services"), "endpoints": ("", "endpoints"), "endpointslice": ("discovery.k8s.io", "endpointslices"),
         "route": ("route.openshift.io", "routes"), "networkpolicy": ("networking.k8s.io", "networkpolicies"),
         "configmap": ("", "configmaps"), "secret": ("", "secrets"), "serviceaccount": ("", "serviceaccounts"),
         "role": ("rbac.authorization.k8s.io", "roles"), "rolebinding": ("rbac.authorization.k8s.io", "rolebindings")}
# Where an object names another one that it does not make: (key, kind of what it names)
NAMED = {"secretName": "secret", "secretKeyRef": "secret", "secretRef": "secret", "configMapKeyRef": "configmap", "configMapRef": "configmap",
         "configMap": "configmap", "serviceAccountName": "serviceaccount", "serviceAccount": "serviceaccount", "imagePullSecrets": "secret"}
CERTIFICATE = "service.beta.openshift.io/serving-cert-secret-name"


def admins_of(text):
    users, groups = set(), set(PLATFORM_GROUPS)
    for line in text.splitlines():
        kind, _, rest = line.partition("/")
        ns, _, name = rest.partition("/")
        if kind == "User" and name:
            users.add(name)
        elif kind == "Group" and name:
            groups.add(name)
        elif kind == "ServiceAccount" and ns and name:
            users.add("system:serviceaccount:%s:%s" % (ns, name))
    return users, groups


def names(made, there):
    """{kind: sorted names} of the objects in dust-app: made, named by what is made, or there now."""
    found = {}

    def add(kind, name):
        if kind in KINDS and isinstance(name, str) and name:
            found.setdefault(kind, set()).add(name)

    def walk(x):
        if isinstance(x, dict):
            for k, v in x.items():
                if k in NAMED:
                    for one in v if isinstance(v, list) else [v]:
                        add(NAMED[k], one.get("name") if isinstance(one, dict) else one)
                walk(v)
        elif isinstance(x, list):
            for v in x:
                walk(v)

    for d in made:
        for d in d.get("items", [d]) if d else []:
            meta = d.get("metadata", {})
            if meta.get("namespace") != NS:
                continue
            add(d["kind"].lower(), meta.get("name"))
            add("secret", meta.get("annotations", {}).get(CERTIFICATE))
            walk(d.get("spec", {}))
    for line in there.splitlines():
        kind, _, name = line.strip().partition("/")
        add(kind.split(".")[0].lower(), name)
    return {k: sorted(v) for k, v in found.items()}


def questions(made, there, admins, me):
    """(verb, group, resource, name) for each question."""
    have, asked = names(made, there), []
    users, groups = admins_of(admins)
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
    asked += [("impersonate", "", "users", n) for n in [""] + sorted(users | {me, "system:admin"})]
    asked += [("impersonate", "", "groups", n) for n in [""] + sorted(groups)]
    asked += [("impersonate", "authentication.k8s.io", r, "") for r in ("uids", "userextras")]
    return asked


def review(verb, group, resource, name):
    return {"apiVersion": "authorization.openshift.io/v1", "kind": "LocalResourceAccessReview", "namespace": NS,
            "verb": verb, "resourceAPIGroup": group, "resource": resource, "resourceName": name}


def answers(text):
    """The answers in order: oc prints one JSON object for each, or a List."""
    found, at, decoder = [], 0, json.JSONDecoder()
    while True:
        while at < len(text) and text[at].isspace():
            at += 1
        if at == len(text):
            return found
        doc, at = decoder.raw_decode(text, at)
        found += doc["items"] if doc.get("kind") == "List" else [doc]


def platform(ns):
    return re.fullmatch(r"openshift|openshift-[a-z0-9-]+|kube-[a-z0-9-]+", ns) is not None


def judge(asked, admins, me, said):
    users, groups = admins_of(admins)
    users |= {me, "system:admin"}

    def user_ok(u):
        account = re.fullmatch(r"system:serviceaccount:([a-z0-9-]+):([a-z0-9.-]+)", u)
        if account:
            return u in users or platform(account[1])
        return u in users or re.fullmatch(r"system:(kube-[a-z-]+|node:[a-z0-9.-]+|apiserver)", u) is not None

    def group_ok(g):
        account = re.fullmatch(r"system:serviceaccounts:([a-z0-9-]+)", g)
        return g in groups or (account is not None and platform(account[1]))

    try:
        got = answers(said)
    except (ValueError, KeyError, AttributeError):
        return None
    if len(got) != len(asked["items"]):
        return None
    found = []
    for q, a in zip(asked["items"], got):
        if not isinstance(a, dict) or a.get("kind") != "ResourceAccessReviewResponse" or a.get("evalutionError"):
            return None
        who = (a.get("users") or [], a.get("groups") or [])
        if not all(isinstance(x, list) and all(isinstance(s, str) for s in x) for x in who):
            return None
        what = " ".join(w for w in (q["verb"], q["resource"], q["resourceName"]) if w)
        found += ["user %s may %s" % (json.dumps(u), what) for u in who[0] if not user_ok(u)]
        found += ["group %s may %s" % (json.dumps(g), what) for g in who[1] if not group_ok(g)]
    return sorted(set(found))


if __name__ == "__main__":
    if sys.argv[1:2] == ["questions"] and len(sys.argv) == 5 and sys.argv[4]:
        made = list(yaml.safe_load_all(sys.stdin))
        print(json.dumps({"apiVersion": "v1", "kind": "List", "items": [review(*q) for q in questions(made, *sys.argv[2:])]}))
    elif sys.argv[1:2] == ["judge"] and len(sys.argv) == 4 and sys.argv[3]:
        with open(3) as f:
            asked = json.load(f)
        found = judge(asked, sys.argv[2], sys.argv[3], sys.stdin.read())
        if found is None:
            sys.exit(1)
        print("".join(f + "\n" for f in found), end="")
    else:
        sys.exit("usage: rights.py questions THERE ADMINS ME < objects | judge ADMINS ME 3< questions < answers")
