#!/usr/bin/env python3
"""What the parts of the gateway use, for the trial. With oc signed in as a cluster admin. Changes nothing.

  measure.py watch            prints one JSON object every 15 seconds, for 15 minutes at most: what each namespace uses now
  measure.py report <idle> <in use>     compares two such lists, and adds what was asked for, the volumes and the workers

"In use" is the light load of the trial, one call after another, and not that of an audience. The numbers come from the
cluster's own metrics, which are an average and lag behind by up to a minute. So they help to choose the workers and prove
nothing. A number that is missing is unknown and never a zero. The end is that of gateway_check.py: 0 only when all are there.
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


def used(run):
    """Namespace -> processors, bytes, pods. Without one whose numbers are not all there."""
    out = {}
    for ns in NAMESPACES:
        try:
            running = {p["metadata"]["name"] for p in items(run, "pods", "-n", ns) if (p.get("status") or {}).get("phase") == "Running"}
            code, text = run("adm", "top", "pods", "-n", ns, "--no-headers")
            rows = [line.split() for line in text.splitlines() if line.strip()] if running else []
            if running <= {r[0] for r in rows}:
                out[ns] = [sum(number(r[1]) for r in rows), sum(number(r[2]) for r in rows), len(running)]
        except (ValueError, KeyError, TypeError, IndexError):
            pass
    return out


def asked(pod):
    """Processors and bytes that a pod reserves on its worker."""
    spec, out = pod["spec"], []
    for what in ("cpu", "memory"):
        want = lambda c: number(((c.get("resources") or {}).get("requests") or {}).get(what, 0))
        first = spec.get("initContainers") or []
        beside = sum(want(c) for c in first if c.get("restartPolicy") == "Always")
        out.append(max([sum(map(want, spec["containers"])) + beside] + [want(c) + beside for c in first if c.get("restartPolicy") != "Always"]) + number((spec.get("overhead") or {}).get(what, 0)))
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
        if any(ns not in x for x in (idle[-1], busy[-1])) or len([x for x in busy if ns in x]) < 2:
            say("unknown", "%s: what it uses. It reserves %s" % (ns, size(*want)))
            continue
        top = [max(x[ns][i] for x in busy if ns in x) for i in (0, 1)]
        say("seen", "%s, %d pods: idle %s; in use at most %s; reserved %s" % (ns, len(here), size(*idle[-1][ns][:2]), size(*top), size(*want)))
    stats, workers = {}, items(run, "nodes", "-l", "node-role.kubernetes.io/worker")
    for node in workers:
        name = node["metadata"]["name"]
        have = [number(node["status"]["allocatable"][w]) for w in ("cpu", "memory")]
        want = [sum(x) for x in zip([0, 0], *(asked(p) for p in alive if p["spec"].get("nodeName") == name))]
        say("seen", "worker: %s of %s are reserved" % (size(*want), size(*have)))   # its name is not needed here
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
