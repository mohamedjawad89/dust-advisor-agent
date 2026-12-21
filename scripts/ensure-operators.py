#!/usr/bin/env python3
"""Installs every operator in a stream of Subscriptions in exactly the version it names, then waits for all of them.

  oc kustomize gitops/bootstrap/operators | scripts/ensure-operators.py

Every Subscription must have startingCSV and manual approval. Before anything is changed it checks all of them:
  - an operator that is there in another version, or on its way to one, is left alone and is an error
  - the catalog must offer the version
Then it creates what is missing (Namespace, an OperatorGroup only when the namespace has none, Subscription), approves
only the InstallPlan of that version, and polls every 30 s until the operators run in that version.
Deadline 20 min. Exit 1 names the package.
"""
import json, os, subprocess, sys, time
import yaml

DEADLINE_S = int(os.environ.get("OPERATOR_DEADLINE_S", "1200"))


def oc(*args, stdin=None, check=True):
    r = subprocess.run(["oc", *args], input=stdin, capture_output=True, text=True)
    if check and r.returncode != 0:
        raise RuntimeError(f"oc {' '.join(args)}: {r.stderr.strip()}")
    return r.stdout


def items(kind, *selector):
    return json.loads(oc("get", kind, "-A", *selector, "-o", "json"))["items"]


def items_in(kind, ns):
    return json.loads(oc("get", kind, "-n", ns, "-o", "json"))["items"]


def apply(doc):
    oc("apply", "-f", "-", stdin=yaml.safe_dump(doc))


def offered(sub):
    """The versions the catalog offers in the wanted channel, or None when it cannot be read."""
    out = oc("get", "packagemanifests.packages.operators.coreos.com", "-n", sub["spec"]["sourceNamespace"],
             "-l", "catalog=" + sub["spec"]["source"], "-o", "json", check=False)
    pkg = next((p for p in json.loads(out)["items"] if p["metadata"]["name"] == sub["spec"]["name"]), None) if out.strip() else None
    if not pkg:
        return None
    channel = next((c for c in pkg["status"]["channels"] if c["name"] == sub["spec"]["channel"]), {})
    return [e["name"] for e in channel.get("entries", [])]


def same_operator(a, b):
    return a.split(".")[0] == b.split(".")[0]


def other_version(sub, pin, plans):
    """The other version this operator is on its way to, or None. One that is only offered, not approved, is no problem.
    Without a Subscription (sub is {}) every approved plan that has not ended counts."""
    st = sub.get("status", {})
    ref = (st.get("installPlanRef") or {}).get("name")
    current = st.get("currentCSV")
    if current and current != pin and ref not in [p["metadata"]["name"] for p in plans]:
        return current   # it names another version and its plan cannot be looked at
    for p in plans:
        if not p["spec"].get("approved"):
            continue
        ended = p.get("status", {}).get("phase") in ("Complete", "Failed")
        if (ref and p["metadata"]["name"] == ref) or not ended:   # an ended plan that no Subscription names is history
            for name in p["spec"].get("clusterServiceVersionNames", []):
                if name != pin and same_operator(name, pin):
                    return name
    return None


def main():
    docs = [d for d in yaml.safe_load_all(sys.stdin) if d]
    subs_wanted = [d for d in docs if d["kind"] == "Subscription"]
    by_ns = lambda kind: {d["metadata"]["namespace"] for d in items(kind)}  # noqa: E731
    subs = items("subscriptions.operators.coreos.com")
    # copied CSVs (one per namespace for AllNamespaces operators) are filtered by the API server: hundreds of MB
    csvs = items("clusterserviceversions.operators.coreos.com", "-l", "!olm.copiedFrom")
    # of every namespace: a plan can be at work without a Subscription, and in another namespace than the wanted one
    all_plans = items("installplans.operators.coreos.com")
    og_ns = by_ns("operatorgroups.operators.coreos.com")
    namespaces = set(oc("get", "ns", "-o", "jsonpath={.items[*].metadata.name}").split())

    plan, problems, found = {}, [], 0   # plan: package -> (namespace, version, Subscription to create or None)
    for want in subs_wanted:
        spec, ns = want["spec"], want["metadata"]["namespace"]
        pkg, pin = spec["name"], spec.get("startingCSV")
        if not pin or spec.get("installPlanApproval") != "Manual":
            problems.append(f"{pkg}: no fixed version in the Subscription")
            continue
        have = next((s for s in subs if s["spec"]["name"] == pkg), None)
        mine = [c for c in csvs if same_operator(c["metadata"]["name"], pin)
                or any(k.startswith(f"operators.coreos.com/{pkg}.") for k in c["metadata"].get("labels", {}))]
        csv = next((c for c in mine if c["metadata"]["name"] != pin), mine[0] if mine else None)   # another version counts first
        coming = None if have else other_version({}, pin, all_plans)
        if have:
            hns, st = have["metadata"]["namespace"], have.get("status", {})
            now = st.get("installedCSV") or have["spec"].get("startingCSV") or "a version it does not name"
            coming = other_version(have, pin, [p for p in all_plans if p["metadata"]["namespace"] == hns])
            if now == pin and coming:
                problems.append(f"{pkg} in {hns} is being changed to {coming}. This demo needs {pin}. It is left as it is")
            elif now != pin:
                problems.append(f"{pkg} is already in {hns} as {now}. This demo needs {pin}. It is left as it is")
            elif have["spec"].get("installPlanApproval") != "Manual":
                problems.append(f"{pkg} is already in {hns} as {pin}, but it updates itself. Set its approval to Manual first")
            else:
                print(f"already there: {pkg} ({pin} in {hns})")
                if spec.get("config") and have["spec"].get("config") != spec["config"]:
                    print(f"  {pkg}: its settings differ from the ones this demo was written for; they are left as they are")
                plan[pkg] = (hns, pin, None)
        elif coming:
            problems.append(f"{pkg} is being installed as {coming}, without a Subscription. This demo needs {pin}. It is left as it is")
        elif csv:
            name, phase = csv["metadata"]["name"], csv.get("status", {}).get("phase")
            if name == pin and phase == "Succeeded":
                print(f"already there: {pkg} ({pin} in {csv['metadata']['namespace']}, without a Subscription)")
                found += 1
            else:
                problems.append(f"{pkg} is already in {csv['metadata']['namespace']} as {name} ({phase}). This demo needs {pin}. It is left as it is")
        else:
            there = offered(want)
            if there is None:
                problems.append(f"{pkg}: the catalog {spec['source']} cannot be read or does not have it")
            elif pin not in there:
                problems.append(f"{pkg}: channel {spec['channel']} does not offer {pin}. It offers: {' '.join(there) or 'nothing'}")
            else:
                plan[pkg] = (ns, pin, want)
    if problems:
        for p in problems:
            print("FAILED: " + p)
        print("nothing was changed")
        sys.exit(1)

    for pkg, (ns, pin, want) in plan.items():
        if not want:
            continue
        print(f"installing: {pkg} ({pin}, namespace {ns})")
        if ns not in namespaces:
            apply({"apiVersion": "v1", "kind": "Namespace", "metadata": {"name": ns}})
            namespaces.add(ns)
        og = next((d for d in docs if d["kind"] == "OperatorGroup" and d["metadata"]["namespace"] == ns), None)
        if og and ns not in og_ns:   # a second one stops every operator in the namespace
            apply(og)
            og_ns.add(ns)
        apply(want)

    start, done, failed = time.time(), set(), {}
    while True:
        line = []
        for pkg, (ns, pin, _) in plan.items():
            if pkg in done or pkg in failed:
                continue
            sub = next((s for s in items_in("subscriptions.operators.coreos.com", ns) if s["spec"]["name"] == pkg), {})
            now = sub.get("status", {}).get("installedCSV")
            plans = items_in("installplans.operators.coreos.com", ns)
            coming = now if now and now != pin else other_version(sub, pin, plans)
            if coming:
                failed[pkg] = f"it runs as {coming} or is being changed to it, not {pin}"
                continue
            if not now:
                for ip in plans:
                    if not ip["spec"].get("approved") and pin in ip["spec"].get("clusterServiceVersionNames", []):
                        oc("patch", "installplan", ip["metadata"]["name"], "-n", ns, "--type", "merge", "-p", '{"spec":{"approved":true}}')
                        print(f"  approved InstallPlan {ip['metadata']['name']} for {pin}")
            phase = oc("get", "csv", pin, "-n", ns, "-o", "jsonpath={.status.phase}", check=False) or "not there yet"
            if phase == "Succeeded" and now:
                done.add(pkg)
            elif phase == "Failed":
                failed[pkg] = oc("get", "csv", pin, "-n", ns, "-o", "jsonpath={.status.message}", check=False)
            line.append(f"{pkg}={phase}")
        if len(done) + len(failed) == len(plan):
            break
        if time.time() - start > DEADLINE_S:
            failed.update({pkg: "deadline exceeded" for pkg in plan if pkg not in done and pkg not in failed})
            break
        print(time.strftime("%H:%M:%S"), " ".join(line), flush=True)
        time.sleep(30)
    for pkg, why in failed.items():
        print(f"FAILED: {pkg}: {why}  (oc get csv,subscription,installplan -n {plan[pkg][0]})")
    print(f"operators ready: {found + len(done)} of {found + len(plan)}")
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
