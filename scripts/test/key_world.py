"""A small gateway and cluster in memory, for the tests of the gateway key: three Secrets, the keys the gateway knows and one
backend. It answers the calls of gitops/platform/model/model-key.py. Run as `oc` it also does what scripts/model-key.sh asks
for: a Job is then one run of model-key.py. No port, no certificate, no cluster."""
import base64, datetime, importlib.util, json, os, sys

OWNER = "system:serviceaccount:dust-model:dust-model-client"
NAMES = ("advisor-model", "advisor-model-next", "advisor-model-previous")
CODE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "../../gitops/platform/model/model-key.py")
ACCOUNT, WORKER = "TOKEN-of-the-account", "TOKEN-of-the-worker"


def later(days):
    return (datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(days=days, minutes=5)).strftime("%Y-%m-%dT%H:%M:%SZ")


class Cut(BaseException):
    """The Job is gone in the middle of its work."""


class World:
    def __init__(self, state=None):
        self.s = state or {"secrets": {n: {"metadata": {"annotations": {}}, "data": {}} for n in NAMES}, "keys": {}, "answers": {}, "log": [], "jobs": {}, "did": [], "backend": None, "bad": [], "cut": None}
        self.secrets, self.keys = self.s["secrets"], self.s["keys"]   # keys: id -> [key, status, owner]
        self.answers = self.s["answers"]                             # "METHOD /start of the path" -> [status, body], instead of the usual answer

    def put(self, name, number, days=20, tested="", pending=""):
        """A working key in one Secret."""
        i = "id-%d" % number
        self.keys.setdefault(i, ["sk-oai-SECRET-number-%d" % number, "active", OWNER])
        self.secrets[name] = {"metadata": {"annotations": {"dust/key-id": i, "dust/key-expires": later(days), "dust/key-tested": tested, "dust/key-pending": pending}},
                              "data": {"key": base64.b64encode(self.keys[i][0].encode()).decode()}}

    def held(self, name):
        """Key and id in one Secret."""
        return base64.b64decode(self.secrets[name]["data"].get("key", "")).decode(), self.note(name, "id")

    def note(self, name, note):
        return self.secrets[name]["metadata"]["annotations"].get("dust/key-" + note, "")

    def active(self):
        return [i for i, k in self.keys.items() if k[1] == "active"]

    def answer(self, method, path, body, bearer):
        self.s["log"].append([method, path, body])
        cut = self.s["cut"]   # [what a job does, how many changes it still makes]
        if cut and cut[0] == self.s.get("mode") and method != "GET" and not path.endswith("/search"):
            if cut[1] == 0:
                self.s["cut"] = None
                raise Cut()
            cut[1] -= 1
        for start, reply in self.answers.items():
            if (method + " " + path).startswith(start):
                return tuple(reply)
        name = path.rsplit("/", 1)[-1]
        show = lambda i: {"id": i, "status": self.keys[i][1], "username": self.keys[i][2]}
        if "/secrets/" in path:
            if not (bearer == WORKER or (bearer == ACCOUNT and method == "PATCH" and name == "advisor-model-next")):
                return 403, {}
            if method == "PATCH":
                self.secrets[name]["metadata"]["annotations"].update(body["metadata"]["annotations"])
                self.secrets[name]["data"].update(body.get("data") or {})
            return 200, self.secrets[name]
        if path in ("/maas-api/v1/models", "/v1/chat/completions"):
            if not [1 for k in self.keys.values() if k[0] == bearer and k[1] == "active"]:
                return 401, {"error": "refused " + bearer}   # a server that repeats the key
            if body and body.get("tools"):
                return 200, {"choices": [{"message": {"content": None, "tool_calls": [{"function": {"name": "add", "arguments": "{\"a\": 2, \"b\": 3}"}}]}}]}
            return 200, {"data": [{"id": "dust-main"}]} if name == "models" else {"choices": [{"message": {"role": "assistant", "content": "OK."}}]}
        if bearer != ACCOUNT:
            return 401, {"error": "refused " + bearer}
        if path == "/maas-api/v1/api-keys":
            i = "id-%d" % (len(self.keys) + 1)
            self.keys[i] = ["sk-oai-SECRET-number-%d" % (len(self.keys) + 1), "active", OWNER]
            return 201, {"key": self.keys[i][0], "id": i, "expiresAt": later(30).replace("Z", ".123456789Z")}
        if name == "search":
            at, n = (body.get("pagination") or {}).get("offset", 0), 2   # small pages
            return 200, {"object": "list", "data": [show(i) for i in self.active()[at:at + n]], "has_more": len(self.active()) > at + n}
        if name not in self.keys:
            return 404, {}
        if method == "DELETE":
            self.keys[name][1] = "revoked"
        return 200, show(name)

    def run(self, mode, key_id="", bearer=None, models="dust-main dust-second"):
        """One Job. Its exit code and what it printed."""
        spec = importlib.util.spec_from_file_location("model_key", CODE)
        m = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(m)
        out = []
        m.ENV, m.WAIT_S, m.print = {"MODE": mode, "ID": key_id, "MODELS": models}, 0, lambda text, **_: out.append(text + "\n")
        m.token = lambda: bearer or (ACCOUNT if mode in ("make", "drop", "state", "list") else WORKER)
        m.call = lambda base, method, path, bearer, body=None, *_, **__: self.answer(method, path, body, bearer)
        self.s["mode"] = mode
        try:
            code = m.main()
        except Cut:
            code = 1
        return code, "".join(out)


def oc(w, args, stdin):
    """What scripts/model-key.sh asks. Returns the exit code and the output."""
    a = " ".join(args)
    ns = args[args.index("-n") + 1] if "-n" in args else ""
    if a.startswith("get secret " + " ".join(NAMES) + " -n dust-app -o jsonpath=") and ".data" not in a:
        return 0, "".join("|".join([n] + [w.note(n, x) for x in ("id", "tested", "pending")]) + "\n" for n in NAMES)
    if a.startswith("get configmap dust-models"):
        return 0, "dust-main"
    if a.startswith("get job model-key"):
        state, _, owner = w.s["jobs"].get(ns, ["", "", ""])
        return 0, "" if ns not in w.s["jobs"] else ("there|%s| %s " % (owner, state) if "managed-by" in a else "there %s " % state)
    if a.startswith("delete job model-key"):
        del w.s["jobs"][ns]
        return 0, ""
    if a.startswith("create job model-key"):
        return 0, json.dumps({"kind": "Job", "metadata": {"namespace": ns}, "spec": {"template": {"spec": {"containers": [{"name": "model-key"}]}}}})
    if a.startswith("create -f"):
        job = json.loads(stdin)
        env = {e["name"]: e["value"] for e in job["spec"]["template"]["spec"]["containers"][0]["env"]}
        ns, mode = job["metadata"]["namespace"], env["MODE"]
        assert ns not in w.s["jobs"], "two Jobs with one name"
        assert (ns == "dust-model") == (mode in ("make", "drop", "state", "list")), "the wrong account"
        if w.s.get("no_job") == mode:   # the script ends here, as if it was killed
            w.s["no_job"] = None
            return 1, ""
        w.s["did"].append((mode + " " + env["ID"]).strip())
        code, out = w.run(mode, env["ID"], models=env["MODELS"])
        w.s["jobs"][ns] = ["Failed" if code else "Complete", out, job["metadata"].get("labels", {}).get("app.kubernetes.io/managed-by", "")]
        return 0, ""
    if a.startswith("logs job/model-key"):
        if w.s.get("no_log"):
            return 1, ""
        return 0, w.s["jobs"][ns][1]
    if a.startswith("get deployment advisor"):
        return 0, "deployment/advisor" if w.s["backend"] is not None else ""
    if a.startswith("exec deployment/advisor -n dust-app -c advisor -- timeout 35 bash -c ") and "GET /models " in a:
        w.s["did"].append("ask")
        says = w.s.get("says")
        if says is None:   # as the backend does: a call with the key it started with
            key = w.keys.get(w.s["backend"], [""])[0]
            says = "HTTP/1.1 200 OK\r\nDate: x\r\n\r\nfirst: %s\nsecond: not_configured\n" % ({200: "ok", 401: "key_refused"}.get(w.answer("POST", "/v1/chat/completions", {}, key)[0], "server_error") if key else "not_configured")
        return (0, says) if says else (1, "")
    if a.startswith("rollout restart"):
        w.s["did"].append("restart")
        w.s["backend"] = w.note("advisor-model", "id")
        return 0, ""
    if a.startswith("rollout status"):
        return (1 if w.s["backend"] in w.s["bad"] else 0), ""
    raise AssertionError("not expected: oc " + a)


if __name__ == "__main__":
    file = os.environ["WORLD"]
    given = sys.stdin.read() if "-f" in sys.argv else ""   # first: the programs of one pipe run at the same time
    with open(file) as f:
        before = f.read()
    world = World(json.loads(before))
    code, out = oc(world, sys.argv[1:], given)
    after = json.dumps(world.s)
    if after != before:
        with open(file + ".new", "w") as f:
            f.write(after)
        os.replace(file + ".new", file)
    sys.stdout.write(out)
    sys.exit(code)
