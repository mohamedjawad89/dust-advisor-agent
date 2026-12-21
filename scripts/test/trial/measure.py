#!/usr/bin/env python3
"""What the parts of the gateway use, for the trial. With oc signed in as a cluster admin. Changes nothing.

  measure.py watch            prints one JSON object every 15 seconds, for 15 minutes at most: what each namespace uses now
  measure.py report <idle> <in use>     compares two such lists, and adds what was asked for, the volumes and the workers

"In use" is the light load of the trial, one call after another, and not that of an audience. The numbers come from the
cluster's own metrics, which are averages from a little earlier. How much earlier is not known: only that the last ones were
taken after those of the idle gateway. So they help to choose the workers and prove no limit. A number that is missing in any
reading is unknown and never a zero, and so is the use of a namespace whose pods or containers changed in between, or whose
numbers are not of exactly the containers that run. Workers are counted in
the order of their names, which are not printed. The end is that of gateway_check.py: 0 only when all are there.
Python 3.9 and oc. No other library.
"""
import json, os, re, subprocess, sys, time

NAMESPACES = ("openshift-ingress", "models-as-a-service", "redhat-ai-gateway-infra", "kuadrant-system", "openshift-operators", "redhat-ods-operator", "redhat-ods-applications",
              "redhat-ods-monitoring", "rhoai-model-registries", "openshift-user-workload-monitoring")
MUST = ("openshift-ingress", "redhat-ai-gateway-infra", "kuadrant-system")   # the others are named when they are not there
UNITS = {"": 1, "k": 1e3, "M": 1e6, "G": 1e9, "T": 1e12, "Ki": 2**10, "Mi": 2**20, "Gi": 2**30, "Ti": 2**40, "m": 1e-3, "u": 1e-6, "n": 1e-9}


def oc(*args):
    r = subprocess.run(["oc", *args], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, universal_newlines=True)
    return r.returncode, r.stdout


def number(text):
    m = re.fullmatch(r"([0-9]+(?:\.[0-9]+)?)([A-Za-z]*)", str(text))
    if not m or m[2] not in UNITS:
        raise ValueError("not a quantity")
    return float(m[1]) * UNITS[m[2]]


def items(run, *what):
    code, text = run("get", *what, "-o", "json")
    if code:
        raise ValueError("cannot be read")
    return json.loads(text)["items"]


def active(pod):
    """The names of the containers of a pod that run now, also those that only prepare it. ValueError when that is not clear for one of them."""
    spec, status, out = pod["spec"], pod.get("status") or {}, []
    for kind in ("initContainer", "container", "ephemeralContainer"):
        declared, states = sorted(c["name"] for c in spec.get(kind + "s") or []), status.get(kind + "Statuses") or []
        if not states and not spec.get("nodeName"):
            continue   # it has no worker yet, so nothing of it runs
        if declared != sorted(c["name"] for c in states) or [c for c in states if len(c.get("state") or {}) != 1]:
            raise ValueError("a container without a state")
        out += [c["name"] for c in states if "running" in c["state"]]
    return sorted(out)


def members(pods):
    """Pod -> its containers that run now, for the pods where any does."""
    return {p["metadata"]["name"]: active(p) for p in pods if active(p)}


def used(run):
    """Namespace -> processors, bytes, time and what was measured. None unless the numbers are of exactly the containers that run."""
    out = {}
    for ns in NAMESPACES:
        out[ns] = None
        try:
            now = members(p for p in items(run, "pods", "-n", ns) if (p.get("status") or {}).get("phase") not in ("Succeeded", "Failed"))
            code, text = run("get", "--raw", "/apis/metrics.k8s.io/v1beta1/namespaces/%s/pods" % ns)
            if code:
                continue
            rows = json.loads(text)["items"]
            if sorted((d["metadata"]["name"], sorted(c["name"] for c in d["containers"])) for d in rows) != sorted(now.items()):
                continue   # one is missing, or there is one too many, for example of a pod that is gone
            every = [c["usage"] for d in rows for c in d["containers"]]
            out[ns] = {"cpu": sum(number(u["cpu"]) for u in every), "memory": sum(number(u["memory"]) for u in every), "measured": now,
                       "first": min((d["timestamp"] for d in rows), default=""), "last": max((d["timestamp"] for d in rows), default="")}
        except (ValueError, KeyError, TypeError, AttributeError):
            pass
    return out


def asked(pod):
    """Processors and bytes that a pod reserves on its worker, as Kubernetes counts them."""
    spec, out = pod["spec"], []
    for what in ("cpu", "memory"):
        want = lambda of: number(((of.get("resources") or {}).get("requests") or {}).get(what, 0))
        beside = most = 0   # one after another: those that stay (Always) add to all that start later, and not to earlier ones
        for c in spec.get("initContainers") or []:
            most = max(most, beside + want(c))
            beside += want(c) if c.get("restartPolicy") == "Always" else 0
        most = max(most, beside + sum(map(want, spec["containers"])))
        if what in ((spec.get("resources") or {}).get("requests") or {}):   # asked for the pod as a whole: that counts instead
            most = want(spec)
        out.append(most + number((spec.get("overhead") or {}).get(what, 0)))
    return out


def size(processors, memory):
    return "%.2f processors, %.1f GiB" % (processors, memory / 2**30)


def report(idle, busy, run=oc):
    out = []
    say = lambda word, text: out.append("%s: %s" % (word, text))
    if not idle or len(busy) < 2:
        say("unknown", "use: there are too few readings (%d idle, %d in use)" % (len(idle), len(busy)))
        return out
    pods = items(run, "pods", "--all-namespaces")
    alive = [p for p in pods if (p.get("status") or {}).get("phase") not in ("Succeeded", "Failed")]
    for ns in NAMESPACES:
        here = [p for p in alive if p["metadata"]["namespace"] == ns]
        if not here:
            say("unknown" if ns in MUST else "seen", "%s: no pods" % ns)
            continue
        want = [sum(x) for x in zip(*map(asked, here))]
        try:
            now = members(here)
        except (ValueError, KeyError, TypeError, AttributeError):
            now = None
        readings = [x.get(ns) for x in idle + busy]
        whole = [x for x in readings[len(idle):] if x]
        top = [max((x[w] for x in whole), default=0) for w in ("cpu", "memory")]
        problem = "%d of %d readings are not complete" % (readings.count(None), len(readings)) if None in readings \
            else "it is not clear which of its containers run" if now is None \
            else "its pods or containers changed meanwhile" if any(x["measured"] != now for x in readings) \
            else "the numbers are not newer than those of the idle gateway" if not whole[-1]["first"] > readings[len(idle) - 1]["last"] else ""
        if problem:
            say("unknown", "%s: what it uses, because %s. %sIt reserves %s" % (ns, problem, "Seen in use: %s. " % size(*top) if whole else "", size(*want)))
            continue
        before = readings[len(idle) - 1]
        say("seen", "%s, %d pods: idle %s; in use at most %s in %d readings; reserved %s" % (ns, len(here), size(before["cpu"], before["memory"]), size(*top), len(whole), size(*want)))
    stats, workers = {}, items(run, "nodes", "-l", "node-role.kubernetes.io/worker")
    for n, node in enumerate(sorted(workers, key=lambda d: d["metadata"]["name"]), 1):
        name = node["metadata"]["name"]
        have = [number(node["status"]["allocatable"][w]) for w in ("cpu", "memory")]
        want = [sum(x) for x in zip([0, 0], *(asked(p) for p in alive if p["spec"].get("nodeName") == name))]
        say("seen", "worker %d: %s of %s are reserved, by all pods on it" % (n, size(*want), size(*have)))
        code, text = run("get", "--raw", "/api/v1/nodes/%s/proxy/stats/summary" % name)
        try:
            for p in json.loads(text)["pods"] if code == 0 else []:
                for v in p.get("volume") or []:
                    if v.get("pvcRef") and "usedBytes" in v:
                        stats[v["pvcRef"]["namespace"], v["pvcRef"]["name"]] = v["usedBytes"]
        except (ValueError, KeyError, TypeError):
            pass
    if not workers:
        say("unknown", "workers: none was found")
    for ns in NAMESPACES:
        for d in items(run, "persistentvolumeclaims", "-n", ns):
            name, have = d["metadata"]["name"], ((d.get("status") or {}).get("capacity") or {}).get("storage")
            if have is None or (ns, name) not in stats:
                say("unknown", "volume %s/%s: how full it is" % (ns, name))
            else:
                say("seen", "volume %s/%s: %.2f of %.1f GiB, storage class %s" % (ns, name, stats[ns, name] / 2**30, number(have) / 2**30, d["spec"].get("storageClassName") or "not named"))
    return out


def read(path):
    with open(path) as f:   # the last line can be cut off, when the program was stopped while it wrote
        return [json.loads(line) for line in f if line.endswith("\n")]


def main(argv):
    if argv == ["watch"]:
        for _ in range(60):
            print(json.dumps(used(oc)), flush=True)
            time.sleep(float(os.environ.get("INTERVAL", "15")))
        return 0
    if len(argv) == 3 and argv[0] == "report":
        try:
            out = report(read(argv[1]), read(argv[2]))
        except (OSError, ValueError, KeyError, TypeError, AttributeError, IndexError) as error:
            out = ["unknown: the numbers cannot be read (%s)" % type(error).__name__]
        print("\n".join(out))
        return 2 if any(x.startswith("unknown") for x in out) else 0
    print("usage: see the top of this file", file=sys.stderr)
    return 3


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
