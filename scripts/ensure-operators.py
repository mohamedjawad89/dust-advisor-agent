#!/usr/bin/env python3
"""Detect-or-install every operator in a Subscription stream, then wait for all of them.

  oc kustomize gitops/bootstrap/operators | scripts/ensure-operators.py

Per package it prints "already installed" (a Subscription or an OLM-installed CSV for that package in ANY
namespace, so an operator the lab shipped is reused) or "installing" (Namespace if missing, OperatorGroup
only when the namespace has none -- a second OperatorGroup breaks OLM for the namespace -- and the
Subscription). A Subscription with installPlanApproval Manual + startingCSV gets exactly that InstallPlan
approved (pins a version), and it is an error when the catalog does not offer that version. An operator that is
already there in another version is used and named in a WARN. Then it polls every 30 s, printing each CSV phase, until all are Succeeded.
Deadline 20 min (expected 2-10 min + 50 %). Exit 1 on a Failed CSV or the deadline, naming the package.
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
    out = oc("get", kind, "-A", *selector, "-o", "json", check=False)
    return json.loads(out)["items"] if out.strip() else []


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


def main():
    docs = [d for d in yaml.safe_load_all(sys.stdin) if d]
    subs_wanted = [d for d in docs if d["kind"] == "Subscription"]
    by_ns = lambda kind: {d["metadata"]["namespace"] for d in items(kind)}  # noqa: E731
    subs = items("subscriptions.operators.coreos.com")
    # copied CSVs (one per namespace for AllNamespaces operators) are filtered by the API server: hundreds of MB
    csvs = items("clusterserviceversions.operators.coreos.com", "-l", "!olm.copiedFrom")
    og_ns = by_ns("operatorgroups.operators.coreos.com")
    namespaces = set(oc("get", "ns", "-o", "jsonpath={.items[*].metadata.name}").split())

    watch = {}  # pkg -> (namespace, wanted subscription or None)
    for want in subs_wanted:
        pkg, ns = want["spec"]["name"], want["metadata"]["namespace"]
        have = next((s for s in subs if s["spec"]["name"] == pkg), None)
        pin = want["spec"].get("startingCSV")
        if have:
            hns = have["metadata"]["namespace"]
            now = have.get("status", {}).get("installedCSV")
            if pin and now and now != pin:
                print(f"WARN: {pkg} is installed as {now}, this demo was written for {pin}")
            print(f"already installed: {pkg} (Subscription in {hns}, {have.get('status', {}).get('installedCSV', 'installing')})")
            cfg = want["spec"].get("config")
            if cfg and have["spec"].get("config") != cfg:  # e.g. the operator's resources
                oc("patch", "subscription", have["metadata"]["name"], "-n", hns, "--type", "merge",
                   "-p", json.dumps({"spec": {"config": cfg}}))
                print(f"  {pkg}: Subscription config set")
            watch[pkg] = (hns, have)
            continue
        csv = next((c for c in csvs if any(k.startswith(f"operators.coreos.com/{pkg}.")
                                           for k in c["metadata"].get("labels", {}))), None)
        if csv:
            print(f"already installed: {pkg} (CSV {csv['metadata']['name']} in {csv['metadata']['namespace']}, no Subscription)")
            continue
        there = offered(want) if pin else None
        if there is not None and pin not in there:
            print(f"FAILED: {pkg}: channel {want['spec']['channel']} does not offer {pin}. It offers: {' '.join(there) or 'nothing'}")
            sys.exit(1)
        print(f"installing: {pkg} (channel {want['spec']['channel']}, namespace {ns})")
        if ns not in namespaces:
            apply({"apiVersion": "v1", "kind": "Namespace", "metadata": {"name": ns}})
            namespaces.add(ns)
        if ns != "openshift-operators":
            if ns in og_ns:
                print(f"  OperatorGroup already present in {ns}: not adding another")
            else:
                og = next((d for d in docs if d["kind"] == "OperatorGroup" and d["metadata"]["namespace"] == ns), None)
                if og:
                    apply(og)
                    og_ns.add(ns)
        apply(want)
        watch[pkg] = (ns, want)

    start, done, failed = time.time(), set(), {}
    while True:
        line = []
        for pkg, (ns, want) in watch.items():
            if pkg in done or pkg in failed:
                continue
            sub = json.loads(oc("get", "subscriptions.operators.coreos.com", "-n", ns, "-o", "json"))["items"]
            sub = next((s for s in sub if s["spec"]["name"] == pkg), {})
            spec, st = sub.get("spec", {}), sub.get("status", {})
            if spec.get("installPlanApproval") == "Manual" and spec.get("startingCSV"):
                for ip in json.loads(oc("get", "installplans.operators.coreos.com", "-n", ns, "-o", "json"))["items"]:
                    if (not ip["spec"].get("approved") and
                            spec["startingCSV"] in ip["spec"].get("clusterServiceVersionNames", [])):
                        oc("patch", "installplan", ip["metadata"]["name"], "-n", ns, "--type", "merge",
                           "-p", '{"spec":{"approved":true}}')
                        print(f"  approved InstallPlan {ip['metadata']['name']} for {spec['startingCSV']}")
            name = st.get("installedCSV") or st.get("currentCSV")
            phase = "no CSV yet"
            if name:
                phase = oc("get", "csv", name, "-n", ns, "-o", "jsonpath={.status.phase}", check=False) or "pending"
            if phase not in ("Succeeded", "Failed") and name:
                # An upgrade whose InstallPlan failed never finishes (OLM does not retry it), but the CSV it replaces
                # keeps running: the operator works, so take it and name the retry.
                ip = (st.get("installPlanRef") or {}).get("name", "")   # null after the retry patch below
                old = oc("get", "csv", name, "-n", ns, "-o", "jsonpath={.spec.replaces}", check=False)
                if (ip and old and
                        oc("get", "installplan", ip, "-n", ns, "-o", "jsonpath={.status.phase}", check=False) == "Failed" and
                        oc("get", "csv", old, "-n", ns, "-o", "jsonpath={.status.phase}", check=False) == "Replacing"):
                    # Seen on this cluster: OLM re-resolved after the failed plan and the Pending CSV were deleted and
                    # the Subscription status named the running CSV again; deleting the InstallPlan alone left it
                    # UpgradePending.
                    print(f"  {pkg}: the upgrade to {name} failed (InstallPlan {ip}); {old} keeps running and is used."
                          f" To retry it, first check the operator pod is Running:\n"
                          f"    oc get pods -n {ns}\n"
                          f"  then:\n"
                          f"    oc delete installplan {ip} -n {ns} && oc delete csv {name} -n {ns} &&"
                          f" oc patch subscription {sub['metadata']['name']} -n {ns} --subresource=status --type=merge"
                          f" -p '{{\"status\":{{\"currentCSV\":\"{old}\",\"installedCSV\":\"{old}\","
                          f"\"state\":\"AtLatestKnown\",\"installPlanRef\":null,\"installplan\":null}}}}'")
                    phase = "Succeeded"
            if phase == "Succeeded":
                done.add(pkg)
            elif phase == "Failed":
                failed[pkg] = oc("get", "csv", name, "-n", ns, "-o", "jsonpath={.status.message}", check=False)
            line.append(f"{pkg}={phase}")
        if len(done) + len(failed) == len(watch):
            break
        if time.time() - start > DEADLINE_S:
            for pkg in watch:
                if pkg not in done and pkg not in failed:
                    failed[pkg] = "deadline exceeded"
            break
        print(time.strftime("%H:%M:%S"), " ".join(line), flush=True)
        time.sleep(30)
    for pkg, why in failed.items():
        print(f"FAILED: {pkg}: {why}  (oc get csv,subscription,installplan -n {watch[pkg][0]})")
    print(f"operators ready: {len(done)}/{len(watch)} watched")
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
