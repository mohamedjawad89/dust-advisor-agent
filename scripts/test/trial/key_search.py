#!/usr/bin/env python3
"""Looks for the keys of the gateway's trial where no key may be: arguments, settings, notes, events and logs.

  key_search.py          with oc signed in as a cluster admin. Changes nothing

It reads the test keys and the gateway keys from their Secrets, and then every object that can be listed and every log of the
namespaces below. It finds a key as it is, inside a base64 text, and anything that begins like one and is as long as one, so
also a key of an earlier try. The verdicts and the end are those of gateway_check.py.
Printed is only where something was found, never the text itself. The keys stay in the memory of this program: they are in no
argument, no file and no variable of the environment.

Not looked at, so not shown: the audit log of the cluster, logs on the nodes, the database of the gateway, metrics, logs of
pods that are gone, logs from before the last restart but one, and events older than the cluster keeps. It shows what is there
now, not that a key was never there. So run it while the pods of the trial are still there.
Python 3.9 and oc. No other library.
"""
import base64, json, re, subprocess, sys

OURS = ("dust-trial", "dust-app", "dust-model", "dust-install")
GATEWAY = ("models-as-a-service", "openshift-ingress", "redhat-ai-gateway-infra", "kuadrant-system")
MAYBE = ("redhat-ods-applications", "openshift-operators")   # where they are used. Named in the result when they are not there
LEFT_OUT = ("packagemanifests.packages.operators.coreos.com",)   # the catalog of all operators, the same in every namespace
HOLDERS = re.compile(r"dust-trial/trial-keys|dust-app/advisor-model(-next|-previous)?|models-as-a-service/maas-upstream-(main|second)-[0-9a-f]{10}")
LOOKS_LIKE = re.compile(rb"trial-key-[0-9a-f]{12}|sk-oai-[A-Za-z0-9_-]{16}")


def oc(*args):
    r = subprocess.run(["oc", *args], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    return r.returncode, r.stdout


def forms(key):
    """The key as it is, and the part of its base64 text that is the same whatever stands before and after it."""
    out = [key]
    for before in range(3):
        text = base64.b64encode(b"\0" * before + key)
        out.append(text[-(-before * 8 // 6):(before + len(key)) * 8 // 6])
    return out + [form.translate(bytes.maketrans(b"+/", b"-_")) for form in out[1:]]


def search(run=oc):
    out, found = [], set()
    say = lambda word, text: out.append("%s: %s" % (word, text))

    def items(ns, kinds):
        code, text = run("get", kinds, "-n", ns, "-o", "json")
        try:
            return json.loads(text)["items"] if code == 0 else None
        except (ValueError, KeyError, TypeError):
            return None

    names = {}
    for ns in ("dust-trial", "dust-app", "models-as-a-service"):
        for d in items(ns, "secrets") or []:
            at = "%s/%s" % (ns, d["metadata"]["name"])
            if HOLDERS.fullmatch(at):
                for field, value in (d.get("data") or {}).items():
                    value = base64.b64decode(value).strip()
                    if value:
                        names.setdefault(value, "%s, %s" % (at, field))
    first = [k for k, at in names.items() if at.startswith("dust-trial/")]
    if len(first) != 2 or not [k for k, at in names.items() if at.startswith("dust-app/advisor-model,")] or min(map(len, names)) < 16:
        say("unknown", "keys: the two test keys and the gateway key are not all in their Secrets, so it is not known what to look for")
        return out
    needles = [(form, at) for key, at in names.items() for form in forms(key)]

    def look(text, where):
        hit = sorted({at for form, at in needles if form in text})
        if hit:
            found.update("%s: the key of %s" % (where, at) for at in hit)
        elif LOOKS_LIKE.search(text):
            found.add("%s: something that looks like a key" % where)
        return bool(hit)

    code, kinds = run("api-resources", "--namespaced", "--verbs=list", "-o", "name")
    kinds = [k for k in kinds.decode().split() if k not in LEFT_OUT]
    if code or not {"pods", "events", "secrets", "configmaps", "jobs.batch"} <= set(kinds):
        say("unknown", "objects: the kinds that this cluster has cannot be listed")
        return out
    control, missed = 0, []
    for ns in OURS + GATEWAY + MAYBE:
        code, there = run("get", "namespace", ns, "--ignore-not-found", "-o", "name")
        if code == 0 and not there.strip():
            if ns in MAYBE:
                say("seen", "%s: this namespace is not there" % ns)
            else:
                missed.append("namespace %s, which is not there" % ns)
            continue
        objects, logs = items(ns, ",".join(kinds)), 0
        if objects is None:
            missed.append("the objects in %s" % ns)
            continue
        for d in objects:
            at = "%s/%s" % (ns, d["metadata"]["name"])
            if d["kind"] == "Secret":   # a Secret may hold it, but only its own data, and not its notes
                data = json.dumps(d.pop("data", None)).encode()
                if HOLDERS.fullmatch(at):
                    control += any(form in data for form, _ in needles)
                elif any(form in data for form, _ in needles):
                    say("seen", "Secret %s holds one of the keys too" % at)
            look(json.dumps(d, ensure_ascii=False).encode(), "%s %s" % (d["kind"], at))
        for d in objects:
            if d["kind"] != "Pod":
                continue
            status, spec = d.get("status") or {}, d.get("spec") or {}
            states = {c["name"]: c for kind in ("initContainerStatuses", "containerStatuses", "ephemeralContainerStatuses") for c in status.get(kind) or []}
            declared = [c["name"] for kind in ("initContainers", "containers", "ephemeralContainers") for c in spec.get(kind) or []]
            if not declared:
                missed.append("the containers of pod %s/%s" % (ns, d["metadata"]["name"]))
            for name in dict.fromkeys(declared + list(states)):
                c = states.get(name, {})
                state, times = c.get("state") or {}, c.get("restartCount", 0) or int(bool(c.get("lastState")))
                if not state:   # its log is read all the same: a key in it counts
                    missed.append("the state of container %s/%s, %s" % (ns, d["metadata"]["name"], name))
                if times > 1:
                    say("seen", "%s/%s, %s: %d restarts. Only the last two logs can be read" % (ns, d["metadata"]["name"], name, times))
                for previous in ([] if "waiting" in state and not times else [False]) + ([True] if times else []):   # one that never ran has no log
                    where = "log of %s/%s, %s%s" % (ns, d["metadata"]["name"], name, ", before its restart" if previous else "")
                    code, text = run("logs", "pod/" + d["metadata"]["name"], "-n", ns, "-c", name, *(["--previous"] if previous else []))
                    if code:
                        missed.append("the " + where)
                    else:
                        logs += 1
                        look(text, where)
        say("seen", "%s: %d objects and %d logs were read" % (ns, len(objects), logs))
        if not logs and ns in ("dust-trial", "openshift-ingress"):   # the made-up service and the gateway run there
            missed.append("any log in %s" % ns)
    for text in sorted(found):
        say("PROBLEM", text)
    for text in missed:
        say("unknown", "not read: " + text)
    if control < 4:   # trial-keys, advisor-model and the two provider keys
        say("unknown", "control: the search does not find the keys in the Secrets where they are, so it shows nothing")
    if not found and not missed and control >= 4:
        say("ok", "no key in arguments, settings, notes, events and logs of these namespaces")
    return out


def main(argv):
    if argv:
        print("usage: see the top of this file", file=sys.stderr)
        return 3
    try:
        out = search()
    except Exception as error:   # its text could hold a key
        out = ["unknown: the search broke off (%s)" % type(error).__name__]
    print("\n".join(out))
    return 1 if any(x.startswith("PROBLEM") for x in out) else 2 if any(x.startswith("unknown") for x in out) else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
