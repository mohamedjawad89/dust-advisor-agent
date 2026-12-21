"""A small cluster in a file, for the tests of scripts/test/trial/trial.sh. Run as `oc` it does what that script asks for. The
gateway sends each call where the objects in the cluster say, and the model service is a line in a log."""
import fcntl, json, os, sys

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
    out, used = [], w["used"]   # a count belongs to a model and a window, also over several plans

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
        if name == "dust-main" and w.get("stuck_key"):   # this gateway does not hear of a new key any more
            key = {v: k for k, v in test_keys.items()}[w["stuck_key"]]
        limits = [r["tokenRateLimits"][0] for r in w["objects"]["maassubscription %s dust" % KEYNS]["spec"]["modelRefs"] if r["name"] == name]
        count = name + " " + limits[0]["window"]
        if used.get(count, 0) >= limits[0]["limit"]:
            return 429, "", b"{}"
        if port != "right" and w.get("fault") != "no check":
            note("connection", port=port, how="broke before a request", reason="TLSV1_ALERT_UNKNOWN_CA")
            return 503, "", b""
        case = body["messages"][-1]["content"][7:]
        status, answer, _ = m.play(case, key)
        w["arrivals"] += 1
        note("arrival", id=w["arrivals"], port=port, method="POST", path="chat", key=test_keys.get(key, "unknown"))
        note("outcome", id=w["arrivals"], status=status, case=case, checksum=m.checksum(body))
        used[count] = used.get(count, 0) + ((answer or {}).get("usage") or {}).get("total_tokens", 0)
        return status, "", b"x" if answer is None else json.dumps(answer).encode()

    g.call(plan, lambda line: out.append(json.dumps(line)), gateway, 0)
    return "\n".join(out) + "\n"


def tries(w, account, mode):
    """What refused_check.py gets for one account. What is in "open" is let in. The fault "broken" answers 500, "no new keys"
    refuses everybody a new key, "cut" ends the pod while a key is being revoked, and "stays" revokes none."""
    sys.path.insert(0, os.path.join(HERE, "trial"))
    import refused_check as r
    out, keys, fault = [], w.setdefault("strangers", {}), w.get("fault")
    right = account == "dust-model/dust-model-client"

    class Cut(Exception):
        pass

    def gateway(method, path, bearer, body=None):
        if path == r.REVIEW:
            user, groups = r.identity(account)
            return 201, {"status": {"userInfo": {"username": user, "groups": groups + ["more"] * (w.get("groups") == account)}}}
        if fault == "broken" or fault == "broken for others" and not right:
            return 500, {}
        if method == "DELETE":
            if fault == "cut" and mode == "try":
                raise Cut
            if fault == "stays":
                return 500, {}
            keys.pop(path.split("/")[-1])
            return 200, {"status": "revoked"}
        if path.endswith("/search"):
            return (403, {}) if fault == "no list" else (200, {"data": [{"id": "from-before", "name": "x"}] + [{"id": k, "name": v[1]} for k, v in keys.items() if v[0] == account]})
        name = ("key-dust" if "subscription" in body else "key-any") if path == r.KEYS_PATH else {"x": "token-call", "": "call-nothing"}.get(bearer, "call-wrong")
        if not (right and fault != "no new keys") and "%s %s" % (account, name) not in w.get("open", []):
            return 401 if name in ("call-nothing", "call-wrong") else 403, {}
        if name.startswith("key"):
            w["issued"] = w.get("issued", 0) + 1
            keys["stranger-%d" % w["issued"]] = [account, body["name"]]
            return 201, {"key": "sk-oai-SECRET-of-a-stranger", "id": "stranger-%d" % w["issued"]}
        w["arrivals"] += 1
        w["log"] += [{"n": len(w["log"]), "what": "arrival", "id": w["arrivals"], "port": "right", "method": "POST", "path": "chat", "key": "first"},
                     {"n": len(w["log"]) + 1, "what": "outcome", "id": w["arrivals"], "status": 200, "case": "ok", "checksum": "x"}]
        return 200, {}

    write = lambda line: out.append(json.dumps(line))
    try:
        r.clean(account, "x", write, gateway, 0) if mode == "clean" else r.attempt(account, "x", write, gateway, 0, ("key-dust",) if mode == "allow" else tuple(r.TRIES))
    except Cut:
        return "\n".join(out) + "\n", "Failed"
    return "\n".join(out) + "\n", "Complete"


def note_of(objects, name, note):
    return objects["secret dust-app " + name]["metadata"]["annotations"].get("dust/" + note, "")


def make_key(w, objects, args):
    """scripts/model-key.sh, as far as its caller sees it. That it does so is tested in install_test.py (ModelKeyRun)."""
    import base64

    def put(name, key_id="", pending=""):
        value = base64.b64encode(("sk-oai-SECRET-of-" + key_id).encode()).decode() if key_id else ""
        old = objects.get("secret dust-app " + name, {"metadata": {}})["metadata"]
        objects["secret dust-app " + name] = {"metadata": {**old, "name": name, "annotations": {"dust/key-id": key_id, "dust/key-pending": pending}}, "data": {"key": value}}

    def new():
        w["made"] = w.get("made", 0) + 1
        w["gateway_keys"].append("id-%d" % (w["made"] + 10))
        w["order"].append("key")
        return w["gateway_keys"][-1]

    if args == ["seen"]:   # the pod with the new key goes when the restart is given up
        return (0 if (w.get("looked") or 0) > 1 else 1), ""   # twice: what was read the first time is then written down
    if args == ["gone"]:
        w["refusing"], w["looked"] = "", 0
        return 0, ""
    names = ("advisor-model", "advisor-model-next", "advisor-model-previous")
    for name in names:
        if "secret dust-app " + name not in objects:
            put(name)
    objects.setdefault("pod dust-trial trial-model-1", {"metadata": {"name": "trial-model-1"}, "spec": {"containers": [{"name": "service"}]}, "status": {"containerStatuses": [{"name": "service", "state": {"running": {}}, "restartCount": 0}]}})
    now, after, old = (note_of(objects, n, "key-id") for n in names)
    backend = objects.get("deployment dust-app advisor")
    if not now:
        put(names[0], new())
        return 0, "the new gateway key is in use\n"
    if args == ["renew"]:
        if w.get("fault") == "no new key":
            return 1, "  make: FAILED: the gateway gave no key (status 500)\nFAILED: there is no new key\n"
        assert backend["spec"]["template"]["spec"]["containers"][0]["env"][3] == {"name": "ONLY", "value": "mark-of-" + now}
        key_id = new()
        put(names[2], now)
        if w.get("fault") == "renewal goes well":
            put(names[0], key_id, "yes")
            return 1, "  switch: done\nFAILED: the new key is in use, but it is not proven\n"
        if w.get("fault") == "old key is lost":
            put(names[0], key_id, "yes")
        put(names[1], key_id)
        if w.get("fault") != "no restart":   # "no restart": the cluster did not take it, and everything else is the same
            w["refusing"] = "mark-of-" + ("another" if w.get("fault") == "another key" else now if w.get("fault") == "the old key is refused" else key_id)
        return 1, "  switch: done\n  restore: done\nFAILED: the older key is in use again, but it is not proven\n"
    if backend:
        return 1, "FAILED: not proven\n"
    if after or old:
        w["gateway_keys"] = [k for k in w["gateway_keys"] if k == now or k not in (after, old)]
        put(names[0], now), put(names[1]), put(names[2])
    if w.get("fault") == "a key too many" and args == [] and after:
        new()
    return 0, "the present key works and is kept\n"


def oc(w, args, stdin):
    a, objects = " ".join(args), w["objects"]
    ns = args[args.index("-n") + 1] if "-n" in args else ""
    words = [x for i, x in enumerate(args) if not x.startswith("-") and (i == 0 or args[i - 1] not in ("-n", "-l", "-o", "-f"))]
    if len(words) > 1 and "/" in words[1] and words[0] in ("get", "delete"):
        words[1:2] = words[1].split("/", 1)
    if a == "whoami --show-server":
        return 0, API
    if a == "create -f - -o json":   # the questions about rights. "rights": who or group, verb, resource, name
        out = []
        for x in json.loads(stdin)["items"]:
            t = x["spec"]["resourceAttributes"]
            yes = [r for r in w.get("rights", []) if r[0] in [x["spec"]["user"]] + x["spec"]["groups"] and r[1:3] == [t["verb"], t["resource"]] and r[3] in ("", t.get("name"))]
            out.append(json.dumps({**x, "status": {"allowed": bool(yes), **({"evaluationError": "x"} if w.get("fault") == "no rights known" else {})}}))
        return 0, "\n".join(out[:-1] if w.get("fault") == "an answer is missing" else out)
    if "--dry-run=server" in args:
        who, where = ([x[5:] for x in args if x.startswith("--as=")] or [""])[0], json.loads(stdin)["metadata"]["namespace"]
        if w.get("fault") == "no routes" or who and w.get("fault") == "other refusal":
            return 1, "error: no matches for kind HTTPRoute" if not who else 'Error from server (Forbidden): users "%s" is forbidden: User "admin" cannot impersonate resource "users"' % who
        if not who or "%s route in %s" % (who, where) in w.get("may", []):
            return 0, ""
        return 1, 'Error from server (Forbidden): error when creating "STDIN": httproutes.gateway.networking.k8s.io is forbidden: User "%s" cannot create resource "httproutes" in API group' % who
    if a.startswith("get endpointslices"):
        return 0, json.dumps({"items": [{"ports": [{"port": 6443}], "endpoints": [{"addresses": ["192.0.2.11"]}]}]})
    if a.startswith("auth can-i"):
        return 0, w.get("admin", "yes")
    if a.startswith("create configmap"):
        return 0, json.dumps({"kind": "ConfigMap", "metadata": {"name": words[2], "namespace": ns}, "files": [x for x in args if x.startswith("--from-file")]})
    if a.startswith("create job"):
        if "cronjob dust-model model-key" not in objects:
            return 1, "not found"
        return 0, json.dumps({"kind": "Job", "metadata": {"name": words[2], "namespace": ns}, "spec": {"template": {"spec": {"containers": [{"name": "x"}]}}}})
    if words[0] in ("create", "apply"):
        import base64
        text = open(args[args.index("-f") + 1]).read() if "-" not in args else stdin
        try:
            given = [json.loads(text)]   # much faster than YAML
        except ValueError:
            sys.path.insert(0, os.environ["PYYAML"])
            import yaml
            given = [d for d in yaml.load_all(text, getattr(yaml, "CSafeLoader", yaml.SafeLoader)) if d]
        for d in given:
            for d in d.get("items", [d]):
                key = " ".join((d["kind"].lower(), d["metadata"].get("namespace", ""), d["metadata"]["name"]))
                if words[0] == "create" and key in objects:
                    return 1, "there already"
                old = objects.get(key, {"metadata": {}})["metadata"]
                d["metadata"] = {**old, **d["metadata"], "annotations": {**old.get("annotations", {}), **d["metadata"].get("annotations", {})}}
                d.setdefault("data", {}).update({k: base64.b64encode(v.encode()).decode() for k, v in d.pop("stringData", {}).items()})
                w["count"] += 1
                d["metadata"].update(generation=w["count"], resourceVersion=str(w["count"]))
                objects[key] = d
                if w.get("fault") == "limit is not written" and d["kind"] == "MaaSSubscription" and '"limit": 10,' in json.dumps(d):
                    return 1, ""
                if d["kind"] == "MaaSSubscription":
                    w["limits"].append(d["spec"]["modelRefs"][0]["tokenRateLimits"][0])
                if d["metadata"]["name"] == "trial-calls":
                    plan = d["spec"]["template"]["spec"]["containers"][0]["command"][-1]
                    fault = w.get("fault") if plan != "unchanged" else ""   # it comes before any change, so there is nothing to put back
                    d["log"], d["state"] = send(w, plan), "Complete" if fault != "never ends" else ""
                    if fault == "settings change":
                        objects["maassubscription %s dust" % KEYNS]["metadata"]["generation"] = 0
                    if fault == "somebody else":
                        objects["secret %s maas-upstream-main-0123456789" % KEYNS] = {"metadata": {"name": "maas-upstream-main-0123456789"}}
                    if fault == "restart":
                        w["pod"] = "trial-model-2/0 "
                if d["metadata"]["name"] == "trial-watch":
                    d["holds"] = note_of(objects, "advisor-model-next", "key-id")
                if d["metadata"]["name"] in ("trial-refused", "trial-clean"):
                    pod = d["spec"]["template"]["spec"]
                    account = "%s/%s" % (d["metadata"]["namespace"], pod["serviceAccountName"])
                    assert {"name": "ACCOUNT", "value": account} in pod["containers"][0]["env"]
                    assert w["objects"]["namespace  dust-trial"]["metadata"]["annotations"]["dust/unsettled"] == account
                    d["log"], d["state"] = tries(w, account, pod["containers"][0]["command"][-1])
                if d["metadata"]["name"] == "trial-key":
                    env = {e["name"]: e["value"] for e in d["spec"]["template"]["spec"]["containers"][0]["env"]}
                    d["state"] = "Failed" if w.get("fault") == "gateway down" or w.get("fault") == "one key stays" and env["MODE"] == "drop" else "Complete"
                    if env["MODE"] == "drop" and d["state"] == "Complete":
                        w["gateway_keys"].remove(env["ID"])
                    d["log"] = "keys: " + " ".join(w["gateway_keys"]) if env["MODE"] == "list" else "done"
        return 0, ""
    if words[0] == "annotate":
        d = objects[" ".join((kind_of(words[1]), ns, words[2]))]
        d["metadata"].setdefault("annotations", {}).update(x.split("=", 1) for x in words[3:])
        w["order"].append("note " + " ".join(words[3:]))
        return (1 if w.get("fault") == "no notes" else 0), ""
    if words[0] == "make-key":
        return make_key(w, objects, words[1:])
    if a.startswith("get --raw /apis/metrics"):
        w["clock"] = w.get("clock", 0) + 1
        rows = [{"metadata": {"name": k.split(" ")[2]}, "timestamp": "2030-01-01T00:%02d:%02dZ" % divmod(w["clock"], 60), "containers": [{"name": c["name"], "usage": {"cpu": "250000000n", "memory": "524288Ki"}} for c in d["spec"]["containers"]]}
                for k, d in objects.items() if k.split(" ")[0] == "pod" and k.split(" ")[1] == a.split("/")[-2]]
        return (1, "") if w.get("fault") == "no numbers" else (0, json.dumps({"items": rows}))
    if a.startswith("get --raw"):
        return 0, json.dumps({"pods": [{"volume": [{"name": "x", "usedBytes": 2**28, "pvcRef": {"namespace": "redhat-ai-gateway-infra", "name": "data"}}]}]})
    if a in ("get pods --all-namespaces -o json", "get nodes -l node-role.kubernetes.io/worker -o json"):
        kind = words[1].rstrip("s")
        return 0, json.dumps({"items": [{**d, "metadata": {**d["metadata"], "namespace": k.split(" ")[1]}} for k, d in objects.items() if k.split(" ")[0] == kind]})
    if words[0] == "api-resources":
        return (1 if w.get("fault") == "no kinds" else 0), "pods\nevents\nsecrets\nconfigmaps\njobs.batch\npackagemanifests.packages.operators.coreos.com\n"
    if words[0] == "get" and "," in words[1]:   # key_search.py
        assert "packagemanifests" not in a
        return 0, json.dumps({"items": [{**d, "kind": k.split(" ")[0].capitalize()} for k, d in objects.items() if k.split(" ")[1] == ns]})
    if words[0] == "scale":
        objects["deployment dust-app advisor"]["spec"]["replicas"] = int(a[-1])
        return 0, ""
    if a.startswith("get pods") and "app=advisor" in a:
        d = objects.get("deployment dust-app advisor")
        return 0, ("pod/advisor-1\n" if d and d["spec"]["replicas"] else "") + ("pod/advisor-2\n" if w.get("refusing") else "")
    if a.startswith("logs pod/advisor-2"):
        w["looked"] = (w.get("looked") or 0) + 1
        return 0, json.dumps({"what": "client", "mark": w["refusing"], "is": "not the key it wants"}) + "\n" if w.get("refusing") else ""
    if a.startswith("logs pod/advisor-"):
        used = note_of(objects, "advisor-model", "key-id")
        good = used in w["gateway_keys"] and w.get("fault") != "cold start fails"
        return 0, json.dumps({"what": "client", "mark": "mark-of-" + used, "is": "answered" if good else "not answered", "status": 200 if good else 401}) + "\n"
    if a.startswith("logs job/trial-watch"):
        d = objects.get("job dust-app trial-watch")
        if not d:
            return 1, ""
        if w.get("fault") == "new key does not work":
            return 0, json.dumps({"what": "watch", "is": "unclear"}) + "\n"
        end = [] if d["holds"] in w["gateway_keys"] else ["still works" if w.get("fault") == "revoked key works on" else "refused"]
        return 0, "".join(json.dumps({"what": "watch", "mark": "mark-of-" + d["holds"], "is": x}) + "\n" for x in ["works"] + end)
    if words[0] == "start-build":
        return (1 if w.get("fault") == "build" else 0), ""
    if words[0] == "rollout":
        return 0, ""
    if a.startswith("logs pod/"):
        return 0, w.get("leak", "") if "gateway" in words[1] else "".join(json.dumps(x) + "\n" for x in w["log"])
    if a.startswith("logs job/"):
        return 0, objects["job %s %s" % (ns, words[1][4:])]["log"]
    if a.startswith("get pods") and "-l" in args:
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
        cell = lambda d, *path: str(d["metadata"].get(path[0], "") if len(path) == 1 else d["metadata"].get(path[0], {}).get(path[1], ""))
        note = lambda d, n: cell(d, "annotations", "dust/" + n)
        if "dust/key-id" in form:
            return 0, "".join("%s|%s|%s\n" % (n, note_of(objects, n, "key-id"), note_of(objects, n, "key-pending")) for n in names)
        owner = "{.metadata.labels.app\\.kubernetes\\.io/managed-by}"
        if form.startswith("jsonpath={range .items[*]}"):
            row = form[len("jsonpath={range .items[*]}"):-len('{"\\n"}{end}')]
            put = lambda d: row.replace(owner, cell(d, "labels", "app.kubernetes.io/managed-by")).replace("{.metadata.annotations.dust/trial}", note(d, "trial")).replace("{.metadata.name}", d["metadata"]["name"]) \
                .replace("{.metadata.generation}", cell(d, "generation")).replace("{.metadata.resourceVersion}", cell(d, "resourceVersion")).replace("{.spec.endpoint}", (d.get("spec") or {}).get("endpoint", ""))
            assert "{" not in "".join(map(put, found)), form
            return 0, "".join(put(d) + "\n" for d in found)
        if 'type=="Accepted"' in form:
            return 0, w.get("route", "False/NotAllowedByListeners ")
        if form == "jsonpath=there " + owner:
            return 0, "there " + cell(found[0], "labels", "app.kubernetes.io/managed-by") if found else ""
        if ".status.phase" in form:
            return 0, "there Ready/True" if found else ""
        for n in ("keys-before", "keys", "windows", "unsettled"):
            if form == "jsonpath={.metadata.annotations.dust/%s}" % n:
                return 0, note(found[0], n) if found else ""
        if form == "name":
            return 0, "".join("%s/%s\n" % (kind, d["metadata"]["name"]) for d in found)
        if form == "json" and not names:
            return 0, json.dumps({"items": found})
        if form == "json":
            return (0, json.dumps(found[0])) if found else (1, "")
        if "annotations.dust/trial" in form:
            return 0, "there " + found[0]["metadata"].get("annotations", {}).get("dust/trial", "") if found else ""
        if ".status.conditions" in form:
            return 0, "there %s " % found[0]["state"] if found else ""
    raise AssertionError("not expected: oc " + a)


if __name__ == "__main__":
    given = sys.stdin.read() if "-" in sys.argv else ""   # first: the programs of one pipe run at the same time
    lock = open(os.environ["WORLD"] + ".lock", "w")
    fcntl.flock(lock, fcntl.LOCK_EX)   # one at a time, also when the script does two things at once
    with open(os.environ["WORLD"]) as f:
        world = json.load(f)
    world["calls"].append(" ".join(sys.argv[1:]))
    code, text = oc(world, sys.argv[1:], given)
    with open(os.environ["WORLD"] + ".new.%d" % os.getpid(), "w") as f:
        json.dump(world, f)
    os.replace(f.name, os.environ["WORLD"])
    sys.stdout.write(text)
    sys.exit(code)
