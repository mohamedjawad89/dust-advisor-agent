"""A small cluster in a file, for the tests of scripts/test/trial/trial.sh. Run as `oc` it does what that script asks for. The
gateway sends each call where the objects in the cluster say, and the model service is a line in a log."""
import json, os, sys

HERE = os.path.dirname(os.path.abspath(__file__))
API, KEYNS = "https://api.example.com:6443", "models-as-a-service"


def kind_of(word):
    word = word.lower().split(".")[0]
    word = {"ns": "namespace", "maasauthpolicies": "maasauthpolicy"}.get(word, word)
    return word if word.endswith("ss") else word.rstrip("s")


def send(w, plan):
    """The calls of one plan, through a gateway that does what the objects in the cluster say. Adds to the log of the service."""
    import base64
    sys.path[:0] = [os.path.join(HERE, "trial"), os.environ["PYYAML"]]
    import gateway_check as g, model_service as m
    test_keys = {base64.b64decode(v).decode(): k for k, v in w["objects"]["secret dust-trial trial-keys"]["data"].items()}
    out, used = [], {}

    def note(what, **more):
        w["log"].append({"n": len(w["log"]), "what": what, **more})

    def gateway(body):
        name = body["model"]
        model = w["objects"].get("externalmodel %s %s" % (KEYNS, name))
        if not model:
            return 404, "", b"{}"
        ref = model["spec"]["externalProviderRefs"][0]["ref"]["name"]
        provider = w["objects"]["externalprovider %s %s" % (KEYNS, ref)]
        port = {str(v): k for k, v in m.PORTS.items()}[model["metadata"]["annotations"]["maas.opendatahub.io/port"]]
        key = base64.b64decode(w["objects"]["secret %s %s" % (KEYNS, provider["spec"]["auth"]["secretRef"]["name"])]["data"]["api-key"]).decode()
        limits = [r["tokenRateLimits"][0] for r in w["objects"]["maassubscription %s dust" % KEYNS]["spec"]["modelRefs"] if r["name"] == name]
        if used.get(name, 0) >= limits[0]["limit"]:
            return 429, "", b"{}"
        if port != "right" and w.get("fault") != "no check":
            note("connection", port=port, how="broke before a request", reason="TLSV1_ALERT_UNKNOWN_CA")
            return 503, "", b""
        case = body["messages"][-1]["content"][7:]
        status, answer, _ = m.play(case, key)
        w["arrivals"] += 1
        note("arrival", id=w["arrivals"], port=port, method="POST", path="chat", key=test_keys.get(key, "unknown"))
        note("outcome", id=w["arrivals"], status=status, case=case, checksum=m.checksum(body))
        used[name] = used.get(name, 0) + ((answer or {}).get("usage") or {}).get("total_tokens", 0)
        return status, "", b"x" if answer is None else json.dumps(answer).encode()

    g.call(plan, lambda line: out.append(json.dumps(line)), gateway, 0)
    return "\n".join(out) + "\n"


def oc(w, args, stdin):
    a, objects = " ".join(args), w["objects"]
    ns = args[args.index("-n") + 1] if "-n" in args else ""
    words = [x for i, x in enumerate(args) if not x.startswith("-") and (i == 0 or args[i - 1] not in ("-n", "-l", "-o", "-f"))]
    if a == "whoami --show-server":
        return 0, API
    if a.startswith("auth can-i"):
        return 0, w.get("admin", "yes")
    if a.startswith("create configmap"):
        return 0, json.dumps({"kind": "ConfigMap", "metadata": {"name": words[2], "namespace": ns}, "files": [x for x in args if x.startswith("--from-file")]})
    if a.startswith("create job"):
        return 0, json.dumps({"kind": "Job", "metadata": {"name": words[2], "namespace": ns}, "spec": {"template": {"spec": {"containers": [{"name": "x"}]}}}})
    if words[0] in ("create", "apply"):
        import base64
        sys.path.insert(0, os.environ["PYYAML"])
        import yaml
        text = open(args[args.index("-f") + 1]).read() if "-" not in args else stdin
        for d in [d for d in yaml.safe_load_all(text) if d]:
            for d in d.get("items", [d]):
                key = " ".join((d["kind"].lower(), d["metadata"].get("namespace", ""), d["metadata"]["name"]))
                if words[0] == "create" and key in objects:
                    return 1, "there already"
                old = objects.get(key, {"metadata": {}})["metadata"]
                d["metadata"] = {**old, **d["metadata"], "annotations": {**old.get("annotations", {}), **d["metadata"].get("annotations", {})}}
                d.setdefault("data", {}).update({k: base64.b64encode(v.encode()).decode() for k, v in d.pop("stringData", {}).items()})
                objects[key] = d
                if d["kind"] == "MaaSSubscription":
                    w["limits"].append(d["spec"]["modelRefs"][0]["tokenRateLimits"][0])
                if d["metadata"]["name"] == "trial-calls":
                    d["log"], d["state"] = send(w, d["spec"]["template"]["spec"]["containers"][0]["command"][-1]), "Complete"
                    if w.get("fault") == "restart":
                        w["pod"] = "trial-model-2/0 "
                if d["metadata"]["name"] == "trial-key":
                    env = {e["name"]: e["value"] for e in d["spec"]["template"]["spec"]["containers"][0]["env"]}
                    d["state"] = "Failed" if w.get("fault") == "gateway down" or w.get("fault") == "one key stays" and env["ID"] == "id-2" else "Complete"
                    if env["MODE"] == "drop" and d["state"] == "Complete":
                        w["gateway_keys"].remove(env["ID"])
                    d["log"] = "keys: " + " ".join(w["gateway_keys"]) if env["MODE"] == "list" else "done"
        return 0, ""
    if words[0] == "start-build":
        return (1 if w.get("fault") == "build" else 0), ""
    if words[0] == "rollout":
        return 0, ""
    if a.startswith("logs pod/"):
        return 0, "".join(json.dumps(x) + "\n" for x in w["log"])
    if a.startswith("logs job/"):
        return 0, objects["job %s %s" % (ns, words[1][4:])]["log"]
    if a.startswith("get pods"):
        return 0, w["pod"]
    if words[0] == "delete":
        kind = kind_of(words[1])
        for name in words[2:]:
            if objects.pop(" ".join((kind, ns, name)), None) is None and "--ignore-not-found" not in args:
                return 1, "not found"
            if kind == "namespace":
                for key in [k for k in objects if k.split(" ")[1] == name]:
                    del objects[key]
        return 0, ""
    if words[0] == "get":
        kind, names, label = kind_of(words[1]), words[2:], args[args.index("-l") + 1].split("=") if "-l" in args else None
        if w.get("fault") == "cannot read " + kind:
            return 1, ""
        found = [d for k, d in objects.items() if k.split(" ")[:2] == [kind, ns] and (not names or d["metadata"]["name"] in names) and (not label or d["metadata"].get("labels", {}).get(label[0]) == label[1])]
        form = args[args.index("-o") + 1]
        if form == "name":
            return 0, "".join("%s/%s\n" % (kind, d["metadata"]["name"]) for d in found)
        if form == "json":
            return (0, json.dumps(found[0])) if found else (1, "")
        if "annotations.dust/trial" in form:
            return 0, "there " + found[0]["metadata"].get("annotations", {}).get("dust/trial", "") if found else ""
        if ".spec.endpoint" in form:
            return 0, "".join(d["spec"]["endpoint"] + "\n" for d in found)
        if ".status.conditions" in form:
            return 0, "there %s " % found[0]["state"]
    raise AssertionError("not expected: oc " + a)


if __name__ == "__main__":
    given = sys.stdin.read() if "-" in sys.argv else ""   # first: the programs of one pipe run at the same time
    with open(os.environ["WORLD"]) as f:
        world = json.load(f)
    world["calls"].append(" ".join(sys.argv[1:]))
    code, text = oc(world, sys.argv[1:], given)
    with open(os.environ["WORLD"] + ".new.%d" % os.getpid(), "w") as f:
        json.dump(world, f)
    os.replace(f.name, os.environ["WORLD"])
    sys.stdout.write(text)
    sys.exit(code)
