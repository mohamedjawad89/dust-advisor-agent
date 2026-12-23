"""Offline tests of install.sh, the bootstrap chart and the step scripts."""
import base64, datetime, hashlib, http.server, importlib.util, json, os, re, shutil, socket, ssl, subprocess, sys, tempfile, threading, unittest
from concurrent.futures import ThreadPoolExecutor

import yaml

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
sys.path[:0] = [os.path.join(ROOT, "scripts/test/model-kit"), os.path.join(ROOT, "scripts/test")]
from fake_endpoint import make_certificate  # noqa: E402
from key_world import ACCOUNT, NAMES, OWNER, World, later  # noqa: E402
KEY, KEY2 = "sk-test-main-7f3a91", "sk-test-second-c04e"
COMMIT = "0123456789abcdef0123456789abcdef01234567"

# Writes one line for each call: program, arguments, environment, standard input. Answers from the file state.json:
# a list of [regular expression for the arguments, exit code, output].
FAKE = r'''#!%s -SE
import json, os, re, sys
PLATFORM_USERS = ["system:admin", "system:kube-controller-manager", "system:serviceaccount:openshift-controller-manager:x", "system:serviceaccount:kube-system:y",
                  "system:serviceaccount:openshift:z", "system:node:worker-1", "admin-person", "installer-person", "system:serviceaccount:elsewhere:bound-admin"]
PLATFORM_GROUPS = ["system:masters", "system:cluster-admins", "platform-admins", "system:serviceaccounts:openshift-infra", "system:nodes"]
here = os.path.dirname(os.path.abspath(__file__))
name, args = os.path.basename(__file__), " ".join(sys.argv[1:])
stdin = sys.stdin.read() if re.search(r"(^| )-f -( |$)", args) or name == "ensure" else ""
with open(here + "/calls", "a") as f:
    f.write(json.dumps({"name": name, "args": args, "env": dict(os.environ), "stdin": stdin}) + "\n")
for pattern, code, out in json.load(open(here + "/state.json")):
    if re.search(pattern, name + " " + args):
        out = out.replace("@stdin", stdin)
        if out.startswith("@who"):   # who holds each right: the cluster itself and its admins, and [pattern for "verb resource name", users, groups], ...
            rules, lines = json.loads(out[4:] or "[]"), []
            for q in json.loads(stdin)["items"]:
                what = " ".join(w for w in (q["verb"], q["resource"], q["resourceName"]) if w)
                users = PLATFORM_USERS + [u for p, us, gs in rules if re.search(p, what) for u in us]
                groups = PLATFORM_GROUPS + [g for p, us, gs in rules if re.search(p, what) for g in gs]
                lines.append(json.dumps({"apiVersion": "authorization.openshift.io/v1", "kind": "ResourceAccessReviewResponse", "namespace": "dust-app", "users": users, "groups": groups, "evalutionError": ""}, indent=1) + "\n")
            out = "".join(lines)
        if out == "@unsure":
            out = json.dumps({"kind": "ResourceAccessReviewResponse", "users": None, "evalutionError": "a rule cannot be read"}) * len(json.loads(stdin)["items"])
        if "@run" in out or "@commit" in out:   # the run and the commit that the last sync was started with
            with open(here + "/calls") as f:
                sync = [json.loads(a[a.index("{"):])["operation"] for a in (json.loads(l)["args"] for l in f) if a.startswith("patch application")]
            out = out.replace("@run", sync[-1]["info"][0]["value"] if sync else "").replace("@commit", sync[-1]["sync"]["revision"] if sync else "")
        (sys.stderr if code else sys.stdout).write(out)
        sys.exit(code)
''' % sys.executable

SERVERS = ["get endpointslices", 0, json.dumps({"items": [{"ports": [{"name": "https", "port": 6443}], "endpoints": [{"addresses": ["192.0.2.12"]}, {"addresses": ["192.0.2.11"]}]}]})]
RANGES = ["192.0.2.11/32", "192.0.2.12/32"]
ADMINS = ["get clusterrolebindings", 0, "User//admin-person\nGroup//platform-admins\nServiceAccount/elsewhere/bound-admin\n"]

READY = [
    ["^oc auth can-i", 0, "yes\n"],
    ["^git ls-remote", 0, COMMIT + "\trefs/heads/main\n"],
    ["ingresses.config.openshift.io", 0, "apps.example.test"],
    ["get argocd openshift-gitops", 0, "4Gi"],
    ["get application", 0, "seen|Succeeded|@run|@commit|@run|@commit\noperation:\nmessage:"],
    ["get crd applications", 0, "crd/applications"],
    ["get route", 0, "gitops.example.test"],
    ["get job install-.*succeeded", 0, "@run/1//"],
]


def app(phase="Succeeded", op="", run="@run", commit="@commit", message="", settings=None):
    return ["get application dust ", 0, "|".join(("seen", phase, run, commit) + (settings or (run, commit))) + "\noperation:%s\nmessage:%s" % (op, message)]


class Installer(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir)
        for name in ("oc", "git", "sleep"):
            self.write(name, FAKE)
            os.chmod(os.path.join(self.dir, name), 0o755)
        self.settings = {"REPO_URL": "https://git.example.com/dust.git", "PROVIDER_ENDPOINT": "https://model.example.com/v1",
                         "PROVIDER_KEY": KEY, "PROVIDER_MODEL": "granite-a"}

    def write(self, name, text, mode=0o600):
        path = os.path.join(self.dir, name)
        with open(path, "w") as f:
            f.write(text)
        os.chmod(path, mode)
        return path

    def run_it(self, *args, state=(), text=None, mode=0o600, bash=(), env=None):
        """Runs install.sh and checks every time that no key is anywhere it must not be."""
        self.write("state.json", json.dumps(list(state) + READY))
        self.write("calls", "")
        text = "".join("%s=%s\n" % kv for kv in self.settings.items()) if text is None else text
        settings = self.write("settings", text, mode)
        full = {"PATH": self.dir + ":/usr/bin:/bin", "HOME": self.dir, "INSTALL_ENV": settings, "WATCH_S": "0", "WATCH_LIMIT_S": "120", **(env or {})}
        r = subprocess.run(["bash", *bash, os.path.join(ROOT, "install.sh"), *args], env=full, stdin=subprocess.DEVNULL,
                           stdout=subprocess.PIPE, stderr=subprocess.STDOUT, universal_newlines=True, timeout=120)
        with open(os.path.join(self.dir, "calls")) as f:
            self.calls = [json.loads(line) for line in f]
        for key in (KEY, KEY2):
            # the message must not hold the key either
            self.assertFalse(key in r.stdout, "a key is in the output")
            self.assertFalse(any(key in c["args"] for c in self.calls), "a key is in an argument")
            self.assertFalse(any(key in v for c in self.calls for v in c["env"].values()), "a key is in the environment of a program")
            elsewhere = [c["args"] for c in self.calls if key in c["stdin"] and '"kind":"Secret"' not in c["stdin"]]
            self.assertEqual([], elsewhere, "a key is written to something that is not its Secret")
        if self.called("create configmap install-lock") and not any(re.search("create configmap", p[0]) for p in state):
            self.assertTrue(self.called("delete configmap install-lock"), "the lock stays behind")
        return r

    def called(self, pattern):
        return [c["args"] for c in self.calls if re.search(pattern, c["args"])]

    def at(self, address):
        return hashlib.sha256(address.encode()).hexdigest()[:10]

    def secrets(self):
        return [json.loads(c["stdin"]) for c in self.calls if '"kind":"Secret"' in c["stdin"]]

    def applications(self):
        return [yaml.safe_load(c["stdin"]) for c in self.calls if "kind: Application" in c["stdin"]]

    def test_a_full_install(self):
        r = self.run_it()
        self.assertEqual(0, r.returncode, r.stdout)
        secret, = self.secrets()
        self.assertEqual(("maas-upstream-main-" + self.at("model.example.com:443/v1/chat/completions"), "models-as-a-service", {"api-key": KEY}),
                         (secret["metadata"]["name"], secret["metadata"]["namespace"], secret["stringData"]))
        self.assertEqual({"inference.llm-d.ai/ipp-managed": "true", "app.kubernetes.io/managed-by": "dust-install"}, secret["metadata"]["labels"])
        self.assertTrue(all("--server-side" in c["args"] for c in self.calls if '"kind":"Secret"' in c["stdin"]),
                        "else oc keeps a second copy of the key in a note on the Secret")
        self.assertFalse(self.called("force-conflicts"))
        app, second = self.applications()
        self.assertEqual(("dust-gateway", "gateway"), (second["metadata"]["name"], second["spec"]["source"]["helm"]["valuesObject"]["part"]))
        self.assertTrue(self.called("delete clusterrolebinding dust-installer-gateway"))
        self.assertEqual(COMMIT, app["spec"]["source"]["targetRevision"])
        values = app["spec"]["source"]["helm"]["valuesObject"]
        self.assertEqual("base", values["part"])
        self.assertEqual((COMMIT, "model.example.com", "443", "/v1/chat/completions", "granite-a"),
                         tuple(values["env"][k] for k in ("REPO_COMMIT", "MAIN_HOST", "MAIN_PORT", "MAIN_PATH", "MAIN_MODEL")))
        self.assertNotIn("SECOND_HOST", values["env"])
        self.assertNotIn("automated", app["spec"].get("syncPolicy", {}))
        self.assertTrue(self.called("delete clusterrolebinding dust-installer-base"))
        self.assertIn("Installed.", r.stdout)

    def test_the_language_of_the_computer_changes_nothing(self):
        for language in ("en_US.UTF-8", "de_DE.UTF-8", "C.UTF-8"):
            r = self.run_it(env={"LANG": language, "LC_ALL": language})
            self.assertEqual(0, r.returncode, r.stdout)
            r = self.run_it(env={"LC_ALL": language}, text="REPO_URL=https://git.example.com/x.git\nPROVIDER_KEY=" + "k\u00e9y\n")
            self.assertIn("not allowed", r.stdout)

    def test_two_models(self):
        self.settings.update(PROVIDER_FALLBACK_ENDPOINT="https://second.example.com:8443/api/v1/", PROVIDER_FALLBACK_KEY='"%s"' % KEY2,
                             PROVIDER_FALLBACK_MODEL="granite-b")
        self.assertEqual(0, self.run_it().returncode)
        self.assertEqual([KEY, KEY2], [s["stringData"]["api-key"] for s in self.secrets()])
        env = self.applications()[0]["spec"]["source"]["helm"]["valuesObject"]["env"]
        self.assertEqual(("second.example.com", "8443", "/api/v1/chat/completions"), (env["SECOND_HOST"], env["SECOND_PORT"], env["SECOND_PATH"]))

    def test_keys_stay_hidden_when_bash_traces_or_exports(self):
        for bash, env in ((("-x",), {}), (("-xv",), {}), (("-a",), {}), ((), {"SHELLOPTS": "allexport:xtrace"}),
                          ((), {"PROVIDER_KEY": "from-the-shell"})):
            r = self.run_it(bash=bash, env=env)
            self.assertEqual(0, r.returncode, r.stdout)
            self.assertEqual(KEY, self.secrets()[0]["stringData"]["api-key"], "only the file counts")

    def test_keys_stay_hidden_when_the_cluster_refuses(self):
        r = self.run_it(state=[["apply --server-side", 1, "invalid object: @stdin"]])
        self.assertEqual(1, r.returncode)
        self.assertIn("could not write Secret maas-upstream-main", r.stdout)
        self.assertEqual([], self.applications())

    def test_settings_that_are_refused(self):
        good = "REPO_URL=https://git.example.com/dust.git\n"
        for text, message in (
                (good + "PROVIDER_KEY %s\n" % KEY, "line 2 is not NAME=value"),
                (good + "PROVIDER_KEYS=%s\n" % KEY, "line 2: unknown setting"),
                (good + "PROVIDER_KEY=%s\n" % KEY, "belong together"),
                (good + "PROVIDER_MODEL=m\nPROVIDER_ENDPOINT=https://a.example/v1\n", "belong together"),       # the key was taken out
                (good + "PROVIDER_MODEL=m\nPROVIDER_KEY=%s\nPROVIDER_ENDPOINT=https://a.example/v1\nPROVIDER_FALLBACK_MODEL=m\n"
                        "PROVIDER_FALLBACK_ENDPOINT=https://b.example/v1\n" % KEY, "belong together"),
                (good + "PROVIDER_ENDPOINT=https://a.example/v1\nPROVIDER_MODEL=m\nPROVIDER_KEY=%s x\n" % KEY, "has a space"),
                (good + "PROVIDER_KEY='%s\"x'\n" % KEY, "not allowed"),
                (good + "PROVIDER_KEY=$(touch %s/ran)%s\nPROVIDER_MODEL=m\nPROVIDER_ENDPOINT=http://a.example\n" % (self.dir, KEY), "has a space"),
                (good + "PROVIDER_MODEL=m\nPROVIDER_KEY=%s\nPROVIDER_ENDPOINT=http://a.example/v1\n" % KEY, "must look like https"),
                (good + "PROVIDER_MODEL=m\nPROVIDER_KEY=%s\nPROVIDER_ENDPOINT=https://a.example/v1\nPROVIDER_FALLBACK_MODEL=m\n"
                        "PROVIDER_FALLBACK_KEY=%s\nPROVIDER_FALLBACK_ENDPOINT=a.example/v1\n" % (KEY, KEY2), "PROVIDER_FALLBACK_ENDPOINT must look"),
                (good + "PROVIDER_MODEL=m\nPROVIDER_KEY=%s\nPROVIDER_ENDPOINT=https://me:%s@a.example/v1\n" % (KEY, KEY), "must look like https"),
                ("REPO_URL=https://me:%s@git.example.com/dust.git\n" % KEY, "REPO_URL must be"),
                ("REPO_URL=<your repository>\n", "not filled in")):
            r = self.run_it(text=text)
            self.assertEqual(1, r.returncode, message)
            self.assertIn(message, r.stdout)
            self.assertEqual([], self.calls, "something was asked or written before the settings were checked")
        self.assertFalse(os.path.exists(os.path.join(self.dir, "ran")), "the settings file was run")

    def test_a_file_that_others_can_read_is_refused(self):
        for mode in (0o644, 0o640, 0o660, 0o604):
            r = self.run_it(mode=mode)
            self.assertEqual((1, []), (r.returncode, self.calls))
            self.assertIn("can be read by others", r.stdout)

    def test_without_a_model_the_install_goes_on(self):
        with open(os.path.join(ROOT, "install.env.example")) as f:
            r = self.run_it(text=f.read())
        self.assertEqual(0, r.returncode, r.stdout)
        self.assertIn("WARN: PROVIDER_* is not filled in", r.stdout)
        self.assertEqual([], self.secrets())

    def test_a_copy_of_the_example_with_only_the_first_key(self):
        with open(os.path.join(ROOT, "install.env.example")) as f:
            text = re.sub("(?m)^(PROVIDER_KEY.)$", lambda m: m[1] + KEY, f.read())
        r = self.run_it(text=text)
        self.assertIn("belong together", r.stdout, "a key alone goes nowhere: the example has no address")
        self.assertEqual((1, []), (r.returncode, self.calls))
        r = self.run_it(text=re.sub("(?m)^(PROVIDER_ENDPOINT.)$", r"\1https://real.example.net/v1", text))
        self.assertEqual(0, r.returncode, r.stdout)
        self.assertEqual(1, len(self.secrets()), "the second model has a name but no key and no address: it is left out")
        values = json.dumps(self.applications())
        self.assertIn("qwen38-27b", values)
        self.assertNotIn("qwen3-14b", values)

    def test_a_model_name_that_holds_a_key_or_an_address(self):
        two = dict(self.settings, PROVIDER_ENDPOINT="https://one.example.net/v1", PROVIDER_FALLBACK_ENDPOINT="https://two.example.net/v1", PROVIDER_FALLBACK_KEY=KEY2)
        for name in ("PROVIDER_MODEL", "PROVIDER_FALLBACK_MODEL"):
            for bad in (KEY, KEY2, "x/" + KEY2.upper(), "one.example.net", "TWO.example.net/m", "https://three.example.net/v1"):
                self.settings = dict(two, **dict({"PROVIDER_MODEL": "a", "PROVIDER_FALLBACK_MODEL": "b"}, **{name: bad}))
                r = self.run_it()
                self.assertEqual((1, []), (r.returncode, self.calls), "nothing is asked or written")
                self.assertIn(name + " holds a key or an address", r.stdout)
                self.assertNotIn(bad, r.stdout)

    def test_which_commit(self):
        other = "f" * 40
        for revision, refs, want in (
                (other, "", other),
                ("v1", "%s\trefs/tags/v1\n%s\trefs/tags/v1^{}\n" % (COMMIT, other), other),   # a signed tag: the commit, not the tag
                ("main", "%s\trefs/heads/main\n%s\trefs/tags/main\n" % (COMMIT, other), "is a branch and a tag"),
                ("gone", "", "has no branch or tag gone"),
                ("--upload-pack=x", "", "is not a branch, tag or commit")):
            self.settings["REPO_REVISION"] = revision
            r = self.run_it(state=[["^git ls-remote", 0, refs]])
            if re.match("^[0-9a-f]{40}$", want):
                self.assertEqual(want, self.applications()[0]["spec"]["source"]["targetRevision"])
            else:
                self.assertEqual((1, []), (r.returncode, self.applications()))
                self.assertIn(want, r.stdout)

    def test_a_failed_step_is_named_and_the_admin_right_goes(self):
        r = self.run_it(state=[app("Failed", message="one or more hooks failed"), ["get job install-operators .*succeeded", 0, "@run//1/"],
                               ["logs job/install-operators", 0, "FAILED: rhods-operator\n"]])
        self.assertEqual(1, r.returncode)
        self.assertIn("step operators, last lines:\nFAILED: rhods-operator", r.stdout)
        self.assertTrue(self.called("delete clusterrolebinding dust-installer-base"))

    def test_only_the_result_of_this_run_counts(self):
        for state, message in (
                (["get application dust .*operationState", 1, "forbidden"], "cannot read application dust"),
                (app(run="earlier"), "belongs to another run"),
                (app("Failed", run="earlier"), "belongs to another run"),
                (app(commit="f" * 40), "installed from commit " + "f" * 40),
                (app(settings=("later", "@commit")), "settings of dust were changed"),
                (app(settings=("@run", "f" * 40)), "settings of dust were changed"),
                (["get application dust ", 0, "seen|Succeeded|@run|@commit|@run|@commit"], "cannot read application dust")):
            r = self.run_it(state=[state])
            self.assertEqual(1, r.returncode, message)
            self.assertIn(message, r.stdout)
            self.assertNotIn("Installed.", r.stdout)

    def test_the_cluster_stops_answering_or_never_finishes(self):
        # readable before the start, then not: the fake answers by what has been called
        script = self.write("oc", FAKE.replace("for pattern, code", 'if name == "oc" and re.search("get application dust ", args) and "patch application" in open(here + "/calls").read():\n    print(os.environ["AFTER"] or "", end=""); sys.exit(0 if os.environ["AFTER"] else 1)\nfor pattern, code'), 0o755)
        self.assertTrue(os.path.exists(script))
        for after, limit, message in (("", "120", "cannot be read, or belongs"), ("seen|Running||||\noperation:{}\nmessage:", "2", "is not finished after")):
            r = self.run_it(env={"AFTER": after, "WATCH_LIMIT_S": limit})
            self.assertEqual(1, r.returncode)
            self.assertIn(message, r.stdout)
            self.assertIn("To remove: oc delete clusterrolebinding dust-installer-base", r.stdout)
            self.assertFalse(self.called("delete clusterrolebinding"), "the work may still need it; install-guard takes it away")

    def test_nothing_is_written_while_another_run_is_at_work(self):
        for state, message in ((app("Running"), "still being installed"), (app(op='{"sync":{"info":"a|b"}}'), "still being installed"), (app("", op="{}"), "still being installed"),
                               (app("Terminating"), "still being installed"), (app("SomethingNew"), "still being installed"),
                               (["create configmap install-lock", 1, "exists"], "another install.sh is at work"),
                               (["get jobs .*dust-install/again", 0, "1"], "a single step is still running"),
                               (["get jobs .*dust-install/again", 1, "forbidden"], "cannot read the Jobs"),
                               (["get crd", 1, "timeout"], "cannot read the cluster")):
            for args in ((), ("--step", "secrets"), ("--step", "rhoai")):
                r = self.run_it(*args, state=[state])
                self.assertEqual((1, [], []), (r.returncode, self.secrets(), self.applications()), message)
                self.assertIn(message, r.stdout)
                self.assertFalse(self.called("clusterrolebinding|patch"))

    def test_an_admin_right_that_stays_is_reported(self):
        for state in (["delete clusterrolebinding", 1, "forbidden"], ["get clusterrolebinding", 0, "still/there"], ["get clusterrolebinding", 1, "timeout"]):
            r = self.run_it(state=[state])
            self.assertEqual(1, r.returncode)
            self.assertIn("Run: oc delete clusterrolebinding dust-installer-base", r.stdout)

    def test_a_warning_of_a_step_means_not_complete(self):
        for state in (["logs job/install-rhoai", 0, "x\nWARN: OpenShift AI is not complete\n  run again: ./install.sh --step rhoai\n"],
                      ["logs job/install-rhoai", 1, "gone"]):
            r = self.run_it(state=[state])
            self.assertEqual(1, r.returncode)
            self.assertIn("not complete: rhoai", r.stdout)

    def test_a_secret_of_somebody_else_is_left_alone(self):
        r = self.run_it(state=[["get secret maas-upstream-main", 0, "there "]])
        self.assertEqual((1, []), (r.returncode, self.secrets()))
        self.assertIn("was not made by this installer", r.stdout)
        self.assertEqual(0, self.run_it(state=[["get secret maas-upstream-main", 0, "there dust-install"]]).returncode)

    SPEC = {"serviceAccountName": "installer", "containers": [{"name": "step"}]}

    def again(self, end="1/", job="run1|" + COMMIT, state=()):
        return self.run_it("--step", "rhoai", state=[*state, ["get job again-rhoai", 0, end], app(run="run1", commit=COMMIT),
                           ["get job install-rhoai .*annotations", 0, "base|%s|3600" % job],
                           ["get job install-rhoai .*spec.template.spec", 0, json.dumps(self.SPEC)], ["get cronjob install-guard", 0, ""]])

    def test_one_step_again(self):
        for end, code in (("1/", 0), ("/1", 1)):
            r = self.again(end)
            self.assertEqual(code, r.returncode, r.stdout)
            job, = [json.loads(c["stdin"]) for c in self.calls if c["args"].startswith("create -f")]
            self.assertEqual((self.SPEC, 3600), (job["spec"]["template"]["spec"], job["spec"]["activeDeadlineSeconds"]))
            order = [c for c in self.called("clusterrolebinding|create -f") if not c.startswith("get")]
            self.assertEqual(["delete", "create", "create", "delete"], [c.split()[0] for c in order])
            self.assertEqual([], self.secrets())

    def test_a_step_that_must_not_run_again(self):
        for kw, message in ((dict(job="run0|" + COMMIT), "not from the last install"), (dict(job="run1|" + "f" * 40), "not from the last install"),
                            (dict(job="|"), "not from the last install"), (dict(state=[app(run="", commit="")]), "not from the last install"),
                            (dict(state=[["get cronjob", 1, "not found"]]), "install-guard is missing"), (dict(state=[["get cronjob", 0, "true"]]), "install-guard is missing")):
            r = self.again(**kw)
            self.assertEqual(1, r.returncode, message)
            self.assertIn(message, r.stdout)
            self.assertFalse(self.called("create clusterrolebinding|create -f"))

    def test_a_step_whose_end_is_not_known(self):
        r = self.again(state=[["get job again-rhoai", 1, "timeout"]])
        self.assertEqual(1, r.returncode)
        self.assertIn("cannot tell how step rhoai ended", r.stdout)
        self.assertIn("To remove: oc delete clusterrolebinding dust-installer-again", r.stdout)

    def test_a_key_goes_only_to_its_own_address(self):
        """The Secret carries the address, so a new address or a run that fails later never puts a key where the old address uses it."""
        self.settings.update(PROVIDER_FALLBACK_ENDPOINT="https://second.example.com/v1", PROVIDER_FALLBACK_KEY=KEY2, PROVIDER_FALLBACK_MODEL="granite-b")
        names = []
        for change in ({}, {"PROVIDER_FALLBACK_ENDPOINT": "https://third.example.com/v1"}, {"PROVIDER_FALLBACK_ENDPOINT": "https://second.example.com:444/v1"}, {"PROVIDER_FALLBACK_ENDPOINT": "https://second.example.com/v2"}):
            self.settings.update(change)
            self.assertEqual(0, self.run_it().returncode)
            names.append([s["metadata"]["name"] for s in self.secrets()])
            env = self.applications()[0]["spec"]["source"]["helm"]["valuesObject"]["env"]
            self.assertEqual(names[-1], ["maas-upstream-main-" + env["MAIN_ID"], "maas-upstream-second-" + env["SECOND_ID"]])
        self.assertEqual(1, len({n[0] for n in names}))
        self.assertEqual(4, len({n[1] for n in names}))

    TWO = dict(PROVIDER_FALLBACK_ENDPOINT="https://second.example.com:8443/api/v1", PROVIDER_FALLBACK_KEY=KEY2, PROVIDER_FALLBACK_MODEL="granite-b")
    BOUND = {"main": ("model.example.com", "443", "/v1/chat/completions"), "second": ("second.example.com", "8443", "/api/v1/chat/completions")}

    def bound(self, *names, provider=None, model=None):
        """The gateway as this installer leaves it, for the models named here. provider and model: other fields for the last one."""
        providers, models = [], []
        for n in names:
            host, port, path = self.BOUND[n]
            i = self.at("%s:%s%s" % (host, port, path))
            p = {"name": "dust-%s-%s" % (n, i), "owner": "dust-install", "endpoint": host, "secret": "maas-upstream-%s-%s" % (n, i)}
            m = {"name": "dust-" + n, "owner": "dust-install", "port": port, "refs": "%s=%s," % (p["name"], path)}
            if n == names[-1]:
                p.update(provider or {})
                m.update(model or {})
            providers.append("ExternalProvider|" + "|".join(p.values()) + "\n")
            models.append("ExternalModel|" + "|".join(m.values()) + "\n")
        return [["get crd external", 0, "crd/x"], ["get externalproviders", 0, "".join(providers)], ["get externalmodels", 0, "".join(models)]]

    def no_key(self, r, message):
        self.assertEqual((1, []), (r.returncode, self.secrets()), r.stdout)
        self.assertIn(message, r.stdout)
        self.assertEqual([], self.applications())

    def test_changed_address_full_one(self):
        self.changed_in_the_cluster((), ("main",))

    def test_changed_address_full_two(self):
        self.changed_in_the_cluster((), ("main", "second"))

    def test_changed_address_keys_one(self):
        self.changed_in_the_cluster(("--step", "secrets"), ("main",))

    def test_changed_address_keys_two(self):
        self.changed_in_the_cluster(("--step", "secrets"), ("main", "second"))

    def changed_in_the_cluster(self, args, names):
        """The names are right, but what they stand for is not. Also a full install must not write the key then."""
        foreign = "ExternalProvider|theirs|somebody|other.example.com|maas-upstream-%s-%s\n"
        self.settings.update(self.TWO if "second" in names else {})
        r = self.run_it(*args, state=self.bound(*names))
        self.assertEqual((0, len(names)), (r.returncode, len(self.secrets())), r.stdout)
        for change in (dict(provider={"endpoint": "other.example.com"}), dict(provider={"secret": "maas-upstream-other"}), dict(provider={"owner": ""}), dict(provider={"name": "theirs"}),
                       dict(model={"port": "444"}), dict(model={"port": ""}), dict(model={"owner": "somebody"}), dict(model={"name": "theirs"})):
            self.no_key(self.run_it(*args, state=self.bound(*names, **change)), "No key is written")
        right = self.bound(*names)
        ref = right[2][2].splitlines()[-1].split("|")[-1]
        for refs in (ref.replace("/chat", "/other"), ref + "more=/v1,", "more=/v1," + ref):
            self.no_key(self.run_it(*args, state=self.bound(*names, model={"refs": refs})), "No key is written")
        i = right[1][2].splitlines()[-1].split("-")[-1]
        self.no_key(self.run_it(*args, state=[right[0], [right[1][0], 0, right[1][2] + foreign % (names[-1], i)], right[2]]), "ExternalProvider theirs does not fit")
        for what in ("get crd externalproviders", "get crd externalmodels", "get externalproviders", "get externalmodels"):
            self.no_key(self.run_it(*args, state=[[what, 1, "forbidden"]] + right), "cannot read the")

    def test_a_new_address_needs_a_full_install(self):
        old = [["get crd external", 0, "crd/x"], ["get externalproviders", 0, "ExternalProvider|dust-main-0123456789|dust-install|old.example.com|maas-upstream-main-0123456789\n"],
               ["get externalmodels", 0, "ExternalModel|dust-main|dust-install|443|dust-main-0123456789=/v1/chat/completions,\n"]]
        r = self.run_it(state=old)
        self.assertEqual((0, 1), (r.returncode, len(self.secrets())), r.stdout)
        self.no_key(self.run_it("--step", "secrets", state=old), "is not the one in the cluster")
        self.no_key(self.run_it("--step", "secrets", state=self.bound("main", "second")), "is not the one in the cluster")
        there = self.bound("main")
        self.no_key(self.run_it("--step", "secrets", state=[there[0], ["get externalproviders", 0, ""], there[2]]), "is not the one in the cluster")
        self.settings.update(self.TWO)
        self.no_key(self.run_it("--step", "secrets", state=there), "is not the one in the cluster")

    @unittest.skipUnless(shutil.which("oc"), "needs oc")
    def test_what_oc_makes_of_the_question(self):
        """The real oc on the objects of model-objects.py: its answer is what own_addresses compares.
        Without a cluster oc takes a list apart, so here the list is one level deeper."""
        self.settings.update(self.TWO)
        self.run_it(state=self.bound("main", "second"))
        env = {"%s_%s" % (n.upper(), k): v for n, at in self.BOUND.items() for k, v in zip(("HOST", "PORT", "PATH", "MODEL", "ID"), at + ("m", self.at("%s:%s%s" % at)))}
        made = json.loads(subprocess.run([sys.executable, os.path.join(ROOT, "scripts/model-objects.py")], env=env, stdout=subprocess.PIPE, check=True).stdout)["items"]
        for kind, want in zip(("ExternalProvider", "ExternalModel"), [s[2] for s in self.bound("main", "second")[1:]]):
            question, = {c.split("-o jsonpath=")[1] for c in self.called("get %ss.*jsonpath" % kind.lower())}
            file = self.write("list.json", json.dumps({"apiVersion": "example.com/v1", "kind": "Any", "metadata": {"name": "x"}, "spec": {"items": [d for d in made if d["kind"] == kind]}}))
            r = subprocess.run([shutil.which("oc"), "label", "--local", "-f", file, "x=y", "-o", "jsonpath=" + question.replace("{range .items[*]}", "{range .spec.items[*]}")], env={"PATH": "/usr/bin:/bin", "HOME": self.dir, "KUBECONFIG": self.dir + "/nowhere"},
                               stdout=subprocess.PIPE, stderr=subprocess.STDOUT, universal_newlines=True)
            self.assertEqual(want, r.stdout)

    def test_step_secrets_writes_the_key_again(self):
        r = self.run_it("--step", "secrets")
        self.assertEqual((0, 1, []), (r.returncode, len(self.secrets()), self.applications()), r.stdout)

    def test_step_model_key_needs_no_admin_right(self):
        r = self.run_it("--step", "model-key", state=[["get configmap dust-models", 0, ""]])
        self.assertEqual((0, [], []), (r.returncode, self.secrets(), self.applications()), r.stdout)
        self.assertIn("there is no key to make", r.stdout)
        self.assertFalse(self.called("clusterrolebinding|create -f"))
        self.assertEqual(1, self.run_it("--step", "model-key", state=[["get configmap dust-models", 1, "not found"]]).returncode)


class Chart(unittest.TestCase):
    def render(self, part):
        out = subprocess.run(["helm", "template", "dust", "gitops/bootstrap", "--set", "part=" + part, "--set-string", "env.RUN=run1,env.REPO_URL=https://git.example.com/a.git,env.REPO_COMMIT=" + COMMIT],
                             cwd=ROOT, stdout=subprocess.PIPE, check=True).stdout
        return [d for d in yaml.safe_load_all(out) if d]

    def test_steps_and_rights(self):
        with open(os.path.join(ROOT, "scripts/install-step.sh")) as f:
            script = f.read()
        listed = re.search(r"^# Steps, in order: ([a-z| -]*)", script, re.M)[1].replace("|", "").split()
        with open(os.path.join(ROOT, "gitops/bootstrap/values.yaml")) as f:
            steps = yaml.safe_load(f)["steps"]
        self.assertEqual(listed, [s["name"] for s in steps])
        self.assertEqual(listed, re.findall(r"^([a-z-]+)\)$", script, re.M))
        for part in ("base", "gateway"):
            docs = self.render(part)
            jobs = {d["metadata"]["name"]: d for d in docs if d["kind"] == "Job"}
            for d in jobs.values():
                pod = d["spec"]["template"]["spec"]
                self.assertEqual("installer-guard" if "close" in d["metadata"]["name"] else "installer", pod["serviceAccountName"])
                text = json.dumps(d)
                self.assertNotIn("--token", text)
                self.assertNotIn("secretRef", text, "no Job of the installer gets a key")
                self.assertNotIn("configMapRef", text, "settings that can change after the Job was made")
                self.assertTrue(all(c["securityContext"]["runAsNonRoot"] for c in pod["containers"]))
            close = jobs["install-close-" + part]
            self.assertEqual("PostSync,SyncFail", close["metadata"]["annotations"]["argocd.argoproj.io/hook"])
            admin = [d["metadata"]["name"] for d in docs if d["kind"] == "ClusterRoleBinding" and d["roleRef"]["name"] == "cluster-admin"]
            self.assertEqual(["dust-installer-" + part], admin)
            self.assertIn("b=%s\n" % admin[0], close["spec"]["template"]["spec"]["containers"][0]["args"][0])
            for s in steps:
                self.assertEqual(s["part"] == part, "install-" + s["name"] in jobs)
                if s["part"] == part:
                    job = jobs["install-" + s["name"]]
                    self.assertEqual(("run1", COMMIT), tuple(job["metadata"]["annotations"]["dust-install/" + k] for k in ("run", "commit")))
                    env = {e["name"]: e["value"] for e in job["spec"]["template"]["spec"]["containers"][0]["env"]}
                    self.assertEqual((COMMIT, "https://git.example.com/a.git"), (env["REPO_COMMIT"], env["REPO_URL"]))

    def test_the_guard_takes_the_admin_right_away(self):
        docs = self.render("base")
        cron = next(d for d in docs if d["kind"] == "CronJob")
        pod = cron["spec"]["jobTemplate"]["spec"]["template"]["spec"]
        self.assertEqual("installer-guard", pod["serviceAccountName"])
        role = next(d for d in docs if d["kind"] == "ClusterRole")
        self.assertEqual([["get", "delete"]], [rule["verbs"] for rule in role["rules"]])
        with open(os.path.join(ROOT, "install.sh")) as f:
            limit = re.search(r"^ADMIN_S=(\d+)", f.read(), re.M)[1]
        script = pod["containers"][0]["args"][0]
        self.assertIn('-ge %s ]' % limit, script)
        NAMES = ("base", "gateway", "again")
        for age, busy, gone in ((60, "", ()), (400, "Terminating", ()), (400, "waiting", ()), (400, "", NAMES), (400, "work", ()), (400, "error", ()), (15000, "work", NAMES), (15000, "error", NAMES)):
            with tempfile.TemporaryDirectory() as d:
                for name, text in (("oc", FAKE), ("date", '#!/bin/sh\n[ "$1" = +%%s ] && echo 100000 || echo %d\n' % (100000 - age))):
                    with open(d + "/" + name, "w") as f:
                        f.write(text)
                    os.chmod(d + "/" + name, 0o755)
                code = 1 if busy == "error" else 0
                with open(d + "/state.json", "w") as f:
                    json.dump([["get clusterrolebinding", 0, "2026-01-01T00:00:00Z"], ["get application", code, {"": "/Failed", "waiting": '{"secret":"SENTINEL"}/Succeeded', "Terminating": "/Terminating"}.get(busy, "/Running")],
                               ["get jobs", code, "1" if busy else ""]], f)
                r = subprocess.run(["bash", "-c", script], env={"PATH": d + ":/usr/bin:/bin"}, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, universal_newlines=True)
                with open(d + "/calls") as f:
                    deleted = [json.loads(line)["args"].split()[2] for line in f if '"delete ' in line]
                self.assertNotIn("SENTINEL", r.stdout)
                self.assertEqual((0, ["dust-installer-" + n for n in gone]), (r.returncode, deleted), (age, busy, r.stdout))

    def test_a_job_uses_only_the_named_commit(self):
        """Runs the start of a step's Job against a local repository in which the branch has moved on."""
        job = next(d for d in self.render("base") if d["metadata"]["name"] == "install-operators")
        with tempfile.TemporaryDirectory() as d:
            origin, work = d + "/origin", d + "/work"
            os.mkdir(work)
            git = lambda *a: subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.com", "-C", origin, *a],
                                            check=True, stdout=subprocess.PIPE, universal_newlines=True).stdout.strip()
            os.makedirs(origin + "/scripts")
            git("init", "-q")
            git("config", "uploadpack.allowReachableSHA1InWant", "true")   # as public Git hosts do
            commits = []
            for text in ("reviewed", "later"):
                with open(origin + "/scripts/install-step.sh", "w") as f:
                    f.write("#!/bin/sh\necho %s $1\n" % text)
                os.chmod(origin + "/scripts/install-step.sh", 0o755)
                git("add", ".")
                git("commit", "-qm", text)
                commits.append(git("rev-parse", "HEAD"))
            script = job["spec"]["template"]["spec"]["containers"][0]["args"][0].replace("/work/", work + "/")
            run = lambda commit: subprocess.run(["bash", "-c", script], env={"PATH": os.environ["PATH"], "HOME": d, "REPO_URL": origin, "REPO_COMMIT": commit},
                                                stdout=subprocess.PIPE, stderr=subprocess.STDOUT, universal_newlines=True)
            r = run(commits[0])
            self.assertEqual((0, "reviewed operators\n"), (r.returncode, r.stdout))
            shutil.rmtree(work + "/repo")
            self.assertNotEqual(0, run(git("rev-parse", "--abbrev-ref", "HEAD")).returncode, "a branch name is not a commit")


class Operators(unittest.TestCase):
    """scripts/ensure-operators.py with a fake oc."""
    PIN = "rhods-operator.3.5.4"

    def run_it(self, channel=(PIN,), subs=(), csvs=(), live=PIN, catalog=0, plans=None, before=None, namespaces="default"):
        """subs and csvs: what is there before. live: the version the cluster reports after the start.
        plans: the InstallPlans; before: those there before, when they differ."""
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d)
        for name in ("oc", "sleep"):
            with open(d + "/" + name, "w") as f:
                f.write(FAKE)
            os.chmod(d + "/" + name, 0o755)
        lst = lambda items: json.dumps({"items": list(items)})
        offers = {"metadata": {"name": "rhods-operator"}, "status": {"channels": [{"name": "stable-3.x", "entries": [{"name": n} for n in channel]}]}}
        plans = plans or [self.plan(4), self.plan(5)]
        with open(d + "/state.json", "w") as f:
            json.dump([["get packagemanifests", catalog, lst([offers])], ["get ns", 0, namespaces], ["get subscriptions.* -A", 0, lst(subs)],
                       ["get clusterserviceversions.* -A", 0, lst(csvs)], ["get installplans.* -A", 0, lst(plans if before is None else before)], ["-A", 0, lst([])],
                       # after the start: no version at first, so that a plan is approved, then the live one
                       ["get subscriptions", 0, lst([self.sub(live)])], ["get installplans", 0, lst(plans)], ["get csv", 0, "Succeeded"]], f)
        with open(os.path.join(ROOT, "gitops/bootstrap/operators/rhoai.yaml")) as f:
            wanted = f.read()
        r = subprocess.run([sys.executable, os.path.join(ROOT, "scripts/ensure-operators.py")], input=wanted, env={"PATH": d + ":/usr/bin:/bin", "OPERATOR_DEADLINE_S": "0"},
                           stdout=subprocess.PIPE, stderr=subprocess.STDOUT, universal_newlines=True, timeout=60)
        with open(d + "/calls") as f:
            return r, [json.loads(line)["args"] for line in f]

    def plan(self, n, approved=False, phase="RequiresApproval", ns="redhat-ods-operator"):
        return {"metadata": {"name": "p%d" % n, "namespace": ns}, "spec": {"approved": approved, "clusterServiceVersionNames": ["rhods-operator.3.5.%d" % n]}, "status": {"phase": phase}}

    def upgrade(self, plan="p5"):   # 3.5.4 runs, the Subscription names 3.5.5
        s = self.sub(self.PIN)
        s["status"].update(currentCSV="rhods-operator.3.5.5", state="UpgradePending", installPlanRef={"name": plan})
        return s

    def test_an_upgrade_that_is_only_offered_can_wait(self):
        live = self.upgrade()
        self.sub = lambda version, **kw: live
        r, calls = self.run_it(subs=[live], plans=[self.plan(4, True, "Complete"), self.plan(5)])
        self.assertEqual(0, r.returncode, r.stdout)
        self.assertFalse(any(c.startswith("patch") for c in calls))

    def test_an_upgrade_that_was_approved_is_an_error(self):
        live, first = self.upgrade(), self.sub(self.PIN)
        self.sub = lambda version, **kw: live
        for phase in ("Installing", "Complete", "Failed"):
            plans = [self.plan(4, True, "Complete"), self.plan(5, True, phase)]
            r, calls = self.run_it(subs=[live], plans=plans)   # there before this run
            self.assertEqual(1, r.returncode, r.stdout)
            self.assertIn("is being changed to rhods-operator.3.5.5", r.stdout)
            self.assertFalse(any(c.startswith(("apply", "patch")) for c in calls))
            r, _ = self.run_it(plans=plans, before=[])         # appears while this run waits
            self.assertEqual(1, r.returncode, r.stdout)
            self.assertIn("being changed to it, not " + self.PIN, r.stdout)
        # not named by the Subscription yet, and a plan that is gone
        r, _ = self.run_it(subs=[first], plans=[self.plan(5, True, "Installing")])
        self.assertEqual(1, r.returncode, r.stdout)
        r, _ = self.run_it(subs=[self.upgrade("p9")], plans=[self.plan(4, True, "Complete")])
        self.assertEqual(1, r.returncode, r.stdout)

    def csv(self, name, phase="Succeeded", labels=("operators.coreos.com/rhods-operator.x",)):
        return {"metadata": {"name": name, "namespace": "redhat-ods-operator", "labels": dict.fromkeys(labels, "")}, "status": {"phase": phase}}

    def test_an_upgrade_without_a_subscription_is_an_error(self):
        both = "default redhat-ods-operator"
        for phase in ("", "Planning", "Installing"):
            for ns in ("redhat-ods-operator", "elsewhere"):
                for csvs in ((self.csv(self.PIN),), ()):   # the right version runs, or only the namespace is there
                    r, calls = self.run_it(csvs=csvs, plans=[self.plan(4, True, "Complete"), self.plan(5, True, phase, ns)], namespaces=both)
                    self.assertEqual(1, r.returncode, r.stdout)
                    self.assertIn("is being installed as rhods-operator.3.5.5, without a Subscription", r.stdout)
                    self.assertFalse(any(c.startswith(("apply", "patch", "delete")) for c in calls))
        # the plan has ended, but the newer version is on its way next to the right one
        for labels in ((), ("operators.coreos.com/rhods-operator.x",)):
            r, calls = self.run_it(csvs=[self.csv(self.PIN), self.csv("rhods-operator.3.5.5", "Installing", labels)], plans=[self.plan(5, True, "Complete")], namespaces=both)
            self.assertEqual(1, r.returncode, r.stdout)
            self.assertFalse(any(c.startswith(("apply", "patch", "delete")) for c in calls))
        # an ended plan, one that is only offered and the plan of another operator change nothing
        other = self.plan(9, True, "Installing")
        other["spec"]["clusterServiceVersionNames"] = ["other-operator.1.0.0"]
        r, calls = self.run_it(csvs=[self.csv(self.PIN)], plans=[self.plan(3, True, "Complete"), self.plan(5), other], namespaces=both)
        self.assertEqual(0, r.returncode, r.stdout)
        self.assertIn("operators ready: 1 of 1", r.stdout)
        self.assertFalse(any(c.startswith(("apply", "patch", "delete")) for c in calls))

    def test_an_older_upgrade_is_history(self):
        r, _ = self.run_it(subs=[self.sub(self.PIN)], plans=[self.plan(3, True, "Complete"), self.plan(4, True, "Complete")])
        self.assertEqual(0, r.returncode, r.stdout)

    def sub(self, version, approval="Manual", starting=PIN):
        return {"metadata": {"name": "rhods-operator", "namespace": "redhat-ods-operator"}, "status": {"installedCSV": version} if version else {},
                "spec": {"name": "rhods-operator", "installPlanApproval": approval, "startingCSV": starting}}

    def test_only_the_fixed_version_is_approved(self):
        # the live Subscription names a newer version: the version in this repository decides
        old = self.sub
        self.sub = lambda version, **kw: old(None, starting="rhods-operator.3.5.5")
        r, calls = self.run_it(["rhods-operator.3.5.5", self.PIN])
        self.assertEqual(["p4"], [re.search(r"installplan (\S+)", c)[1] for c in calls if c.startswith("patch installplan")], r.stdout)
        self.assertEqual(1, r.returncode, "it never reported the version")
        self.sub = old
        r, _ = self.run_it()
        self.assertEqual(0, r.returncode, r.stdout)

    def test_another_version_ends_in_an_error(self):
        r, calls = self.run_it(live="rhods-operator.3.5.5")
        self.assertEqual(1, r.returncode)
        self.assertIn("it runs as rhods-operator.3.5.5", r.stdout)
        self.assertFalse(any(c.startswith("patch") for c in calls))

    def test_what_stops_before_any_change(self):
        csv = self.csv
        for kw, message in ((dict(channel=["rhods-operator.3.5.5"]), "does not offer rhods-operator.3.5.4. It offers: rhods-operator.3.5.5"),
                            (dict(catalog=1), "cannot be read"),
                            (dict(subs=[self.sub("rhods-operator.3.5.5")]), "as rhods-operator.3.5.5. This demo needs"),
                            (dict(subs=[self.sub(None, starting="rhods-operator.3.5.5")]), "as rhods-operator.3.5.5. This demo needs"),
                            (dict(subs=[self.sub(self.PIN, approval="Automatic")]), "it updates itself"),
                            (dict(csvs=[csv("rhods-operator.3.5.5")]), "This demo needs"), (dict(csvs=[csv(self.PIN, "Failed")]), "(Failed)")):
            r, calls = self.run_it(**kw)
            self.assertEqual(1, r.returncode, message)
            self.assertIn(message, r.stdout)
            self.assertFalse(any(c.startswith(("apply", "patch", "delete")) for c in calls))
        for kw in (dict(subs=[self.sub(self.PIN)]), dict(csvs=[csv(self.PIN)])):
            r, calls = self.run_it(**kw)
            self.assertEqual(0, r.returncode, r.stdout)
            self.assertFalse(any(c.startswith(("apply", "patch")) for c in calls))


class OpenShiftAI(unittest.TestCase):
    """scripts/rhoai-enable.sh with a fake oc."""
    def run_it(self, state):
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d)
        for name in ("oc", "sleep"):
            with open(d + "/" + name, "w") as f:
                f.write(FAKE)
            os.chmod(d + "/" + name, 0o755)
        with open(d + "/python3", "w") as f:   # the one with PyYAML
            f.write('#!/bin/sh\nexec "%s" "$@"\n' % sys.executable)
        os.chmod(d + "/python3", 0o755)
        with open(d + "/state.json", "w") as f:
            json.dump(state + [["get crd", 0, "v2"], ["get dscinitialization", 0, "dsci/x"]], f)
        r = subprocess.run(["bash", os.path.join(ROOT, "scripts/rhoai-enable.sh"), "gitops/platform/rhoai/dsc-base.yaml"], env={"PATH": d + ":" + os.environ["PATH"]},
                           stdout=subprocess.PIPE, stderr=subprocess.STDOUT, universal_newlines=True, timeout=240)   # 120 rounds of waiting, slow on a busy computer
        with open(d + "/calls") as f:
            return r, [json.loads(line) for line in f]

    SHOW = ["get datasciencecluster .* -o json$", 0, json.dumps({"spec": {"components": {"dashboard": {"managementState": "Managed"}, "ray": {"managementState": "Managed"}}},
                                                             "status": {"conditions": [{"type": "DashboardReady", "status": "False", "message": "no pods"}]}})]

    def test_a_new_cluster_gets_three_parts_and_nothing_else(self):
        r, calls = self.run_it([["conditions", 0, "True/1/1"], ["get datasciencecluster -o", 0, ""], self.SHOW])
        self.assertEqual(0, r.returncode, r.stdout)
        made, = [json.loads(c["stdin"]) for c in calls if c["args"].startswith("apply")]
        on = {k for k, v in made["spec"]["components"].items() if v["managementState"] == "Managed"}
        self.assertEqual({"dashboard", "modelregistry", "mlflowoperator"}, on)
        self.assertEqual("Removed", made["spec"]["components"]["kserve"]["managementState"])

    def test_parts_that_are_on_stay_on(self):
        r, calls = self.run_it([["conditions", 0, "True/2/2"], ["get datasciencecluster -o", 0, "mine"], self.SHOW])
        self.assertEqual(0, r.returncode, r.stdout)
        patch, = [c["args"] for c in calls if c["args"].startswith("patch")]
        self.assertNotIn("Removed", patch)
        self.assertIn("parts that are on: dashboard ray", r.stdout)

    def test_the_model_registry_is_not_moved(self):
        r, calls = self.run_it([["registriesNamespace", 0, "Managed elsewhere"], ["get datasciencecluster -o", 0, "mine"], self.SHOW])
        self.assertEqual(1, r.returncode)
        self.assertIn("in namespace elsewhere", r.stdout)
        self.assertFalse(any(c["args"].startswith("patch") for c in calls))

    def test_an_unreadable_list_of_parts_is_an_error(self):
        r, _ = self.run_it([["conditions", 0, "True/2/2"], ["get datasciencecluster -o", 0, "mine"], ["-o json$", 1, "timeout"]])
        self.assertNotEqual(0, r.returncode)

    def test_ready_for_older_settings_is_not_ready(self):
        r, _ = self.run_it([["conditions", 0, "True/2/1"], ["get datasciencecluster -o", 0, "mine"], self.SHOW])
        self.assertEqual(1, r.returncode)
        self.assertIn("DashboardReady: no pods", r.stdout)


class Images(unittest.TestCase):
    """scripts/images.sh and scripts/registry-enable.sh with a fake oc, and the files they apply."""
    URL = "https://git.example.com/dust.git"
    WRITES = ("apply", "create", "start-build", "patch", "delete", "replace")

    def image(self, app, number, live=None, **other):
        """What the cluster says of an image and its build. live: the digest under the tag, when it is another one."""
        b = {"phase": "Complete", "digest": "sha256:" + str(number) * 64, "to": app + ":" + COMMIT, "uri": self.URL, "ref": COMMIT, "commit": COMMIT, "file": "apps/Containerfile", "args": "APP=%s," % app, "sent": "", **other}
        return [["get istag %s:" % app, 0, b["digest"] if live is None else live], ["get builds .*buildconfig=%s " % app, 0, "Failed||||||||\n" + "|".join(b.values()) + "\n"]]

    def run_it(self, *state, script="images.sh", code=0, there=False, **env):
        """there: the images are there before. Else each one appears when its build was started."""
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d)
        fake = FAKE if there else FAKE.replace("for pattern, code", "if args.startswith('get istag') and 'start-build ' + args.split()[2].split(':')[0] + ' ' not in open(here + '/calls').read():\n    sys.exit(0)\nfor pattern, code", 1)
        for name, text in (("oc", fake), ("sleep", FAKE), ("python3", '#!/bin/sh\nexec "%s" "$@"\n' % sys.executable)):
            with open(d + "/" + name, "w") as f:
                f.write(text)
            os.chmod(d + "/" + name, 0o755)
        with open(d + "/state.json", "w") as f:
            json.dump(list(state) + self.image("advisor", 2) + self.image("tools", 1) + [["start-build tools", 0, "build.build.openshift.io/tools-7"], ["start-build advisor", 0, "build.build.openshift.io/advisor-4"], ["get build ", 0, "Complete|" + COMMIT]], f)
        r = subprocess.run(["bash", os.path.join(ROOT, "scripts", script)], env={"PATH": d + ":" + os.environ["PATH"], "REPO_URL": self.URL, "REPO_COMMIT": COMMIT, "BUILD_TRIES": "3", **env},
                           stdout=subprocess.PIPE, stderr=subprocess.STDOUT, universal_newlines=True, timeout=60)
        self.calls = []
        if os.path.exists(d + "/calls"):
            with open(d + "/calls") as f:
                self.calls = [c for c in map(json.loads, f) if c["name"] == "oc"]
        self.writes = [c["args"] for c in self.calls if c["args"].startswith(self.WRITES)]
        self.assertEqual(code, r.returncode, r.stdout)
        return r.stdout

    def test_both_images_from_the_one_commit(self):
        self.run_it()
        made = list(yaml.safe_load_all(next(c["stdin"] for c in self.calls if c["args"].startswith("apply"))))
        self.assertTrue(all(d["metadata"]["labels"] == {"app.kubernetes.io/managed-by": "dust-install"} for d in made))
        self.assertNotIn("@", json.dumps(made))
        configs = {d["metadata"]["name"]: d["spec"] for d in made if d["kind"] == "BuildConfig"}
        self.assertEqual({"tools", "advisor"}, set(configs))
        for name, spec in configs.items():
            self.assertEqual({"type": "Git", "git": {"uri": self.URL, "ref": COMMIT}}, spec["source"])
            self.assertEqual("%s:%s" % (name, COMMIT), spec["output"]["to"]["name"])
            docker = spec["strategy"]["dockerStrategy"]
            self.assertEqual([{"name": "APP", "value": name}], docker["buildArgs"])
            self.assertTrue(os.path.exists(os.path.join(ROOT, docker["dockerfilePath"])))
        self.assertEqual(["start-build tools -n dust-build -o name", "start-build advisor -n dust-build -o name"], self.writes[1:])

    def test_an_image_that_is_there_is_not_built_again(self):
        out = self.run_it(there=True)
        self.assertEqual(1, len(self.writes), out)
        self.assertIn("tools: the image of this commit is there (sha256:111", out)
        self.run_it(["get istag advisor", 0, ""], there=True, code=1)
        self.assertEqual(["start-build advisor -n dust-build -o name"], self.writes[1:])

    def test_a_tag_without_proof_is_built_again(self):
        other = "f" * 40
        for change in (dict(live="sha256:" + "9" * 64), dict(commit=other), dict(commit=""), dict(ref="main"), dict(uri="https://git.example.com/other.git"), dict(to="advisor:latest"), dict(phase="Failed"), dict(digest="", live="sha256:" + "9" * 64),
                       dict(args="APP=tools,"), dict(args="APP=advisor,X=1,"), dict(file="Containerfile"), dict(sent='{"asFile":""}')):
            out = self.run_it(*self.image("advisor", 2, **change), there=True, code=1)   # and what is there stays wrong
            self.assertEqual(["start-build advisor -n dust-build -o name"], self.writes[1:], change)
            self.assertIn("no build that proves where it is from", out)
            self.assertIn("FAILED: no image for: advisor", out)
        self.run_it(["get builds .*=advisor ", 0, ""], there=True, code=1)   # its build is gone
        self.assertEqual(1, len(self.writes[1:]))
        for what in ("get istag advisor", "get builds .*=advisor "):
            self.assertIn("cannot read the images and builds", self.run_it([what, 1, "forbidden"], there=True, code=1))
            self.assertEqual(1, len(self.writes))

    def test_an_image_that_does_not_appear_after_the_build(self):
        self.assertIn("the image with the tag of this commit is missing", self.run_it(["get istag advisor:", 0, ""], code=1))
        out = self.run_it(*self.image("advisor", 2, live="sha256:" + "9" * 64), code=1)   # somebody moved the tag
        self.assertIn("is sha256:" + "9" * 64 + ", which is not from it", out)
        self.assertIn("tools: built (sha256:111", out)

    @unittest.skipUnless(shutil.which("oc"), "needs oc")
    def test_what_oc_makes_of_the_question(self):
        self.run_it()
        with open(os.path.join(ROOT, "gitops/platform/build/build.yaml")) as f:
            config = next(d for d in yaml.safe_load_all(f.read().replace("@REPO_URL@", self.URL).replace("@REPO_COMMIT@", COMMIT)) if d["kind"] == "BuildConfig" and d["metadata"]["name"] == "advisor")
        spec = {**{k: config["spec"][k] for k in ("source", "strategy", "output")}, "revision": {"type": "Git", "git": {"commit": COMMIT}}}
        build = {"spec": spec, "status": {"phase": "Complete", "output": {"to": {"imageDigest": "sha256:" + "2" * 64}}}}
        sent = {"spec": {**spec, "source": {**spec["source"], "binary": {"asFile": "x"}}}, "status": build["status"]}
        question, = {c["args"].split("-o jsonpath=")[1] for c in self.calls if c["args"].startswith("get builds")}
        with tempfile.TemporaryDirectory() as d:
            with open(d + "/list.json", "w") as f:   # one level deeper, because oc takes a list apart
                json.dump({"apiVersion": "example.com/v1", "kind": "Any", "metadata": {"name": "x"}, "spec": {"items": [build, sent]}}, f)
            r = subprocess.run([shutil.which("oc"), "label", "--local", "-f", d + "/list.json", "x=y", "-o", "jsonpath=" + question.replace("{range .items[*]}", "{range .spec.items[*]}")],
                               env={"PATH": "/usr/bin:/bin", "HOME": d, "KUBECONFIG": d + "/nowhere"}, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, universal_newlines=True)
        first, second = r.stdout.splitlines()
        self.assertEqual(self.image("advisor", 2)[1][2].splitlines()[1], first)
        self.assertTrue(second.startswith(first) and second != first, r.stdout)

    def test_a_build_that_does_not_give_the_image(self):
        for now, message in (("Failed|" + COMMIT, "advisor: the build ended with Failed"), ("Cancelled|", "ended with Cancelled"), ("Running|", "not finished: advisor=advisor-4"), ("", "not finished: advisor=advisor-4")):
            out = self.run_it(["get build advisor-4", 0, now], code=1)
            self.assertIn(message, out)
            self.assertIn("tools: built", out)
        out = self.run_it(["get build advisor-4", 0, "Complete|" + "f" * 40], code=1)
        self.assertIn("the build used commit " + "f" * 40, out)
        self.run_it(["start-build", 1, "no"], code=1)

    def test_nothing_changes_when_something_belongs_to_somebody_else(self):
        for name in ("namespace/dust-build", "imagestream.image.openshift.io/tools", "buildconfig.build.openshift.io/advisor"):
            for code, text in ((0, "there somebody"), (1, "forbidden")):
                self.assertIn("Nothing is changed", self.run_it(["get " + name, code, text], code=1))
                self.assertEqual([], self.writes)
        for env in ({"REPO_COMMIT": "main"}, {"REPO_URL": "https://me@git.example.com/x|y"}):
            self.run_it(code=1, **env)
            self.assertEqual([], self.calls)

    def test_the_registry(self):
        self.assertIn("is available", self.run_it(script="registry-enable.sh"))
        self.assertEqual(["apply -f gitops/platform/model-registry/instance.yaml"], self.writes)
        self.assertIn("Degraded: no database", self.run_it(["^oc wait", 1, "timed out"], ["get -f", 0, "  Degraded: no database"], script="registry-enable.sh", code=1))
        for code, text in ((0, "there "), (1, "forbidden")):
            self.run_it(["get modelregistry.modelregistry.opendatahub.io/dust-model-registry -n rhoai-model-registries", code, text], script="registry-enable.sh", code=1)
            self.assertEqual([], self.writes)

    def test_the_files_of_the_image(self):
        """The build copies only some folders. Everything the two services pack must be in them."""
        with open(os.path.join(ROOT, "apps/Containerfile")) as f:
            copied = set(re.findall(r"^COPY (\w+) \1$", f.read(), re.M))
        needed = {"apps"}
        for app in ("tools", "advisor"):
            with open(os.path.join(ROOT, "apps", app, "pom.xml")) as f:
                needed |= set(re.findall(r"<directory>\.\./\.\./(\w+)", f.read()))
        self.assertEqual(needed, copied)


class Demo(unittest.TestCase):
    """scripts/groups.sh and scripts/demo.sh with a fake oc, and the files they apply."""
    IMAGE = "image-registry.openshift-image-registry.svc:5000/dust-build/%s@sha256:%s"

    def run_it(self, *state, script="demo.sh", code=0, **env):
        images = Images()
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d)
        for name, text in (("oc", FAKE), ("python3", '#!/bin/sh\nexec "%s" "$@"\n' % sys.executable)):
            with open(d + "/" + name, "w") as f:
                f.write(text)
            os.chmod(d + "/" + name, 0o755)
        with open(d + "/state.json", "w") as f:
            json.dump(list(state) + images.image("advisor", 2) + images.image("tools", 1) + [["exec deployment/advisor ", 0, "HTTP/1.0 200 OK\r"], ["get route advisor -n dust-app -o jsonpath", 0, "advisor.example.test"], SERVERS, ["create -n dust-app -f - -o json", 0, "@who"], ["api-resources -o name", 0, "pods\nbuilds.build.openshift.io\n"], ADMINS, ["^oc whoami$", 0, "installer-person\n"]], f)
        r = subprocess.run(["bash", os.path.join(ROOT, "scripts", script)], env={"PATH": d + ":" + os.environ["PATH"], "REPO_URL": Images.URL, "REPO_COMMIT": COMMIT, **env},
                           stdout=subprocess.PIPE, stderr=subprocess.STDOUT, universal_newlines=True, timeout=60)
        self.calls = []
        if os.path.exists(d + "/calls"):
            with open(d + "/calls") as f:
                self.calls = [json.loads(line) for line in f]
        self.writes = [c for c in self.calls if c["args"].startswith(Images.WRITES) and not c["args"].startswith("create -n dust-app -f - -o json")]   # that one only asks
        self.made = {(o["kind"], o["metadata"]["name"]): o for c in self.writes for o in yaml.safe_load_all(c["stdin"])}
        self.assertEqual(code, r.returncode, r.stdout)
        return r.stdout

    def pod(self, name):
        return self.made["Deployment", name]["spec"]["template"]["spec"]

    def test_the_services(self):
        out = self.run_it()
        self.assertIn("the advisor gets data from the tool server", out)
        self.assertIn("behind the sign-in: https://advisor.example.test", out)
        self.assertEqual(["apply -f -"], [c["args"] for c in self.writes])
        self.assertNotRegex(json.dumps(list(self.made.values())), "@[a-z]*_?DIGEST|@API")
        self.assertEqual({"Namespace", "ServiceAccount", "Role", "RoleBinding", "NetworkPolicy", "Service", "Deployment", "Route", "ClusterRole", "ClusterRoleBinding"}, {k for k, _ in self.made})
        for o in self.made.values():
            self.assertEqual("dust-install", o["metadata"]["labels"]["app.kubernetes.io/managed-by"])
        for app, number in (("tools", 1), ("advisor", 2), ("sign-in", None)):
            pod = self.pod(app)
            c, = pod["containers"]
            self.assertEqual(app, c["name"])
            if number:
                self.assertEqual(self.IMAGE % (app, str(number) * 64), c["image"])
            self.assertEqual((app, app != "tools"), (pod["serviceAccountName"], pod["automountServiceAccountToken"]))
            self.assertIs(False, self.made["ServiceAccount", app]["automountServiceAccountToken"])
            self.assertEqual({"app": app}, self.made["Deployment", app]["spec"]["template"]["metadata"]["labels"])
            self.assertEqual({"app": app}, self.made["Service", app]["spec"]["selector"])
            for c in pod["containers"] + pod.get("initContainers", []):
                self.assertEqual({"allowPrivilegeEscalation": False, "readOnlyRootFilesystem": True, "capabilities": {"drop": ["ALL"]}}, c["securityContext"])
        self.assertNotIn("secret", json.dumps(self.pod("tools")).lower())
        self.assertNotRegex(json.dumps(self.pod("sign-in")), "advisor-model|advisor-tls|secretKeyRef", "no key in the pod that reaches any address")
        self.assertEqual(["sign-in-tls"], re.findall(r'"secretName": "([^"]+)"', json.dumps(self.pod("sign-in"))), "only its own certificate")
        for app in ("advisor", "sign-in"):
            self.assertEqual((1, {"type": "Recreate"}), tuple(self.made["Deployment", app]["spec"][k] for k in ("replicas", "strategy")), "one clock, and one secret of the cookie")
        self.assertEqual(("dust-build", "system:image-puller"), (self.made["RoleBinding", "dust-app-images"]["metadata"]["namespace"], self.made["RoleBinding", "dust-app-images"]["roleRef"]["name"]))

    def test_the_network(self):
        self.run_it()
        policy = {n: o["spec"] for (k, n), o in self.made.items() if k == "NetworkPolicy"}
        self.assertEqual({"deny-all", "tools", "advisor", "sign-in"}, set(policy))
        self.assertEqual({"podSelector": {}, "policyTypes": ["Ingress", "Egress"], "ingress": [], "egress": []}, policy["deny-all"])
        for app in ("tools", "advisor", "sign-in"):
            self.assertEqual(({"matchLabels": {"app": app}}, ["Ingress", "Egress"]), (policy[app]["podSelector"], policy[app]["policyTypes"]))
        space = lambda n: {"namespaceSelector": {"matchLabels": {"kubernetes.io/metadata.name": n}}}
        label = lambda n: {"podSelector": {"matchLabels": {"app": n}}}
        dns = {"to": [space("openshift-dns")], "ports": [{"port": 5353, "protocol": "UDP"}, {"port": 5353, "protocol": "TCP"}]}
        self.assertEqual([{"from": [{"namespaceSelector": {"matchLabels": {"policy-group.network.openshift.io/ingress": ""}}}], "ports": [{"port": self.pod("sign-in")["containers"][0]["ports"][0]["containerPort"]}]}], policy["sign-in"]["ingress"], "the router reaches the proxy")
        self.assertEqual([{"from": [{**space("dust-app"), **label("sign-in")}], "ports": [{"port": 8443}]}], policy["advisor"]["ingress"], "namespace and label together, and one port")
        self.assertEqual([{"from": [label("advisor")], "ports": [{"port": 8081}]}], policy["tools"]["ingress"])
        self.assertEqual([], policy["tools"]["egress"])
        gateway = {**space("openshift-ingress"), "podSelector": {"matchLabels": {"gateway.networking.k8s.io/gateway-name": "maas-default-gateway"}}}
        self.assertEqual([{"to": [label("tools")], "ports": [{"port": 8081}]}, {"to": [gateway], "ports": [{"port": 443}]}, dns, {"to": [{"ipBlock": {"cidr": c}} for c in RANGES], "ports": [{"port": 6443}]}], policy["advisor"]["egress"], "no port without an address")
        self.assertEqual([{"to": [label("advisor")], "ports": [{"port": 8443}]}, dns, {"ports": [{"port": 443}, {"port": 6443}]}], policy["sign-in"]["egress"])
        env = {e["name"]: e.get("value") for e in self.pod("advisor")["containers"][0]["env"]}
        self.assertEqual("http://tools.dust-app.svc.cluster.local:8081", env["DUST_TOOLS_URL"])
        with open(os.path.join(ROOT, "apps/tools/src/main/resources/application.properties")) as f:
            self.assertIn("quarkus.http.port=8081\n", f.read())

    def test_the_way_in(self):
        """Route, Service and proxy, and what the proxy is told. Both proxies of the demo are the same image."""
        self.run_it()
        proxy, advisor = self.pod("sign-in")["containers"][0], self.pod("advisor")["containers"][0]
        args = " ".join(proxy["args"]).replace("--tls-cert /", "--tls-cert=/").replace("--tls-key /", "--tls-key=/").split(" ")   # two of them as name and value
        said = dict(a[2:].partition("=")[::2] for a in args)
        self.assertEqual(len(proxy["args"]) - 2, len(said))
        port, = [p["containerPort"] for p in proxy["ports"]]
        self.assertEqual(("", ":%d" % port, "https://advisor.dust-app.svc:8443", "sign-in"), tuple(said[k] for k in ("http-address", "https-address", "upstream", "openshift-service-account")), "TLS only")
        self.assertEqual({"httpGet": {"path": "/oauth/healthz", "port": port, "scheme": "HTTPS"}}, {k: v for k, v in proxy["readinessProbe"].items() if k == "httpGet"})
        self.assertEqual(("true", "true", "true", "false", "true", "lax"), tuple(said[k] for k in ("pass-access-token", "pass-host-header", "pass-user-headers", "pass-basic-auth", "cookie-secure", "cookie-samesite")))
        self.assertFalse([k for k in said if k.startswith(("skip-auth", "openshift-delegate", "openshift-group", "htpasswd", "bypass", "pass-user-bearer", "ssl-insecure", "scope"))], "no way past the sign-in, and nothing that does nothing")
        self.assertEqual("60s", said["upstream-timeout"])
        gate = json.loads(said["openshift-sar"])
        role, binding = self.made["Role", "sign-in-user"], self.made["RoleBinding", "sign-in-user"]
        self.assertEqual({"namespace": "dust-app", "resource": "services", "resourceName": "sign-in", "verb": "get"}, gate)
        self.assertEqual([{"apiGroups": [""], "resources": [gate["resource"]], "resourceNames": [gate["resourceName"]], "verbs": [gate["verb"]]}], role["rules"])
        self.assertEqual(("dust-app", "dust-app", "sign-in-user", ["dust-viewers", "dust-presenters"]), (role["metadata"]["namespace"], binding["metadata"]["namespace"], binding["roleRef"]["name"], [s["name"] for s in binding["subjects"]]))
        self.assertEqual({"Group"}, {s["kind"] for s in binding["subjects"]})
        # TLS between the two: the certificate of the cluster, and the authority that made it
        # TLS from the router too: the certificate of the cluster for the Service of the proxy
        for c, volumes, path, want in ((proxy, self.pod("sign-in")["volumes"], said["upstream-ca"], {"configMap": {"name": "openshift-service-ca.crt"}}), (advisor, self.pod("advisor")["volumes"], "/tls/tls.crt", {"secret": {"secretName": "advisor-tls"}}),
                                       (proxy, self.pod("sign-in")["volumes"], said["tls-cert"], {"secret": {"secretName": "sign-in-tls"}}), (proxy, self.pod("sign-in")["volumes"], said["tls-key"], {"secret": {"secretName": "sign-in-tls"}})):
            mount, = [m for m in c["volumeMounts"] if path.startswith(m["mountPath"] + "/")]
            volume, = [v for v in volumes if v["name"] == mount["name"]]
            self.assertIs(True, mount["readOnly"])
            self.assertEqual(want, {k: v for k, v in volume.items() if k != "name"})
        service, front, route = self.made["Service", "advisor"], self.made["Service", "sign-in"], self.made["Route", "advisor"]
        self.assertEqual(("advisor-tls", "sign-in-tls"), tuple(s["metadata"]["annotations"]["service.beta.openshift.io/serving-cert-secret-name"] for s in (service, front)))
        self.assertEqual(("/tls/tls.crt", "/tls/tls.key"), (said["tls-cert"], said["tls-key"]))
        self.assertEqual(([8443], [port]), tuple([p["targetPort"] for p in s["spec"]["ports"]] for s in (service, front)))
        env = {e["name"]: e.get("value") for e in advisor["env"] if e["name"].startswith(("QUARKUS_", "DUST_"))}
        self.assertEqual({"QUARKUS_HTTP_HOST": "0.0.0.0", "QUARKUS_HTTP_INSECURE_REQUESTS": "disabled", "QUARKUS_HTTP_SSL_PORT": "8443", "QUARKUS_HTTP_SSL_CERTIFICATE_FILES": "/tls/tls.crt", "QUARKUS_HTTP_SSL_CERTIFICATE_KEY_FILES": "/tls/tls.key",
                          "QUARKUS_HTTP_SSL_CERTIFICATE_RELOAD_PERIOD": "1H", "DUST_TOOLS_URL": env["DUST_TOOLS_URL"]}, env, "TLS only, and the settings of the sign-in are not changed")
        with open(os.path.join(ROOT, "scripts/test/signin_test.py")) as f:
            tried = f.read()
        self.assertEqual([], [n for n in env if n.startswith("QUARKUS_") and n + "=" not in tried], "each of these settings is tried there")
        self.assertEqual({"tcpSocket": {"port": 8443}}, {k: v for k, v in advisor["readinessProbe"].items() if k == "tcpSocket"})
        self.assertEqual([8443], [p["containerPort"] for p in advisor["ports"]], "the port for the scripts is not named")
        with open(os.path.join(ROOT, "apps/advisor/src/main/resources/application.properties")) as f:
            settings = f.read()
        for line in ("quarkus.http.host=127.0.0.1", "quarkus.http.port=8080", "quarkus.http.http2=false", "dust.inside-port=8082", "dust.sign-in=on", "advisor.limit.total=50s"):
            self.assertIn("\n%s\n" % line, "\n" + settings)
        self.assertEqual(("sign-in", "reencrypt", "Redirect", "60s"), (route["spec"]["to"]["name"], route["spec"]["tls"]["termination"], route["spec"]["tls"]["insecureEdgeTerminationPolicy"], route["metadata"]["annotations"]["haproxy.router.openshift.io/timeout"]))
        self.assertEqual([route["spec"]["port"]["targetPort"]], [p["name"] for p in front["spec"]["ports"]])
        self.assertNotIn("destinationCACertificate", route["spec"]["tls"], "the router knows the authority of the cluster")
        with open(os.path.join(ROOT, "gitops/platform/showroom/showroom.yaml")) as f:
            self.assertIn(proxy["image"] + "\n", f.read())
        note, = [json.loads(v) for v in self.made["ServiceAccount", "sign-in"]["metadata"]["annotations"].values()]
        self.assertEqual({"kind": "Route", "name": "advisor"}, note["reference"])

    def test_the_rights(self):
        self.run_it()
        role, binding = self.made["ClusterRole", "dust-advisor"], self.made["ClusterRoleBinding", "dust-advisor"]
        self.assertEqual([{"apiGroups": ["authentication.k8s.io"], "resources": ["tokenreviews"], "verbs": ["create"]},
                          {"apiGroups": ["user.openshift.io"], "resources": ["groups"], "resourceNames": ["dust-viewers", "dust-presenters"], "verbs": ["get"]}], role["rules"])
        self.assertEqual(("dust-advisor", [{"kind": "ServiceAccount", "name": "advisor", "namespace": "dust-app"}]), (binding["roleRef"]["name"], binding["subjects"]))
        bound = [(n, s["name"]) for (k, n), o in self.made.items() if k.endswith("RoleBinding") for s in o["subjects"] if s["name"] in ("sign-in", "tools", "default")]
        self.assertEqual([("dust-app-images", "tools"), ("dust-app-images", "sign-in")], bound)

    def test_another_way_to_the_advisor_stops_it(self):
        """A policy of somebody else, or anybody but the cluster and its admins who holds a right that gets around the sign-in,
        however it was given: to a person, a group, an account, for all objects or for one by its name. A label proves nothing."""
        ours = ["get networkpolicies", 0, "advisor\ndeny-all\nmodel-key\nsign-in\ntools\n"]
        self.run_it(ours, self.THERE)
        asked, = [json.loads(c["stdin"])["items"] for c in self.calls if c["args"].startswith("create -n dust-app -f - -o")]
        with open(os.path.join(ROOT, "gitops/platform/model/accounts.yaml")) as f:
            docs = list(yaml.safe_load_all(f)) + list(self.made.values())
        self.assertEqual({d["metadata"]["name"] for d in docs if d["kind"] == "NetworkPolicy" and d["metadata"]["namespace"] == "dust-app"}, set(ours[2].split()))
        self.assertEqual({("authorization.openshift.io/v1", "LocalResourceAccessReview", "dust-app")}, {(q["apiVersion"], q["kind"], q["namespace"]) for q in asked})
        said = {" ".join(w for w in (q["verb"], q["resource"], q["resourceName"]) if w) for q in asked}
        for each in ("create pods", "patch deployments sign-in", "update deployments advisor", "patch services sign-in", "patch routes advisor", "delete networkpolicies sign-in", "patch networkpolicies deny-all",
                     "create pods/exec", "create pods/exec sign-in-7c9", "patch pods/ephemeralcontainers sign-in-7c9", "create pods/portforward", "create pods/attach",
                     "get secrets", "list secrets", "watch secrets", "get secrets old-key", "list secrets old-key", "create serviceaccounts/token sign-in", "create serviceaccounts/token pipeline",
                     "impersonate serviceaccounts advisor", "impersonate users", "impersonate groups", "create endpointslices", "patch configmaps", "create rolebindings", "patch roles sign-in-user",
                     "create deploymentconfigs", "create buildconfigs", "update replicationcontrollers", "patch daemonsets", "create cronjobs"):
            self.assertIn(each, said)
        made = {(d["kind"], d["metadata"]["name"]) for d in docs if d["metadata"].get("namespace") == "dust-app" and d["kind"] not in ("Namespace",)}
        self.assertEqual(set(), {(k, n) for k, n in made if "patch %ss %s" % (k.lower().replace("policy", "policie"), n) not in said and k != "CronJob"}, "every object of ours is asked about by its name")
        for each in ("get secrets advisor-tls", "watch secrets sign-in-tls", "list secrets advisor-model", "patch configmaps advisor-models", "update configmaps openshift-service-ca.crt",
                     "impersonate users admin-person", "impersonate users installer-person", "impersonate users system:admin", "impersonate users system:serviceaccount:elsewhere:bound-admin",
                     "impersonate groups platform-admins", "impersonate groups system:masters", "patch builds b1", "create builds"):
            self.assertIn(each, said, "named by our objects, made by the cluster, or trusted")
        kinds, = [c["args"].split()[1].split(",") for c in self.calls if c["args"].startswith("get pods,")]
        self.assertEqual((True, False), ("builds.build.openshift.io" in kinds, "deploymentconfigs.apps.openshift.io" in kinds), "only kinds the cluster has")

        def who(*rules):
            return ["create -n dust-app -f - -o", 0, "@who" + json.dumps(rules)]
        default, ours_too = "system:serviceaccount:dust-app:default", "system:serviceaccount:dust-app:advisor"
        for state, message in ((["get networkpolicies", 0, ours[2] + "allow-all\n"], "could let somebody in: allow-all. Nothing"), (["get networkpolicies", 1, "forbidden"], "cannot read the network policies"),
                               (who(["^patch deployments sign-in$", [default], []]), "  user \"%s\" may patch deployments sign-in\n" % default),   # granted by name only
                               (who(["^patch deployments$", ["somebody"], []]), "  user \"somebody\" may patch deployments\n"),   # a person
                               (who(["^list secrets$", [default], []]), "  user \"%s\" may list secrets\n" % default),
                               (who(["^watch secrets$", ["somebody"], []]), "  user \"somebody\" may watch secrets\n"),
                               (who(["^create pods/exec sign-in-7c9$", [], ["dust-presenters"]]), "  group \"dust-presenters\" may create pods/exec sign-in-7c9\n"),
                               (who(["^create pods$", [ours_too], []]), "  user \"%s\" may create pods\n" % ours_too),
                               (who(["^update routes$", ["system:serviceaccount:dust-model:dust-model-client"], []]), "may update routes\n"),
                               (who(["^create endpointslices$", [], ["system:authenticated"]]), "  group \"system:authenticated\" may create endpointslices\n"),
                               (who(["^patch configmaps$", ["system:anonymous"], []]), "  user \"system:anonymous\" may patch configmaps\n"),
                               (who(["^create rolebindings$", [], ["system:serviceaccounts:dust-app"]]), "  group \"system:serviceaccounts:dust-app\" may create rolebindings\n"),
                               (who(["^impersonate serviceaccounts sign-in$", ["somebody"], []]), "  user \"somebody\" may impersonate serviceaccounts sign-in\n"),
                               (who(["^get secrets old-key$", ["somebody"], []]), "  user \"somebody\" may get secrets old-key\n"),   # an object that is there already
                               (who(["^create serviceaccounts/token pipeline$", ["somebody"], []]), "may create serviceaccounts/token pipeline\n"),
                               ):
            self.stops(state, message)

    THERE = ["get pods,deployments.apps,", 0, "Pod/sign-in-7c9\nSecret/old-key\nServiceAccount/pipeline\nRoute/advisor\nBuild/b1\n"]

    def stops(self, state, message):
        with self.subTest(state=state):
            out = self.run_it(state, self.THERE, code=1)
            self.assertIn(message, out)
            self.assertIn("Nothing is changed", out)
            self.assertEqual([], self.writes)

    def test_trust_needs_the_whole_name(self):
        """A name with a comma is one name. Objects that the cluster makes later, and trusted names, are asked about by name.
        No account of dust-app is trusted, also not those that OpenShift makes in every namespace."""
        spec = importlib.util.spec_from_file_location("rights", os.path.join(ROOT, "scripts/rights.py"))
        rights = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(rights)
        note = {"service.beta.openshift.io/serving-cert-secret-name": "only-named-here"}
        self.assertEqual({"service": ["x"], "secret": ["only-named-here"]}, rights.names([{"kind": "Service", "metadata": {"name": "x", "namespace": "dust-app", "annotations": note}}, None], ""))
        self.assertEqual({}, rights.names([{"kind": "Service", "metadata": {"name": "x", "namespace": "elsewhere", "annotations": note}}], ""))
        def who(*rules):
            return ["create -n dust-app -f - -o", 0, "@who" + json.dumps(rules)]
        for state, message in (
                               (who(["^patch deployments sign-in$", ["installer-person,admin-person"], []]), "  user \"installer-person,admin-person\" may patch deployments sign-in\n"),   # one name, not two
                               (who(["^create pods$", [], ["platform-admins,system:masters"]]), "  group \"platform-admins,system:masters\" may create pods\n"),
                               (who(["^get secrets sign-in-tls$", ["somebody"], []]), "  user \"somebody\" may get secrets sign-in-tls\n"),   # made by the cluster later
                               (who(["^impersonate users admin-person$", ["somebody"], []]), "  user \"somebody\" may impersonate users admin-person\n"),
                               (who(["^impersonate groups system:masters$", ["somebody"], []]), "  user \"somebody\" may impersonate groups system:masters\n"),
                               (who(["^update replicationcontrollers$", ["system:serviceaccount:dust-app:deployer"], []]), "  user \"system:serviceaccount:dust-app:deployer\" may update replicationcontrollers\n"),
                               (who(["^patch deployments sign-in$", ["system:serviceaccount:dust-app:custom-runner"], []]), "  user \"system:serviceaccount:dust-app:custom-runner\" may patch deployments sign-in\n"),
                               (who(["^patch builds b1$", ["somebody"], []]), "  user \"somebody\" may patch builds b1\n"),
                               (["get clusterrolebindings", 0, "Group//platform-admins\n"], "  user \"admin-person\" may "),   # no longer an admin
                               (["get clusterrolebindings", 0, "User//admin-person\nServiceAccount/elsewhere/bound-admin\n"], "  group \"platform-admins\" may "),
                               (["^oc whoami$", 0, "somebody\n"], "  user \"installer-person\" may ")):
            self.stops(state, message)

    def test_no_clear_answer_about_the_rights_stops_it(self):
        for state in (["api-resources", 1, "forbidden"], ["api-resources", 0, ""], ["get pods,deployments.apps,", 1, "forbidden"], ["get clusterrolebindings", 1, "forbidden"], ["^oc whoami$", 0, ""], ["create -n dust-app -f - -o", 1, "forbidden"],
                      ["create -n dust-app -f - -o", 0, "|a,|\n"], ["create -n dust-app -f - -o", 0, '{"kind": "ResourceAccessReviewResponse", "users": []}'],
                      ["create -n dust-app -f - -o", 0, '{"kind": "List", "items": []}'], ["create -n dust-app -f - -o", 0, ""], ["create -n dust-app -f - -o", 0, "@unsure"]):
            with self.subTest(state=state):
                out = self.run_it(state, code=1)
                self.assertIn("cannot ask who has rights", out)
                self.assertIn("Nothing is changed", out)
                self.assertEqual([], self.writes)

    def test_what_oc_makes_of_the_rights(self):
        """The real oc on local objects of the kind the cluster answers with, and the judge on what it prints: whole names."""
        self.run_it()
        asked = next(c for c in self.calls if c["args"].startswith("create -n dust-app -f - -o"))
        self.assertTrue(asked["args"].endswith(" -o json"))
        questions = json.loads(asked["stdin"])
        answer = lambda i, users, groups, error="": {"apiVersion": "authorization.openshift.io/v1", "kind": "ResourceAccessReviewResponse", "metadata": {"name": "x%d" % i}, "users": users, "groups": groups, "evalutionError": error}
        items = [answer(i, ["installer-person,admin-person"] if i == 1 else ["admin-person"], ["system:masters"] if i else None) for i in range(len(questions["items"]))]
        spec = importlib.util.spec_from_file_location("rights", os.path.join(ROOT, "scripts/rights.py"))
        rights = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(rights)
        with tempfile.TemporaryDirectory() as d:
            for many, want in ((items, ['user "installer-person,admin-person" may ' + " ".join(w for w in (questions["items"][1]["verb"], questions["items"][1]["resource"], questions["items"][1]["resourceName"]) if w)]),
                               (items[:-1], None), (items[:-1] + [answer(0, None, None, "x")], None)):
                with open(d + "/x.json", "w") as f:
                    json.dump({"apiVersion": "v1", "kind": "List", "items": many}, f)
                r = subprocess.run([shutil.which("oc"), "label", "--local", "-f", d + "/x.json", "x=y", "-o", "json"], env={"PATH": "/usr/bin:/bin", "HOME": d, "KUBECONFIG": d + "/nowhere"}, stdout=subprocess.PIPE, universal_newlines=True, check=True)
                self.assertEqual(len(many), len(rights.answers(r.stdout)))
                self.assertEqual(want, rights.judge(questions, "User//admin-person\n", "installer-person", r.stdout))

    def test_the_servers_of_the_api(self):
        def slices(*addresses, port=6443):
            return ["get endpointslices", 0, json.dumps({"items": [{"ports": [{"port": port}], "endpoints": [{"addresses": [a]} for a in addresses]}]})]
        self.run_it(slices("2001:db8::1", "192.0.2.9"))
        self.assertEqual(["192.0.2.9/32", "2001:db8::1/128"], [t["ipBlock"]["cidr"] for t in self.made["NetworkPolicy", "advisor"]["spec"]["egress"][-1]["to"]])
        for state in (slices(), slices("192.0.2.9", port=443), slices("0.0.0.0/0"), slices("api.example.com"), ["get endpointslices", 0, '{"items": []}'], ["get endpointslices", 0, ""], ["get endpointslices", 1, "forbidden"]):
            self.assertIn("addresses of the cluster's API cannot be read", self.run_it(state, code=1))
            self.assertEqual([], self.writes)

    def test_the_secret_of_the_cookie(self):
        """Its command, here with a folder of the test. The proxy takes 16, 24 or 32 bytes, also after reading them as base64."""
        self.run_it()
        first, = self.pod("sign-in")["initContainers"]
        self.assertEqual(self.IMAGE % ("advisor", "2" * 64), first["image"])
        seen = set()
        for _ in range(3):
            with tempfile.TemporaryDirectory() as d:
                subprocess.run(["bash", "-ec", first["command"][2].replace("/cookie/", d + "/")], check=True)
                with open(d + "/secret") as f:
                    seen.add(f.read())
        self.assertEqual({(32, 24)}, {(len(s), len(base64.b64decode(s, validate=True))) for s in seen})
        self.assertEqual(3, len(seen))

    def test_the_settings_of_the_models(self):
        """The names in the pod are the ones that scripts/model-setup.sh writes and that the advisor reads."""
        self.run_it()
        c = self.made["Deployment", "advisor"]["spec"]["template"]["spec"]["containers"][0]
        ref = {e["name"]: next(iter(e["valueFrom"].values())) for e in c["env"] if "valueFrom" in e}
        self.assertTrue(all(r["optional"] is True for r in ref.values()), "it starts without a model")
        maps = {n: r["key"] for n, r in ref.items() if r["name"] == "advisor-models"}
        self.assertEqual([("ADVISOR_FALLBACK_KEY", "key"), ("ADVISOR_KEY", "key")], sorted((n, r["key"]) for n, r in ref.items() if r["name"] == "advisor-model"))
        self.assertEqual(8, len(ref))
        with open(os.path.join(ROOT, "scripts/model-setup.sh")) as f:
            self.assertEqual(set(maps.values()), set(re.findall(r"--from-literal=([a-z-]+)=", f.read())) - {"names"})
        with open(os.path.join(ROOT, "apps/advisor/src/main/java/dust/advisor/Models.java")) as f:
            read = {n.upper().replace(".", "_").replace("-", "_") for n in re.findall(r'name = "(advisor\.[a-z.-]+)"', f.read())}
        self.assertEqual(set(ref) | {"ADVISOR_CA_FILE"}, {n for n in read if "LIMIT" not in n})
        path = next(e["value"] for e in c["env"] if e["name"] == "ADVISOR_CA_FILE")
        mount = next(m for m in c["volumeMounts"] if path.startswith(m["mountPath"] + "/") and m["mountPath"] != "/")
        volumes = {v["name"]: v for v in self.made["Deployment", "advisor"]["spec"]["template"]["spec"]["volumes"]}
        self.assertEqual("openshift-service-ca.crt", volumes[mount["name"]]["configMap"]["name"])

    def test_the_question_to_the_advisor(self):
        """The command that runs in the pod, here against a small server on the port for the scripts."""
        self.run_it()
        ask = next(c["args"] for c in self.calls if c["args"].startswith("exec ")).split("bash -c ")[1]
        self.assertIn("/dev/tcp/127.0.0.1/8082", ask)
        self.assertIn("GET /data ", ask)
        with socket.create_server(("127.0.0.1", 0)) as server:
            ask = ask.replace("8082", str(server.getsockname()[1]))

            def said():
                return subprocess.run(["bash", "-c", ask], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, universal_newlines=True, timeout=20).stdout.strip()
            for reply, want in ((b"HTTP/1.0 200 OK\r\n\r\n", "HTTP/1.0 200 OK"), (b"HTTP/1.0 503 X\r\n\r\n", "HTTP/1.0 503 X"), (b"", "nothing")):
                def serve():
                    c, _ = server.accept()
                    with c:
                        c.recv(1000)
                        c.sendall(reply)
                t = threading.Thread(target=serve)
                t.start()
                self.assertEqual(want, said())
                t.join()
        self.assertEqual("closed", said())

    def test_no_image_no_change(self):
        for state in (["get istag advisor:", 0, ""], ["get istag tools:", 1, "forbidden"], ["get builds .*=advisor ", 0, ""], ["get istag advisor:", 0, "sha256:" + "9" * 64]):
            self.assertIn("Nothing is changed", self.run_it(state, code=1))
            self.assertEqual([], self.writes)
        for digest in ("latest", "sha256:12", "sha256:" + "9" * 64 + "x"):   # not a digest, although a build says the same
            self.assertIn("Nothing is changed", self.run_it(*Images().image("advisor", 2, digest=digest), code=1))
            self.assertEqual([], self.writes)
        for name in ("deployment.apps/advisor", "networkpolicy.networking.k8s.io/tools", "service/sign-in", "rolebinding.rbac.authorization.k8s.io/dust-app-images -n dust-build"):
            self.assertIn("Nothing is changed", self.run_it(["get " + name, 0, "there somebody"], code=1))
            self.assertEqual([], self.writes)
        for env in ({"REPO_COMMIT": "main"}, {"REPO_URL": "http://git.example.com/x"}):
            self.run_it(code=1, **env)
            self.assertEqual([], self.calls)

    def test_what_does_not_work(self):
        self.assertIn("not up: tools", self.run_it(["rollout status deployment/tools", 1, "timed out"], code=1))
        self.assertIn("not up: sign-in", self.run_it(["rollout status deployment/sign-in", 1, "timed out"], code=1))
        self.assertIn("not up: tools advisor sign-in", self.run_it(["rollout status", 1, "timed out"], code=1))
        for code, said in ((0, "HTTP/1.0 503 X"), (0, "closed"), (1, "")):
            self.assertIn("gets no data from the tool server, or cannot be asked", self.run_it(["exec deployment/advisor ", code, said], code=1))
        self.assertIn("the address cannot be read", self.run_it(["get route advisor -n dust-app -o jsonpath", 0, ""], code=1))

    def test_the_groups(self):
        out = self.run_it(script="groups.sh", DUST_VIEWERS="jane@example.com, omar ,omar", DUST_PRESENTERS="")
        self.assertEqual({("Group", "dust-viewers"): ["jane@example.com", "omar"], ("Group", "dust-presenters"): []}, {k: o["users"] for k, o in self.made.items()})
        self.assertIn("dust-viewers: 2 people", out)
        self.assertIn("dust-presenters: nobody. Fill in DUST_PRESENTERS", out)
        self.assertNotRegex(out, "jane|omar")
        self.run_it(script="groups.sh")
        self.assertEqual([[], []], [o["users"] for o in self.made.values()])
        for bad in ("a,,b", "a,", ",", "system:anonymous", "kube:admin", "a/b", "a%b", "a b", "..", "~"):
            for setting in ("DUST_VIEWERS", "DUST_PRESENTERS"):
                self.assertIn(setting + ": name ", self.run_it(script="groups.sh", code=1, **{setting: bad}))
                self.assertEqual([], self.calls)
        for answer in ([0, "there "], [1, "forbidden"]):
            self.assertIn("Nothing is changed", self.run_it(["get group.user.openshift.io/dust-presenters", *answer], script="groups.sh", code=1))
            self.assertEqual([], self.writes)


class Status(unittest.TestCase):
    """scripts/status.sh with a fake oc. The part of the key: ModelKeyRun."""
    POD = "maas-default-gateway-1"
    CLIENT = "system:serviceaccount:dust-model:dust-model-client"
    REFS = "models-as-a-service/dust-main models-as-a-service/dust-second "
    KEY = ["gateway key: active", "model list: given", "name dust-main: listed", "name dust-second: listed"]
    CALLS = ["call dust-main: tool", "call dust-second: tool"]

    def run_it(self, *state, args=(), key="", code=0):
        key = key or "\n".join(["  check: ok: not a line of its own"] + ["ok: " + x for x in self.KEY + (self.CALLS if "--call" in args else [])])
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d)
        os.mkdir(d + "/scripts")
        for name in ("status.sh", "outside.sh", "ready.sh", "answers.sh", "cluster-api.sh", "closed.sh"):
            shutil.copy(os.path.join(ROOT, "scripts", name), d + "/scripts")
        with open(d + "/scripts/model-key.sh", "w") as f:
            f.write("#!/bin/sh\necho \"$@\" >> '%s/key'\ncat <<'X'\n%s\nX\n%s\n" % (d, key, "exit 1" if key.startswith("FAILED") else ""))
        for name, text in (("oc", FAKE), ("python3", '#!/bin/sh\nexec "%s" "$@"\n' % sys.executable)):
            with open(d + "/" + name, "w") as f:
                f.write(text)
            os.chmod(d + "/" + name, 0o755)
        os.chmod(d + "/scripts/model-key.sh", 0o755)
        gateway = Gateway()
        with open(d + "/state.json", "w") as f:
            json.dump(list(state) + [["get application ", 0, "there Succeeded"], ["get clusterrolebindings", 0, "clusterrolebinding/dust-guard"], ["get route advisor ", 0, "route/advisor"], SERVERS, ["get networkpolicies", 0, "advisor\nsign-in\nmodel-key\n"], ["get networkpolicy ", 0, "there    " + " ".join(RANGES) + " "], ["exec deployment/advisor ", 0, "HTTP/1.0 200 OK\r"],
                                     ["get services", 0, gateway.services()], ["get routes", 0, gateway.routes("other")], ["get pods .*gateway-name", 0, self.POD + "\n"],
                                     ["exec -n", 0, "wasmcustom.kuadrant.configs: 1"], ["get configmap dust-models", 0, "there dust-main dust-second"],
                                     ["get maas(authpolicies|subscriptions)", 0, "there %s||%s" % (self.CLIENT, self.REFS)], ["status.phase}/", 0, "there Ready/"], ["^oc get ", 0, "there True"]], f)
        r = subprocess.run(["bash", d + "/scripts/status.sh", *args], env={"PATH": d + ":/usr/bin:/bin"}, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, universal_newlines=True, timeout=60)
        with open(d + "/calls") as f:
            calls = [json.loads(line)["args"] for line in f]
        self.assertEqual([], [c for c in calls if not c.startswith(("get ", "exec -n", "exec deployment/advisor "))], "it only reads")
        self.calls = calls
        self.key = ""
        if os.path.exists(d + "/key"):
            with open(d + "/key") as f:
                self.key = f.read().strip()
        self.assertEqual(code, r.returncode, r.stdout)
        return r.stdout

    def test_all_is_well(self):
        out = self.run_it()
        self.assertNotIn("PROBLEM", out)
        self.assertNotIn("not a line of its own", out)
        self.assertIn("ok       the advisor service answers with data of the tool server", out)
        self.assertIn("ok       the dashboard has an address", out)
        self.assertIn("ok       no other network policies are in dust-app", out)
        for what in ("advisor service", "Jobs of the key in dust-app", "Jobs of the key in dust-model"):
            self.assertIn("ok       %s: may reach the servers of the cluster's API" % what, out)
        self.assertIn("No model was called", out)
        self.assertIn("not at a question asked in the dashboard", out)
        self.assertEqual("status", self.key)
        self.assertNotIn("No model was called", self.run_it(args=("--call",)))
        self.assertEqual("status call", self.key)
        self.assertNotIn("Install\n", self.run_it(["get clusterrolebindings", 0, "clusterrolebinding/dust-installer-gateway"], args=("--installing",)))

    def test_each_problem_is_named(self):
        gateway = Gateway()
        for state, message in ((["get application dust-gateway", 0, "there Failed"], "application dust-gateway: Failed"), (["get clusterrolebindings", 0, "x/dust-installer-base\nx/dust-installer-again\nx/dust-installer-other\nx/my-dust-installer-gateway"], "clusterrolebinding dust-installer-base dust-installer-again\n"),
                               (["get datasciencecluster .*\"Ready\"", 0, "there False"], "OpenShift AI: False"), (["get modelreg", 0, ""], "model registry: not there"), (["get deployment showroom", 0, "there False"], "guide: False"), (["get route advisor ", 0, ""], "the dashboard has no address"),
                               (["get deployment sign-in", 0, "there False"], "sign-in proxy: False"), (["get networkpolicies", 0, "advisor\nmine\ntools\nyours\n"], "somebody in without a sign-in: mine yours\n"),
                               (["get networkpolicy advisor", 0, "there  192.0.2.11/32 "], "advisor service: the cluster's API has other addresses than at the install, so it cannot be asked. Run ./install.sh --step demo"),
                               (["get networkpolicy model-key -n dust-model", 0, "there  192.0.2.11/32 192.0.2.13/32 "], "Jobs of the key in dust-model: the cluster's API has other addresses"), (["get networkpolicy model-key -n dust-app", 0, ""], "Jobs of the key in dust-app: its network policy is not there. Run ./install.sh --step secrets"),
                               (["get gateway", 0, "there False"], "gateway: False"), (["get kuadrant", 0, "there False"], "Kuadrant (the policies): False"), (["get deployment authorino", 0, ""], "Authorino (the key check): not there"),
                               (["get deployment maas-postgres", 0, "there False"], "database of the keys: False"), (["ModelsAsAServiceReady", 0, "there False"], "Models-as-a-Service: False"),
                               (["get routes", 0, gateway.routes(gateway.NAME)], "can be reached from outside"), (["get pods", 0, ""], "the gateway has no pod"),
                               (["exec -n", 0, "wasmcustom.kuadrant.configs: 0\n"], "oc delete pod %s -n openshift-ingress" % self.POD),
                               (["get configmap dust-models", 0, ""], "the models are not set up"), (["get externalmodels.* dust-second", 0, "there Pending/False"], "externalmodels dust-second: Pending/False"), (["get maasmodelrefs.* dust-main", 0, ""], "maasmodelrefs dust-main: not there"),
                               (["get externalmodels.* dust-main", 0, "there Ready/False"], "externalmodels dust-main: Ready/False"), (["get externalmodels.* dust-main", 0, "there Failed/True"], "externalmodels dust-main: Failed/True"),
                               (["get maasauthpolicies", 0, ""], "policy: not there"), (["get maassubscriptions", 0, ""], "subscription: not there"),
                               (["get maasauthpolicies", 0, "there %s||models-as-a-service/dust-main " % self.CLIENT], "policy: does not name dust-second"),
                               (["get maassubscriptions", 0, "there %s||%s" % (self.CLIENT, self.REFS.replace("second", "second-2"))], "subscription: does not name dust-second"),
                               (["get maasauthpolicies", 0, "there %s||%s" % (self.CLIENT, self.REFS.replace("models-as-a-service/dust-main", "elsewhere/dust-main"))], "policy: does not name dust-main"),
                               (["get maasauthpolicies", 0, "there system:serviceaccount:dust-model:default||" + self.REFS], "policy: set for other accounts"),
                               (["get maassubscriptions", 0, "there %s x||%s" % (self.CLIENT, self.REFS)], "subscription: set for other accounts"),
                               (["get maasauthpolicies", 0, 'there %s|{"name":"system:authenticated"}|%s' % (self.CLIENT, self.REFS)], "policy: set for other accounts"),
                               (["get maasauthpolicies", 0, "there ||" + self.REFS], "policy: set for other accounts")):
            out = self.run_it(state, code=1)
            self.assertIn(message, out)
            self.assertEqual(1, out.count("PROBLEM"), out)
        self.assertIn("PROBLEM  there is no gateway key", self.run_it(key="PROBLEM: there is no gateway key", code=1))
        self.assertIn("PROBLEM  advisor service: False", self.run_it(["get deployment advisor", 0, "there False"], code=1))

    def test_the_two_services(self):
        self.assertIn("PROBLEM  tool server: not there. Run ./install.sh --step demo", self.run_it(["get deployment tools ", 0, ""], code=1))
        for said, code, word in (("HTTP/1.0 503 Service Unavailable", 1, "PROBLEM "), ("closed", 1, "PROBLEM "), ("nothing", 1, "PROBLEM "), ("", 2, "unknown ")):
            self.assertRegex(self.run_it(["exec deployment/advisor ", 0, said], code=code), word + r" .*from the tool server")
        self.assertRegex(self.run_it(["exec deployment/advisor ", 1, "forbidden"], code=2), "unknown .*it cannot be asked")
        self.assertIn("unknown  address of the dashboard", self.run_it(["get route advisor ", 1, "forbidden"], code=2))

    def test_what_cannot_be_read_is_unknown(self):
        for what in ("get networkpolicies", "get networkpolicy advisor", "get endpointslices", "get application dust ", "get clusterrolebindings", "get datasciencecluster .*\"Ready\"", "get deployment advisor", "get kuadrant", "get services", "get routes", "get pods", "exec -n", "get configmap dust-models", "get externalmodels.* dust-main", "get maasauthpolicies"):
            out = self.run_it([what, 1, "forbidden"], code=2)
            self.assertIn("unknown ", out)
            self.assertNotIn("PROBLEM", out)
        self.assertIn("unknown  gateway key: FAILED: Job model-key", self.run_it(key="FAILED: Job model-key in dust-app from another run is not finished", code=2))

    def test_no_clear_answer_is_unknown(self):
        for state in (["get kuadrant", 0, "there "], ["get kuadrant", 0, "there Unknown"], ["get application dust ", 0, "there "], ["get externalmodels.* dust-main", 0, "there /"], ["get maasmodelrefs.* dust-main", 0, "there /Unknown"],
                      *(["exec -n", 0, text] for text in ("", "other.configs: 1", "x.wasmcustom.kuadrant.configs: 1", "wasmcustom.kuadrant.configs_old: 1", "wasmcustom.kuadrant.configs: many", "wasmcustom.kuadrant.configs: 1\nwasmcustom.kuadrant.configs: 0"))):
            out = self.run_it(state, code=2)
            self.assertEqual((1, 0), (out.count("unknown "), out.count("PROBLEM")), out)
            self.assertNotIn("delete pod", out)
        every = self.KEY + self.CALLS
        for gone in every:   # each check that was asked for must have said ok
            out = self.run_it(args=("--call",), key="\n".join("ok: " + x for x in every if x != gone), code=2)
            self.assertEqual(["unknown  %s: the check gave no result" % gone.split(":")[0]], re.findall("unknown .*", out))
        self.assertIn("unknown  gateway key: the check gave no result", self.run_it(key="something else", code=2))
        self.assertIn("unknown  gateway key: the check gave no result", self.run_it(key="\n".join(["  state: ok: gateway key: x"] + ["ok: " + x for x in self.KEY[1:]]), code=2))

    def test_what_oc_makes_of_the_questions(self):
        """The real oc on local files, one object at a time: what the answers above look like."""
        def ask(question, thing):
            with tempfile.TemporaryDirectory() as d:
                with open(d + "/x.json", "w") as f:
                    json.dump({"apiVersion": "example.com/v1", "kind": "Any", "metadata": {"name": "x"}, **thing}, f)
                r = subprocess.run([shutil.which("oc"), "label", "--local", "-f", d + "/x.json", "x=y", "-o", "jsonpath=" + question],
                                   env={"PATH": "/usr/bin:/bin", "HOME": d, "KUBECONFIG": d + "/nowhere"}, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, universal_newlines=True)
                return r.stdout
        self.run_it()
        found = lambda start: next(c for c in self.calls if c.startswith("get " + start)).split("-o jsonpath=")[1]
        spec = importlib.util.spec_from_file_location("model_objects", os.path.join(ROOT, "scripts/model-objects.py"))
        m = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(m)
        made = {o["kind"]: o for o in m.objects({**ModelSetup.ENV, **ModelSetup.SECOND})}
        for kind, start in (("MaaSAuthPolicy", "maasauthpolicies"), ("MaaSSubscription", "maassubscriptions")):
            self.assertEqual("there %s||%s" % (self.CLIENT, self.REFS), ask(found(start), {"spec": made[kind]["spec"]}))
        self.assertRegex(ask(found("maasauthpolicies"), {"spec": {"subjects": {"groups": [{"name": "g"}]}}}), r"^there \|.*g.*\|$")
        for start, good in (("kuadrant ", "there True"), ("externalmodels", "there Ready/True")):
            self.assertEqual(good, ask(found(start), {"status": {"phase": "Ready", "conditions": [{"type": "Other", "status": "False"}, {"type": "Ready", "status": "True"}]}}))
        self.assertEqual("there ", ask(found("kuadrant "), {}))
        self.assertEqual("there /", ask(found("externalmodels"), {}))
        self.assertEqual("there True", ask(found("datasciencecluster").replace(".items[*]", ".spec.items[*]"), {"spec": {"items": [{"status": {"conditions": [{"type": "Ready", "status": "True"}]}}]}}))
        self.assertEqual("", ask(found("datasciencecluster").replace(".items[*]", ".spec.items[*]"), {"spec": {"items": []}}))

    def test_no_model(self):
        self.assertIn("not yet  no model is set", self.run_it(["get configmap dust-models", 0, "there "]))
        self.assertEqual("", self.key)


class Public(unittest.TestCase):
    """scripts/test/public-test.py on a repository made here. The findings are put together here, so that this file has none."""
    ENV = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}   # an author that is set here would win over -c
    FOUND = {"private key": "-----BEGIN RSA " + "PRIVATE KEY-----", "key of a model service": "sk-" + "or-v1-0a1b2c3d4e5f", "token of a Git host": "ghp_" + "a1" * 18, "key of a cloud": "AKIA" + "ABCDEFGH12345678",
             "token of a chat service": "xoxb-" + "1234567890-ab", "token of OpenShift": "sha256~" + "Ab1" * 14, "signed token": "eyJ" + "hbGciOiJSUzI1NiJ9." + "eyJ" + "zdWIiOiIxMjM0In0", "sign-in in an address": "https://me:" + "pw1@host.invalid/x",
             "password or key in a setting": "PROVIDER_KEY=" + "qwertyuiop", "address of a model service": "PROVIDER_ENDPOINT=" + "https://models.real-service.net/v1", "local path": "/Users/" + "somebody/work", "private address": "10." + "20.30.40", "e-mail address": "me@" + "company.com", "address of a cluster": "https://console.apps." + "real-cluster.net"}

    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir)
        spec = importlib.util.spec_from_file_location("public_test", os.path.join(ROOT, "scripts/test/public-test.py"))
        self.m = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.m)
        self.expected, = self.m.AUTHORS
        self.m.AUTHORS = {hashlib.sha256(b"t <t@example.com>").hexdigest()}
        self.git("init", "-q", "-b", "main")
        self.put("a.txt", "fine: sk-test-0123456789ab, noreply@anthropic.com, me@example.com, https://x.apps.example.com, 11.20.30.40\n")

    def git(self, *a):
        subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.com", "-C", self.dir, *a], check=True, stdout=subprocess.PIPE, env=self.ENV)

    def put(self, name, text, message="more"):
        with open(self.dir + "/" + name, "w") as f:
            f.write(text)
        self.git("add", "-A")
        self.git("commit", "-qm", message)

    def test_every_kind_is_found_and_never_shown(self):
        self.assertEqual(([], []), tuple(self.m.scan(self.dir)[:2]))
        self.assertEqual({*self.m.KINDS, *self.m.SETTINGS}, set(self.FOUND))
        for kind, text in self.FOUND.items():
            with open(self.dir + "/new.txt", "w") as f:   # not committed yet
                f.write("one\nx = " + text + "\n")
            findings = self.m.scan(self.dir)[0]
            self.assertIn("new.txt: %s, line 2" % kind, findings)
            self.assertNotIn(text, "".join(findings))

    def test_a_key_that_looks_like_nothing(self):
        """The name of the setting is enough. Put together here as well."""
        for name in ("PROVIDER_KEY", "PROVIDER_FALLBACK_KEY", "client_secret", "clientSecret", "DB_PASSWORD", "api_key", "apiKey", "ACCESS_TOKEN", "quarkus.x.api-key"):
            for form in ("%s=%s", "export %s='%s'", "%s: %s", '{"%s": "%s"}', '"{\\"%s\\": \\"%s\\"}"', "- {name: %s, value: %s}", '- name: %s\n  value: "%s"'):
                for value in ("qwertyuiop", "correct horse" if "'" in form or '"' in form else "horse", "my-secret-one", "latest", "0", "Ab/+9=="):
                    self.assertEqual(["password or key in a setting"], list(self.m.look({}, form % (name, value))), form % (name, value))
            for value in ("", "$KEY", "${KEY:-}", "$(cat file)", "%s", "<key>", "KEY", "true"):
                self.assertEqual({}, self.m.look({}, "x %s=%s\n" % (name, value)), value)   # in the middle of a line of code
        for name in ("PROVIDER_ENDPOINT", "PROVIDER_FALLBACK_ENDPOINT", "MAIN_HOST"):
            for value in ("https://granite.company.net/v1", "10." + "1.2.3:8443", "https://example.com.company.net", "https://company.net/example.com", "myexample.com"):
                self.assertEqual(["address of a model service"], list(self.m.look({}, "%s=%s" % (name, value))), value)
            for value in ("", "https://model.example.com/v1", "second.example.com", "https://a.example:8443/v1", "$HOST"):
                self.assertEqual({}, self.m.look({}, "%s=%s\n" % (name, value)), value)

    def test_every_key_that_the_installer_takes_is_found(self):
        """The whole line counts, whatever is in it. The same lines go through the installer's own reading."""
        with open(os.path.join(ROOT, "install.sh")) as f:
            text = f.read()
        self.assertIn("\nexport LC_ALL=C ", text)
        reading = 'export LC_ALL=C; die() { echo "$*"; exit 1; }\n' + text[text.index('NAMES="REPO_URL'):text.index('SETTINGS="${INSTALL_ENV')]
        values = ["$" + "abC1234Abcdefg", "{" + "AbcD321xyz}", "," + "aBcdef12345", "abc(" + "def)ghi", "true", "KEY", "%s", "$(x)", ")", "'", "=", "#x", "x;y", "[a", "SENTINEL", "0123456789abcdef"]
        for name in ("PROVIDER_KEY", "PROVIDER_FALLBACK_KEY"):
            for value in values:
                for form in ("%s", '"%s"', "'%s'", "%s \r"):
                    line = name + "=" + form % value + "\n"
                    if form != "'%s'" or value != "'":
                        with open(self.dir + "/env", "w", newline="") as f:
                            f.write(line)
                        os.chmod(self.dir + "/env", 0o600)
                        r = subprocess.run(["bash", "-c", reading + 'read_settings "$1"; printf %s "${!2}"', "x", self.dir + "/env", name], stdout=subprocess.PIPE, universal_newlines=True)
                        self.assertEqual((0, value), (r.returncode, r.stdout), line)
                    for before in ("", "# ", "export ", "A=b\n\n"):
                        found = self.m.look({}, before + line)
                        self.assertEqual({"password or key in a setting": {1 + before.count("\n")}}, {k: set(v) for k, v in found.items()}, before + line)
            for empty in ("", " ", '""', "''", "\r"):
                self.assertEqual({}, self.m.look({}, "%s=%s\nPROVIDER_MODEL=m\n" % (name, empty)))
        os.remove(self.dir + "/env")
        self.put("env", name + "=" + values[0] + "\n")
        os.remove(self.dir + "/env")
        self.git("add", "-A")
        self.git("commit", "-qm", "gone")
        findings, = self.m.scan(self.dir)[0]
        self.assertRegex(findings, r"^env in history \(\w+\): password or key in a setting, line 1$")

    def test_a_name_that_is_a_finding_is_not_printed(self):
        """In the whole output, also of a file that is not committed, a deleted one, an archive, a branch and a tag."""
        key = "sk-" + "or-v1-0a1b2c3d4e5f"
        out = lambda *env: subprocess.run([sys.executable, self.dir + "/scripts/test/public-test.py"], env={"PATH": os.environ["PATH"], **dict(env)}, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, universal_newlines=True)
        os.makedirs(self.dir + "/scripts/test")
        with open(os.path.join(ROOT, "scripts/test/public-test.py")) as f, open(self.dir + "/scripts/test/public-test.py", "w") as g:
            g.write(f.read().replace(self.expected, *self.m.AUTHORS))
        self.git("add", "-A")
        self.git("commit", "-qm", "the test")
        r = out()
        self.assertEqual((0, True), (r.returncode, "0 findings" in r.stdout), r.stdout)
        for make, places in ((lambda: open(self.dir + "/" + key + ".log", "w").close(), ["file number "]), (lambda: self.put("b.txt", "b"), ["file number ", "a path in commit ", "a path of object "]),
                             (lambda: (os.remove(self.dir + "/" + key + ".log"), self.git("add", "-A"), self.git("commit", "-qm", "gone")), ["a path in commit ", "a path of object "]),
                             (lambda: self.git("branch", "x/" + key), ["name number "]), (lambda: self.git("tag", "-am", "a tag", "v-" + key), ["name number ", "name in tag "])):
            make()
            r = out()
            self.assertEqual(1, r.returncode, r.stdout)
            self.assertNotIn(key, r.stdout)
            for place in places:
                self.assertRegex(r.stdout, "FOUND " + place + ".*key of a model service, in the name itself")
        self.assertRegex(r.stdout, "logs: a path of object")
        with open(self.dir + "/words", "w") as f:
            f.write("Somebody(\n")
        r = out(("PRIVATE_WORDS", self.dir + "/words"))
        self.assertEqual((1, "private word 1 is not a regular expression\n"), (r.returncode, r.stdout))

    def test_a_wrong_author(self):
        """As author, committer or tagger, also in an older commit, on another branch, and when only the address differs."""
        def commit(**who):
            env = {"GIT_%s_%s" % (role.upper(), part): v for role, (name, mail) in who.items() for part, v in (("NAME", name), ("EMAIL", mail))}
            subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.com", "-C", self.dir, "commit", "-q", "--allow-empty", "-m", "x"], check=True, env={**self.ENV, **env})
            return subprocess.check_output(["git", "-C", self.dir, "rev-parse", "HEAD"], universal_newlines=True)[:10]
        self.git("checkout", "-q", "-b", "side")
        want = ["commit %s: the author is not the expected one" % commit(author=("t", "t@machine.example.com")), "commit %s: the committer is not the expected one" % commit(committer=("T", "t@example.com"))]
        both = commit(author=("t", "me@example.com"), committer=("t", "me@example.com"))
        want += ["commit %s: the %s is not the expected one" % (both, role) for role in ("author", "committer")]
        commit()
        self.git("checkout", "-q", "main")
        self.assertEqual(sorted(want), self.m.scan(self.dir)[0])
        self.assertNotIn("machine", "".join(self.m.scan(self.dir)[0]))
        self.git("branch", "-D", "side")
        self.git("tag", "-am", "fine", "v1")
        self.assertEqual([], self.m.scan(self.dir)[0])
        subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=me@example.com", "-C", self.dir, "tag", "-am", "x", "v2"], check=True, env=self.ENV)
        found, = self.m.scan(self.dir)[0]
        self.assertRegex(found, r"^tag \w{10}: the tagger is not the expected one$")
        self.git("tag", "-d", "v2")
        head = subprocess.check_output(["git", "-C", self.dir, "rev-parse", "HEAD"], universal_newlines=True).strip()
        tag = subprocess.run(["git", "-C", self.dir, "hash-object", "-t", "tag", "-w", "--literally", "--stdin"], input="object %s\ntype commit\ntag v3\n\nx\n" % head, check=True, stdout=subprocess.PIPE, universal_newlines=True).stdout.strip()
        self.git("update-ref", "refs/tags/v3", tag)
        self.assertEqual(["tag %s: the tagger is not the expected one" % tag[:10]], self.m.scan(self.dir)[0], "no tagger at all")

    def test_links_are_not_followed(self):
        with tempfile.TemporaryDirectory() as other:
            with open(other + "/x.txt", "w") as f:
                f.write(self.FOUND["key of a model service"])
            os.symlink(other + "/x.txt", self.dir + "/link")
            os.mkdir(self.dir + "/d")
            self.put("d/x.txt", "fine")
            shutil.rmtree(self.dir + "/d")
            os.symlink(other, self.dir + "/d")
            self.assertEqual([], self.m.scan(self.dir)[0])
            os.symlink(self.FOUND["local path"], self.dir + "/link2")
            self.assertEqual(["link2: local path, line 1"], self.m.scan(self.dir)[0])

    def test_what_was_deleted_or_is_on_another_branch_is_found(self):
        key = self.FOUND["key of a model service"]
        self.put("gone.txt", "gone " + key)
        os.remove(self.dir + "/gone.txt")
        self.git("add", "-A")
        self.git("commit", "-qm", "message with " + key)
        self.git("checkout", "-q", "-b", "side")
        self.put("side.txt", key)
        self.git("tag", "-am", "tag with " + key, "v1")
        self.git("checkout", "-q", "main")
        self.git("branch", "-D", "side")   # the tag still holds it
        findings = "\n".join(self.m.scan(self.dir)[0])
        for where in ("gone.txt in history", "side.txt in history", "message of commit", "message of tag"):
            self.assertIn(where, findings)

    def test_private_words_and_files_to_look_at(self):
        self.put("Secretproject.log", "about SecretProject")
        self.put("copy.log", "about SecretProject")
        findings, big, _, _ = self.m.scan(self.dir, ["secretproject"])
        self.assertEqual(6, len(findings), findings)   # the content of two files and of one object, and the name now, in the commit and of the object
        self.assertTrue(all("private word 1" in f and "about" not in f and "project" not in f.lower() for f in findings + big if "private" in f))
        self.assertEqual(1, len(big))


class Showroom(unittest.TestCase):
    """scripts/showroom.sh with a fake oc, and the files of the guide."""
    ENV = {"REPO_URL": "https://git.example.com/dust.git", "REPO_COMMIT": COMMIT, "CLUSTER_DOMAIN": "apps.example.test"}

    def run_it(self, *state, code=0, **env):
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d)
        for name, text in (("oc", FAKE), ("python3", '#!/bin/sh\nexec "%s" "$@"\n' % sys.executable)):
            with open(d + "/" + name, "w") as f:
                f.write(text)
            os.chmod(d + "/" + name, 0o755)
        with open(d + "/state.json", "w") as f:
            json.dump(list(state) + [["get route showroom ", 0, "showroom.example.test"]], f)
        r = subprocess.run(["bash", os.path.join(ROOT, "scripts/showroom.sh")], env={"PATH": d + ":" + os.environ["PATH"], **self.ENV, **env}, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, universal_newlines=True, timeout=60)
        self.calls = []
        if os.path.exists(d + "/calls"):
            with open(d + "/calls") as f:
                self.calls = [json.loads(line) for line in f]
        self.assertEqual(code, r.returncode, r.stdout)
        return r.stdout

    def made(self):
        text = next(c["stdin"] for c in self.calls if c["args"].startswith("apply"))
        self.assertNotIn("@REPO", text)
        return {(d["kind"], d["metadata"]["name"]): d for d in yaml.safe_load_all(text)}

    def test_who_gets_in(self):
        self.assertIn("the guide: https://showroom.example.test", self.run_it())
        made = self.made()
        for d in made.values():
            self.assertEqual("dust-install", d["metadata"]["labels"]["app.kubernetes.io/managed-by"])
        self.assertFalse([k for k, _ in made if k.startswith("ClusterRole")])
        self.assertEqual(["dust-viewers", "dust-presenters"], [s["name"] for s in made["RoleBinding", "showroom-reader"]["subjects"]])
        pod = made["Deployment", "showroom"]["spec"]["template"]["spec"]
        sign_in = next(c for c in pod["containers"] if c["name"] == "sign-in")
        self.assertIn("ose-oauth-proxy-rhel9:v4.22@", sign_in["image"])
        for c in pod["initContainers"] + pod["containers"]:
            if "/dust-install/" not in c["image"]:   # our own, built by the install
                self.assertRegex(c["image"], "@sha256:[0-9a-f]{64}$")
        sar, = [json.loads(a.split("=", 1)[1]) for a in sign_in["args"] if a.startswith("--openshift-sar=")]
        rule, = made["Role", "showroom-reader"]["rules"]
        self.assertEqual(("dust-showroom", rule["resources"][0], rule["verbs"][0]), (sar["namespace"], sar["resource"], sar["verb"]))
        port = sign_in["ports"][0]["containerPort"]
        self.assertEqual(port, made["Service", "showroom"]["spec"]["ports"][0]["targetPort"])
        policy = made["NetworkPolicy", "showroom"]["spec"]
        self.assertEqual(({}, [port]), (policy["podSelector"], [p["port"] for p in policy["ingress"][0]["ports"]]), "the other ports have no sign-in")
        # TLS from the router to the proxy, with the certificate of the cluster for its Service, as for the advisor
        args = " ".join(sign_in["args"])
        self.assertIn(" --http-address= --https-address=:%d --tls-cert /tls/tls.crt --tls-key /tls/tls.key " % port, args + " ")
        self.assertEqual({"path": "/oauth/healthz", "port": port, "scheme": "HTTPS"}, sign_in["readinessProbe"]["httpGet"])
        self.assertEqual("showroom-tls", made["Service", "showroom"]["metadata"]["annotations"]["service.beta.openshift.io/serving-cert-secret-name"])
        self.assertIn({"name": "tls", "secret": {"secretName": "showroom-tls"}}, pod["volumes"])
        self.assertIn({"name": "tls", "mountPath": "/tls", "readOnly": True}, sign_in["volumeMounts"])
        route = made["Route", "showroom"]["spec"]
        self.assertEqual(("reencrypt", "Redirect", made["Service", "showroom"]["spec"]["ports"][0]["name"]), (route["tls"]["termination"], route["tls"]["insecureEdgeTerminationPolicy"], route["port"]["targetPort"]))
        self.assertNotIn("destinationCACertificate", route["tls"])
        for c in pod["initContainers"] + pod["containers"]:
            self.assertEqual({"allowPrivilegeEscalation": False, "capabilities": {"drop": ["ALL"]}}, c["securityContext"])

    def test_the_guide_comes_from_the_one_commit(self):
        """Runs the first container against a local repository in which the branch has moved on."""
        self.run_it()
        source = self.made()["Deployment", "showroom"]["spec"]["template"]["spec"]["initContainers"][0]
        env = {e["name"]: e["value"] for e in source["env"]}
        self.assertEqual(self.ENV, {k: v for k, v in env.items() if not k.startswith("THEME")})
        self.assertRegex(env["THEME_URL"], r"/download/v[0-9.]+/ui-bundle\.zip$")
        self.assertRegex(env["THEME_SHA256"], "^[0-9a-f]{64}$")
        with tempfile.TemporaryDirectory() as d:
            for name in ("origin", "work", "config", "cookie"):
                os.mkdir(d + "/" + name)
            git = lambda *a: subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.com", "-C", d + "/origin", *a], check=True, stdout=subprocess.PIPE, universal_newlines=True).stdout.strip()
            git("init", "-q")
            git("config", "uploadpack.allowReachableSHA1InWant", "true")
            shutil.copytree(os.path.join(ROOT, "showroom"), d + "/origin/showroom")
            git("add", ".")
            git("commit", "-qm", "reviewed")
            commit = git("rev-parse", "HEAD")
            with open(d + "/origin/showroom/ui-config.yml", "w") as f:
                f.write("later")
            git("commit", "-qam", "later")
            script = re.sub(r"(?<![\w@])/(work|config|cookie)\b", d + r"/\1", source["args"][0])
            os.mkdir(d + "/bin")
            def fake(name, text):
                with open(d + "/bin/" + name, "w") as f:
                    f.write("#!/bin/sh\n" + text)
                os.chmod(d + "/bin/" + name, 0o755)
            download = 'while [ "$1" != -o ]; do shift; done; printf %s > "$2"\n'
            fake("curl", download % "theme")
            env["THEME_SHA256"] = hashlib.sha256(b"theme").hexdigest()
            def run(commit):
                shutil.rmtree(d + "/work/repo", ignore_errors=True)
                return subprocess.run(["bash", "-c", script], env={**env, "PATH": d + "/bin:" + os.environ["PATH"], "REPO_URL": d + "/origin", "REPO_COMMIT": commit}, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, universal_newlines=True)
            r = run(commit)
            self.assertEqual((0, ""), (r.returncode, r.stdout))
            with open(d + "/config/ui-config.yml") as f:
                tabs = yaml.safe_load(f)["tabs"]
            self.assertTrue(all(t["url"].endswith(".apps.example.test") and t["external"] is True for t in tabs), tabs)
            self.assertEqual(32, os.path.getsize(d + "/cookie/secret"))   # a size the proxy takes
            self.assertNotEqual(0, run("HEAD").returncode)
            for name, text, message in (("curl", download % "other", "not the one that was expected"), ("curl", "exit 22\n", "cannot be downloaded")):
                fake(name, text)
                r = run(commit)
                self.assertEqual(1, r.returncode)
                self.assertIn(message, r.stdout)
            fake("curl", download % "theme")
            for text in ("exit 1\n", "echo short\n", "echo 12345678901234567890123456789012; exit 1\n", "exit 0\n"):   # no good secret for the cookie
                fake("openssl", text)
                self.assertNotEqual(0, run(commit).returncode, text)

    def test_the_files_of_the_guide(self):
        read = lambda name: open(os.path.join(ROOT, "showroom", name))
        with read("site.yml") as f:
            site = yaml.safe_load(f)
        self.assertEqual({"bundle": {"url": "./ui-bundle.zip"}}, site["ui"], "the checked file, and no scripts from outside")
        self.assertEqual(["./.."], [s["url"] for s in site["content"]["sources"]])
        with read("ui-config.yml") as f:
            config = yaml.safe_load(f)
        pages = [m["name"] for m in config["antora"]["modules"]]
        self.assertEqual(sorted(pages), sorted(n[:-5] for n in os.listdir(os.path.join(ROOT, "showroom/content/modules/ROOT/pages"))))
        with read("content/modules/ROOT/nav.adoc") as f:
            self.assertEqual(pages, re.findall(r"xref:([\w-]+)\.adoc", f.read()))
        with read("content/modules/ROOT/attachments/slides.html") as f:
            slides = f.read()
        self.assertNotRegex(slides, r"(?i)<script|https?://", "the slides load nothing")
        linked = set()
        for name in pages:
            with read("content/modules/ROOT/pages/%s.adoc" % name) as f:
                text = f.read()
            self.assertLessEqual(set(re.findall(r"xref:([\w-]+)\.adoc", text)), set(pages), name)
            linked |= set(re.findall(r"xref:attachment\$slides\.html#(\w+)\[", text))
        self.assertEqual(linked, set(re.findall(r'<section id="(\w+)"', slides)), "each slide is linked, and each link has its slide")
        with read("nginx.conf") as f:
            conf = f.read()
        self.assertEqual({"http://127.0.0.1:8080"}, set(re.findall(r"proxy_pass (\S+);", conf)))
        self.assertEqual(conf.count("{"), conf.count("}"))

    def test_what_stops_it(self):
        for name in ("namespace/dust-showroom", "deployment.apps/showroom", "route.route.openshift.io/showroom", "rolebinding.rbac.authorization.k8s.io/dust-showroom-image -n dust-install"):
            self.assertIn("Nothing is changed", self.run_it(["get " + name.replace(" -n", " +-n"), 0, "there somebody"], code=1))
            self.assertFalse([c for c in self.calls if c["args"].startswith("apply")])
        for env in ({"REPO_COMMIT": "main"}, {"REPO_URL": "http://git.example.com/x"}, {"CLUSTER_DOMAIN": "a|b"}):
            self.run_it(code=1, **env)
            self.assertEqual([], self.calls)
        out = self.run_it(["rollout status", 1, "timed out"], ["logs ", 0, "GET /oauth/callback?code=SENTINEL"], ["get pods", 0, "  antora: Error 1\n"], code=1)
        self.assertIn("antora: Error 1", out)
        self.assertNotIn("SENTINEL", out)
        self.assertFalse([c for c in self.calls if c["args"].startswith("logs")], "a log can hold parts of a sign-in")
        self.assertIn("the guide is not up", out)


class Gateway(unittest.TestCase):
    """scripts/gateway-enable.sh with a fake oc, and the files it applies."""
    PASSWORD = "0123456789abcdef" * 3
    DSC = json.dumps({"spec": {"components": {"aigateway": {"managementState": "Managed"}}}, "status": {"conditions": []}})
    CA = "/etc/ssl/certs/openshift-service-ca"
    WRITES = ("apply", "create", "replace", "patch", "delete", "annotate", "set ", "label")

    def run_it(self, state=(), script="gateway-enable.sh", bash=(), secret=False, late=None, limit="3200", first=None):
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d)
        fake = FAKE
        if late:   # an answer that changes when Models-as-a-Service goes on
            fake = FAKE.replace("for pattern, code", "if args.startswith(%r) and 'patch datasciencecluster' in open(here + '/calls').read():\n    print(%r); sys.exit(0)\nfor pattern, code" % late, 1)
        for name in ("oc", "sleep", "openssl"):
            with open(d + "/" + name, "w") as f:
                f.write(fake)
        with open(d + "/python3", "w") as f:
            f.write('#!/bin/sh\nexec "%s" "$@"\n' % sys.executable)
        for name in os.listdir(d):
            os.chmod(d + "/" + name, 0o755)
        with open(d + "/state.json", "w") as f:
            json.dump(list(state) + [
                ["openssl rand", 0, self.PASSWORD + "\n"],
                ["get crd authorinos", 0, ""], ["get crd", 0, "v2"],
                ["get secret maas-postgres .*data.password", 0, base64.b64encode(self.PASSWORD.encode()).decode() if secret else ""],
                ["get secret maas-db-config -n .* -o name", 0, "secret/maas-db-config" if secret else ""],
                ["get services -n openshift-ingress", 0, self.services()], ["get routes", 0, self.routes("other-service")],
                ["get kuadrant .*Ready", 0, "True"],
                ["get deployment authorino .*mountPath", 0, "/tmp " + self.CA],
                ["get deployment authorino .*range", 0, ""], ["get deployment authorino .*SSL_CERT_FILE", 0, " ".join([self.CA + "/service-ca-bundle.crt"] * 2)],
                ["get authorino .*tls.enabled", 0, "true"], ["get secret authorino-server-cert .*ignore-not-found", 0, ""],
                ["get dscinitialization", 0, "dsci/x"], ["get datasciencecluster .*ModelsAsAServiceReady", 0, "True"],
                ["get datasciencecluster .*conditions", 0, "True/2/2"], ["get datasciencecluster .*-o json$", 0, self.DSC], ["get datasciencecluster -o", 0, "mine"]], f)
        for name, text in (first or {}).items():   # programs that come before the fake ones, with their files
            os.makedirs(d + "/first", exist_ok=True)
            with open(d + "/first/" + name, "w") as f:
                f.write(text)
            os.chmod(d + "/first/" + name, 0o755)
        r = subprocess.run(["bash", *bash, os.path.join(ROOT, "scripts", script)], env={"PATH": d + "/first:" + d + ":" + os.environ["PATH"], "password": "from-outside", "GATEWAY_LIMIT_S": limit},
                           stdout=subprocess.PIPE, stderr=subprocess.STDOUT, universal_newlines=True, timeout=60)
        self.after = {}
        for name in first or {}:
            with open(d + "/first/" + name) as f:
                self.after[name] = f.read()
        with open(d + "/calls") as f:
            self.calls = [json.loads(line) for line in f]
        self.writes = [c for c in self.calls if c["name"] == "oc" and c["args"].startswith(self.WRITES)]
        self.assertFalse(self.PASSWORD in r.stdout, "the password is in the output")
        for c in self.calls:
            self.assertFalse(self.PASSWORD in c["args"] or any(self.PASSWORD in v for v in c["env"].values()), "the password is in an argument or handed to a program")
            self.assertFalse(self.PASSWORD in c["stdin"] and '"kind":"Secret"' not in c["stdin"], "the password is written to something that is not a Secret")
        return r

    NAME = "maas-default-gateway-openshift-default"

    def services(self, *more, status=None, **spec):
        base = {"type": "ClusterIP", "selector": {"gateway.networking.k8s.io/gateway-name": "maas-default-gateway"}}
        return json.dumps({"items": [{"metadata": {"name": self.NAME}, "spec": {**base, **spec}, "status": status or {"loadBalancer": {}}},
                                     {"metadata": {"name": "router-default"}, "spec": {"type": "LoadBalancer", "selector": {"router": "default"}}}, *more]})

    def routes(self, to, *others):
        return json.dumps({"items": [{"metadata": {"name": "some-route"}, "spec": {"to": {"kind": "Service", "name": to}, "alternateBackends": [{"kind": "Service", "name": n} for n in others]}}]})

    def first(self, pattern):
        return next(i for i, c in enumerate(self.calls) if re.search(pattern, c["args"]) and c["args"].startswith(self.WRITES))

    def test_everything_in_its_order(self):
        for bash in ((), ("-x",), ("-a",)):
            r = self.run_it(bash=bash)
            self.assertEqual(0, r.returncode, r.stdout)
            order = [self.first(p) for p in ("namespaces.yaml", "gatewayclass.yaml", "create -f", "database.yaml", "gateway.yaml", "kuadrant.yaml",
                                             "annotate service authorino", "patch authorino", "set env deployment/authorino", "patch datasciencecluster")]
            self.assertEqual(sorted(order), order)
            secrets = [json.loads(c["stdin"]) for c in self.writes if '"kind":"Secret"' in c["stdin"]]
            self.assertEqual(["maas-postgres", "maas-db-config"], [s["metadata"]["name"] for s in secrets])
            self.assertEqual({"user": "maas", "password": self.PASSWORD}, secrets[0]["stringData"])
            self.assertEqual({"DB_CONNECTION_URL": "postgresql://maas:%s@maas-postgres.redhat-ai-gateway-infra.svc:5432/maas?sslmode=require" % self.PASSWORD}, secrets[1]["stringData"])
            self.assertFalse(any(c["args"].startswith("delete") for c in self.writes))

    def test_a_second_run_keeps_the_password(self):
        r = self.run_it([["get gatewayclass", 0, "openshift.io/gateway-controller/v1"], ["get kuadrant -A", 0, "kuadrant-system"],
                         ["get [a-z.0-9]+/maas-", 0, "there dust-install"]], secret=True)
        self.assertEqual(0, r.returncode, r.stdout)
        self.assertFalse([c for c in self.writes if '"Secret"' in c["stdin"] or "gatewayclass.yaml" in c["args"] or "kuadrant.yaml" in c["args"]])
        self.assertFalse([c for c in self.calls if c["name"] == "openssl"])

    def test_an_install_that_stopped_between_the_two_secrets(self):
        r = self.run_it([["get secret maas-db-config -n .* -o name", 0, ""]], secret=True)
        self.assertEqual(0, r.returncode, r.stdout)
        secret, = [json.loads(c["stdin"]) for c in self.writes if '"Secret"' in c["stdin"]]
        self.assertIn(self.PASSWORD, secret["stringData"]["DB_CONNECTION_URL"])

    def test_what_stops_before_any_change(self):
        crd = ["get crd authorinos", 0, "crd/authorinos"]
        for state, message in (([["get gateway.gateway", 0, "there "]], "gateway/maas-default-gateway in openshift-ingress was not made by this installer|gateway.gateway"),
                               ([["get networkpolicy.networking.k8s.io/maas-postgres -n redhat", 0, "there "]], "networkpolicy.networking.k8s.io/maas-postgres in redhat-ai-gateway-infra was not made"),
                               ([["get networkpolicy", 1, "forbidden"]], "cannot read networkpolicy"),
                               ([crd, ["get service authorino", 0, "their-cert"]], "its Service has certificate their-cert"),
                               ([crd, ["get authorino .*certSecretRef", 0, "their-cert"]], "it uses certificate their-cert"),
                               ([crd, ["get deployment authorino .*range.*SSL_CERT_FILE", 0, "set:/their/ca.crt"]], "it has its own SSL_CERT_FILE"),
                               ([crd, ["get deployment authorino .*range.*REQUESTS_CA", 0, "set:"]], "it has its own REQUESTS_CA_BUNDLE"),
                               ([crd, ["get secret authorino-server-cert", 0, "secret/authorino-server-cert"]], "does not belong to its Service"),
                               ([crd, ["get deployment authorino .*containers\\[\\*\\]", 0, "proxy server"]], "no container with the name authorino"),
                               ([crd, ["get service authorino", 1, "forbidden"]], "cannot read the settings of Authorino"),
                               ([["get secret/maas-db-config", 0, "there somebody"]], "maas-db-config in redhat-ai-gateway-infra was not made"),
                               ([["get deployment.apps/maas-postgres", 1, "forbidden"]], "cannot read deployment.apps/maas-postgres"),
                               ([["get gatewayclass", 0, "example.com/other"]], "belongs to example.com/other"),
                               ([["get kuadrant -A", 0, "elsewhere"]], "already in: elsewhere"),
                               ([["get kuadrant -A", 0, "kuadrant-system kuadrant-system"]], "once"),
                               ([crd, ["get authorino .*enabled", 0, "false"], ["get authpolicies", 0, "authpolicy/x"]], "use Authorino without TLS"),
                               ([crd, ["get authorino ", 1, "forbidden"]], "cannot read Authorino")):
            r = self.run_it(state)
            self.assertEqual((1, []), (r.returncode, [c["args"] for c in self.writes]), message)
            self.assertRegex(r.stdout, message)

    def test_a_lost_password_is_not_replaced(self):
        r = self.run_it([["get secret/maas-db-config pvc/maas-postgres", 0, "persistentvolumeclaim/maas-postgres"]])
        self.assertEqual(1, r.returncode)
        self.assertIn("password of the database is missing", r.stdout)
        self.assertLess(r.stdout.index("get the password back"), r.stdout.index("erases the record of every gateway key"))
        self.assertFalse([c for c in self.writes if "Secret" in c["stdin"]])

    def test_a_gateway_that_can_be_reached_from_outside_is_an_error(self):
        at = "get services -n openshift-ingress"
        second = {"metadata": {"name": "second"}, "spec": {"type": "NodePort", "selector": {"gateway.networking.k8s.io/gateway-name": "maas-default-gateway"}}}
        for state, message in (([at, 0, self.services(type="LoadBalancer")], "Service %s (LoadBalancer)" % self.NAME),
                               ([at, 0, self.services(externalIPs=["192.0.2.1"])], "(ClusterIP, external addresses)"),
                               ([at, 0, self.services(status={"loadBalancer": {"ingress": [{"ip": "192.0.2.1"}]}})], "Service " + self.NAME),
                               ([at, 0, self.services(second)], "Service second (NodePort)"), ([at, 0, '{"items": []}'], "is missing"),
                               ([at, 1, "forbidden"], "cannot be read, so it is not known"), (["get routes", 1, "forbidden"], "cannot be read, so it is not known"),
                               (["get routes", 0, self.routes(self.NAME)], "Route some-route"), (["get routes", 0, self.routes("other", "third", self.NAME)], "Route some-route")):
            r = self.run_it([state])
            self.assertEqual(1, r.returncode, r.stdout)
            self.assertIn(message, r.stdout)
            self.assertFalse([c for c in self.writes if "datasciencecluster" in c["args"]], "no key service behind an open gateway")
            if state[1] == 0:
                self.assertIn("still running. Remove what opens it, or close the gateway: oc delete gateway", r.stdout)
        # only after the last step: the first look is fine
        for kind, text in (("get services", self.services(externalIPs=["192.0.2.1"])), ("get routes", self.routes("other", self.NAME))):
            r = self.run_it(late=(kind, text))
            self.assertEqual(1, r.returncode, r.stdout)
            self.assertIn("patch datasciencecluster", " ".join(c["args"] for c in self.writes))
            self.assertIn("still running. Remove what opens it", r.stdout)

    def test_settings_of_authorino_that_fit_stay(self):
        fits = [["get crd authorinos", 0, "crd/x"], ["get service authorino", 0, "authorino-server-cert"], ["get authorino .*certSecretRef", 0, "authorino-server-cert"],
                ["get secret authorino-server-cert", 0, "secret/x"], ["get deployment authorino .*range", 0, "set:" + self.CA + "/service-ca-bundle.crt"]]
        r = self.run_it(fits)
        self.assertEqual(0, r.returncode, r.stdout)

    def test_the_time_of_the_step(self):
        r = self.run_it([["get statefulset prometheus-user-workload", 1, "not found"]], limit="0")
        self.assertEqual(1, r.returncode)
        self.assertIn("the gateway controller: the time of the whole step ran out", r.stdout)
        with open(os.path.join(ROOT, "scripts/gateway-enable.sh")) as f:
            limit = int(re.search(r"GATEWAY_LIMIT_S:-(\d+)", f.read())[1])
        with open(os.path.join(ROOT, "gitops/bootstrap/values.yaml")) as f:
            job = next(s["deadline"] for s in yaml.safe_load(f)["steps"] if s["name"] == "gateway")
        self.assertLess(limit + 1200, job)

    def test_what_is_not_ready_is_an_error(self):
        for state, message in ((["get datasciencecluster .*ModelsAsAServiceReady", 0, "False"], "Models-as-a-Service: not there"),
                               (["get deployment authorino .*SSL_CERT_FILE.*REQUESTS_CA", 0, ""], "TLS settings of Authorino did not stay"),
                               (["get deployment authorino .*SSL_CERT_FILE.*REQUESTS_CA", 0, self.CA + "/service-ca-bundle.crt /other"], "TLS settings of Authorino did not stay"),
                               (["wait gateway", 1, "timed out"], "timed out"), (["rollout status deployment/maas-postgres", 1, "timed out"], "timed out"),
                               (["get secret authorino-server-cert -n kuadrant-system$", 1, "not found"], "the certificate of Authorino: not there")):
            r = self.run_it([state])
            self.assertEqual(1, r.returncode, r.stdout)
            self.assertIn(message, r.stdout)
            self.assertNotIn("the model gateway is ready", r.stdout)

    def test_authorino_without_the_volume_of_the_guide(self):
        file = "/var/run/secrets/kubernetes.io/serviceaccount/service-ca.crt"
        r = self.run_it([["get deployment authorino .*mountPath", 0, "/tmp"], ["get deployment authorino .*env\\[\\?.*value}$", 0, file + " " + file]])
        self.assertEqual(0, r.returncode, r.stdout)
        self.assertIn("SSL_CERT_FILE=" + file, self.calls[self.first("set env")]["args"])

    @unittest.skipUnless(shutil.which("oc"), "needs the program oc; no cluster")
    def test_a_sidecar_of_authorino_is_left_alone(self):
        """The real oc works on a file here, so that its own rules for paths and containers count."""
        real, ca = shutil.which("oc"), self.CA + "/service-ca-bundle.crt"
        ours = lambda *env: {"name": "authorino", "image": "a", "env": [{"name": n, "value": v} for n, v in env], "volumeMounts": [{"name": "v", "mountPath": self.CA}]}
        side = {"name": "sidecar", "image": "b", "env": [{"name": "SSL_CERT_FILE", "value": "/their/ca.crt"}]}
        wrapper = """#!/bin/bash
f="${0%%/*}/authorino.json"
export KUBECONFIG="${0%%/*}/nowhere"   # oc wants one, also for a file
case "$*" in
  "get deployment authorino "*) exec %s label --local -f "$f" x=y -o "${@: -1}";;
  "set env deployment/authorino "*) a=(); for x in "$@"; do case "$x" in set|env|deployment/authorino|-n|kuadrant-system) ;; *) a+=("$x");; esac; done
    %s set env --local -f "$f" "${a[@]}" -o json > "$f.new" && mv "$f.new" "$f";;
  *) exec "${0%%/*}/../oc" "$@";;
esac
""" % (real, real)
        nowhere = json.dumps({"apiVersion": "v1", "kind": "Config", "current-context": "none", "clusters": [{"name": "none", "cluster": {"server": "https://127.0.0.1:1"}}],
                              "users": [{"name": "none", "user": {}}], "contexts": [{"name": "none", "context": {"cluster": "none", "user": "none"}}]})
        for boxes, code in (([side, ours()], 0), ([ours(), side], 0), ([side, ours(("SSL_CERT_FILE", ca))], 0), ([side, ours(("SSL_CERT_FILE", "/own"))], 1), ([ours(("REQUESTS_CA_BUNDLE", "/own")), side], 1)):
            files = {"oc": wrapper, "nowhere": nowhere, "authorino.json": json.dumps({"apiVersion": "apps/v1", "kind": "Deployment", "metadata": {"name": "authorino"}, "spec": {"selector": {}, "template": {"spec": {"containers": boxes}}}})}
            r = self.run_it([["get crd authorinos", 0, "crd/x"]], first=files)
            self.assertEqual(code, r.returncode, r.stdout)
            after = {c["name"]: c for c in json.loads(self.after["authorino.json"])["spec"]["template"]["spec"]["containers"]}
            self.assertEqual(side["env"], after["sidecar"]["env"])
            want = {"SSL_CERT_FILE": ca, "REQUESTS_CA_BUNDLE": ca} if not code else {e["name"]: e["value"] for c in boxes if c["name"] == "authorino" for e in c["env"]}
            self.assertEqual(want, {e["name"]: e["value"] for e in after["authorino"]["env"]})

    def test_other_monitoring_settings_stay(self):
        cm = lambda text: json.dumps({"apiVersion": "v1", "kind": "ConfigMap", "metadata": {"name": "cluster-monitoring-config", "resourceVersion": "7"}, "data": {"config.yaml": text}})
        r = self.run_it([["get configmap cluster-monitoring-config", 0, cm("prometheusK8s:\n  retention: 9d\nenableUserWorkload: false\n")]])
        self.assertEqual(0, r.returncode, r.stdout)
        new, = [json.loads(c["stdin"]) for c in self.writes if c["args"].startswith("replace")]
        self.assertEqual("7", new["metadata"]["resourceVersion"])
        self.assertEqual({"prometheusK8s": {"retention": "9d"}, "enableUserWorkload": True}, yaml.safe_load(new["data"]["config.yaml"]))
        self.run_it([["get configmap cluster-monitoring-config", 0, cm("enableUserWorkload: true\n")]])
        self.assertFalse([c for c in self.writes if "cluster-monitoring-config" in c["stdin"]])
        r = self.run_it([["get configmap cluster-monitoring-config", 0, cm("- not\n- settings\n")]])
        self.assertEqual(1, r.returncode)
        self.assertIn("left as they are", r.stdout)

    def test_the_kuadrant_operator_restarts_only_when_it_is_not_ready(self):
        self.assertEqual(0, self.run_it(script="kuadrant-ready.sh").returncode)
        self.assertEqual([], self.writes)
        thing = lambda kind, name, owner=None, controller=True: {"kind": kind, "metadata": {"name": name, "uid": "uid-" + name, **({"ownerReferences": [{"kind": owner[0], "name": "any", "uid": "uid-" + owner[1], "controller": controller}]} if owner else {})}}
        ours, prefix = "kuadrant-operator-controller-manager", "kuadrant-operator-controller-manager-"
        pods = [thing("ReplicaSet", prefix + "5f", ("Deployment", ours)), thing("ReplicaSet", prefix + "canary-54f", ("Deployment", prefix + "canary")), thing("ReplicaSet", prefix + "6a"), thing("ReplicaSet", prefix + "7b", ("Deployment", ours), False),
                thing("Pod", "kuadrant-operator-1", ("ReplicaSet", prefix + "5f")), thing("Pod", "canary-1", ("ReplicaSet", prefix + "canary-54f")), thing("Pod", "adopted-1", ("ReplicaSet", prefix + "6a")),
                thing("Pod", "adopted-2", ("ReplicaSet", prefix + "7b")), thing("Pod", "gone-1", ("ReplicaSet", prefix + "8c")), thing("Pod", "loose-1", ("ReplicaSet", prefix + "5f"), False), thing("Pod", "alone-1"), thing("Pod", "job-1", ("Job", prefix + "5f"))]
        listed = lambda items: json.dumps({"items": items})
        down = [["get kuadrant .*reason", 0, "MissingDependency: no gateway controller"], ["get kuadrant .*Ready", 0, "False"], ["get subscriptions", 0, "openshift-operators\n"],
                ["get deployment kuadrant-operator", 0, "uid-" + ours + " rhcl-operator.v1.5.2"], ["get replicasets.apps,pods -n openshift-operators", 0, listed(pods)]]
        r = self.run_it(down, "kuadrant-ready.sh")
        self.assertEqual((1, ["delete pod kuadrant-operator-1 -n openshift-operators --wait=false"]), (r.returncode, [c["args"] for c in self.writes]))
        for state, message in ((["get kuadrant .*reason", 0, "Unknown: something else"], "helps only with MissingDependency"), (["get kuadrant .*reason", 1, "timeout"], "cannot be read"),
                               (["get subscriptions", 0, "a\nb\n"], "not exactly one Subscription"), (["get subscriptions", 0, ""], "not exactly one Subscription"), (["get subscriptions", 1, "timeout"], "cannot be read"),
                               (["get deployment kuadrant-operator", 0, "uid-x other.v1"], "belongs to other.v1"), (["get deployment kuadrant-operator", 0, " rhcl-operator.v1.5.2"], "cannot be read"),
                               (["get replicasets", 1, "timeout"], "cannot be read"), (["get replicasets", 0, "{"], "owners of the pods"), (["get replicasets", 0, listed(pods[1:])], "was not found")):
            r = self.run_it([state] + down, "kuadrant-ready.sh")
            self.assertEqual((1, []), (r.returncode, [c["args"] for c in self.writes]), message)
            self.assertIn(message, r.stdout)

    def test_the_files(self):
        docs = []
        folder = os.path.join(ROOT, "gitops/platform/gateway")
        for name in sorted(os.listdir(folder)):
            with open(os.path.join(folder, name)) as f:
                docs += [d for d in yaml.safe_load_all(f) if d]
        by = {(d["kind"], d["metadata"]["name"]): d for d in docs}
        self.assertFalse({"Route", "Secret", "Ingress"} & {d["kind"] for d in docs})
        listener, = by["Gateway", "maas-default-gateway"]["spec"]["listeners"]
        allowed = listener["allowedRoutes"]["namespaces"]
        self.assertEqual("Selector", allowed["from"])
        for ns in ("models-as-a-service", "redhat-ai-gateway-infra"):
            self.assertEqual(allowed["selector"]["matchLabels"], by["Namespace", ns]["metadata"]["labels"])
        config = by["ConfigMap", "maas-default-gateway-config"]["data"]
        self.assertEqual("ClusterIP", yaml.safe_load(config["service"])["spec"]["type"])
        self.assertEqual("2Gi", yaml.safe_load(config["deployment"])["spec"]["template"]["spec"]["containers"][0]["resources"]["limits"]["memory"])
        pod = by["Deployment", "maas-postgres"]["spec"]["template"]["spec"]
        self.assertRegex(pod["containers"][0]["image"], "@sha256:[0-9a-f]{64}$")
        self.assertEqual(0o440, next(v for v in pod["volumes"] if v["name"] == "tls")["secret"]["defaultMode"])
        hba = [line.split() for line in by["ConfigMap", "maas-postgres-config"]["data"]["pg_hba"].splitlines()]
        self.assertEqual([["local", "all", "all", "trust"], ["hostssl", "all", "all", "all", "scram-sha-256"]], hba)
        policy = by["NetworkPolicy", "maas-postgres"]["spec"]
        self.assertEqual([{"podSelector": {"matchLabels": {"app.kubernetes.io/name": "maas-api"}}}], policy["ingress"][0]["from"])
        # it looks at everything it could overwrite, by kind, name and namespace, before it writes
        self.run_it()
        writes = min(i for i, c in enumerate(self.calls) if c["args"].startswith(self.WRITES))
        looked = {c["args"].split(" --")[0] for c in self.calls[:writes]}
        ours = [d for d in docs if d["kind"] not in ("Namespace", "GatewayClass", "Kuadrant")]
        self.assertEqual(7, len(ours))
        for d in ours:
            self.assertEqual("dust-install", d["metadata"]["labels"]["app.kubernetes.io/managed-by"])
            group = d["apiVersion"].rpartition("/")[0]
            self.assertIn("get %s/%s -n %s" % (d["kind"].lower() + ("." + group if group else ""), d["metadata"]["name"], d["metadata"]["namespace"]), looked)
        with open(os.path.join(ROOT, "gitops/bootstrap/operators/gateway/rhcl.yaml")) as f:
            sub = next(d for d in yaml.safe_load_all(f) if d["kind"] == "Subscription")["spec"]
        self.assertEqual(("Manual", "rhcl-operator.v1.5.2"), (sub["installPlanApproval"], sub["startingCSV"]))


class ModelKey(unittest.TestCase):
    """gitops/platform/model/model-key.py: each part of the work alone, against the gateway and cluster of key_world.py."""

    def setUp(self):
        self.w = World()

    def run_it(self, mode, *args, code=0, **kw):
        got, out = self.w.run(mode, *args, **kw)
        self.assertFalse("SECRET" in out or "TOKEN" in out, "a key is in the output of " + mode)
        self.assertEqual(code, got, out)
        return out

    def ids(self):
        return [self.w.held(n)[1] for n in NAMES]

    def test_make(self):
        self.assertRegex(self.run_it("make"), r"^done, valid until \d{4}-\d\d-\d\d\n$")
        self.assertEqual((self.w.keys["id-1"][0], "id-1"), self.w.held("advisor-model-next"))
        self.assertEqual(["", "id-1", ""], self.ids())
        self.assertEqual("yes", self.w.note("advisor-model-next", "tested"))
        self.assertRegex(self.w.note("advisor-model-next", "expires"), r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$")
        self.assertEqual({"name": "dust-advisor", "description": "The advisor of the dust demo", "expiresIn": "30d", "subscription": "dust"}, self.w.s["log"][0][2])

    def test_a_new_key_that_does_not_work_is_revoked(self):
        text = lambda content: [200, {"choices": [{"message": {"content": content}}]}]
        for answers in ([503, {}], [200, {}], [200, {"choices": "bad"}], [200, {"choices": []}], [200, {"choices": [{}]}], text(""), text(" \n"), text(None), text(["OK"]), [307, {}]):
            self.w = World()
            self.w.answers["POST /v1/chat"] = answers
            out = self.run_it("make", code=1)
            self.assertIn("no model answers a call with the new key. The new key is revoked", out)
            self.assertEqual(([], ["", "", ""], ""), (self.w.active(), self.ids(), self.w.note("advisor-model-next", "tested")))
        self.w = World()
        self.w.answers["PATCH /"] = [403, {"data": "SECRET"}]
        self.assertIn("cannot write Secret advisor-model-next (status 403). The new key is revoked", self.run_it("make", code=1))
        self.w = World()
        self.w.answers.update({"POST /v1/chat": [503, {}], "DELETE /": [500, {}]})
        self.assertIn("key id-1 could not be revoked", self.run_it("make", code=1))
        self.assertEqual(["", "id-1", ""], self.ids(), "its id stays, so that the next run can revoke it")

    def test_one_model_that_answers_is_enough(self):
        plain = self.w.answer
        self.w.answer = lambda m, p, body, b: (502, {}) if p.startswith("/v1/chat") and body["model"] == "dust-main" else plain(m, p, body, b)
        self.run_it("make")

    def test_answers_that_cannot_be_used(self):
        good = {"key": "sk-SECRET-0123456789", "id": "id-1", "expiresAt": later(30)}
        for answer, message in (([201, {**good, "key": "SECRET short"}], "no usable key"), ([201, {**good, "id": "../x"}], "without a usable id"), ([201, {**good, "expiresAt": "soon"}], "no usable key or end date"),
                                ([201, {**good, "expiresAt": later(-1)}], "end in less than 7 days"), ([201, {**good, "expiresAt": later(5)}], "end in less than 7 days"), ([403, {"error": "SECRET"}], "gave no key (status 403)")):
            self.w = World()
            self.w.keys["id-1"] = ["x", "active", OWNER]
            self.w.answers["POST /maas-api/v1/api-keys"] = answer
            self.assertIn(message, self.run_it("make", code=1))
            self.assertEqual(["", "", ""], self.ids())

    def test_check(self):
        self.assertIn("no key yet\nresult: renew", self.run_it("check"))
        for days, result in ((20, "days left: 20\nresult: ok"), (7, "result: ok"), (6, "days left: 6\nresult: renew"), (-3, "days left: 0\nresult: renew")):
            self.w.put("advisor-model", 1, days)
            self.assertIn(result, self.run_it("check"))
        self.w.put("advisor-model", 1)
        self.assertEqual("models: dust-main\ndays left: 20\nresult: ok\n", self.run_it("check"))
        for data in ("bad", [{}], ["SECRET"], None):
            self.w.answers["GET /maas-api/v1/models"] = [200, {"data": data}]
            self.assertIn("cannot be understood\ndays left: 20\nresult: ok", self.run_it("check"))
        for status in (401, 403):   # the key or a policy: this part cannot know
            self.w.answers["GET /maas-api/v1/models"] = [status, {}]
            self.assertIn("result: refused", self.run_it("check"))
        for status in (0, 302, 404, 429, 500):   # says nothing about the key
            self.w.answers["GET /maas-api/v1/models"] = [status, {}]
            self.assertNotIn("result:", self.run_it("check", code=1))

    def test_prove(self):
        for name, days in (("advisor-model", 20), ("advisor-model-next", 7), ("advisor-model-previous", 0)):
            self.w = World()
            self.w.put(name, 1, days, tested="yes")
            end = datetime.datetime.strptime(self.w.note(name, "expires") + "+0000", "%Y-%m-%dT%H:%M:%SZ%z")
            self.assertEqual("result: ok, ends: %d\n" % end.timestamp(), self.run_it("prove", "id-1"))
        self.w.keys["id-1"][1] = "revoked"
        self.assertRegex(self.run_it("prove", "id-1"), r"test call: dust-main: 401, dust-second: 401\nresult: no\n$")
        self.run_it("prove", "id-2", code=1)
        self.assertEqual("no", self.run_it("prove", "id-1", models="").split()[-1])
        self.w.answers["GET /api/"] = [403, {}]
        self.assertIn("cannot read Secret", self.run_it("prove", "id-1", code=1))

    def test_ask(self):
        self.run_it("ask", code=1)
        self.w.put("advisor-model", 1)
        self.assertEqual("dust-main: tool call\ndust-second: tool call\n", self.run_it("ask"))
        def said(*calls):
            return [200, {"choices": [{"message": {"tool_calls": [{"function": {"name": n, "arguments": a}} for n, a in calls]}}]}]
        good, bad = '{"b": 2, "a": 3}', "a tool call that cannot be used"
        for answer, text in ((said(("add", good)), "tool call"), *((said(("add", a)), bad) for a in ("{}", "{", "", None, "[2, 3]", '{"a": 2}', '{"a": 2, "b": 4}', '{"a": 2, "b": 3, "c": 1}', '{"a": "2", "b": "3"}', '{"a": 2.0, "b": 3}', {"a": 2, "b": 3})),
                             (said(("add", good), ("add", good)), bad), (said(("add", good), ("rm", "{}")), bad), (said(("rm", good)), bad), (said(), "no tool call"),
                             ([200, {"choices": [{"message": {"tool_calls": "SECRET"}}]}], bad), ([200, {"choices": [{"message": "SECRET"}]}], bad),
                             ([200, {"choices": [{"message": {"content": "5"}}]}], "no tool call"), ([200, {}], bad), ([429, {"error": "SECRET"}], "status 429"), ([0, {}], "status 0")):
            self.w.answers["POST /v1/chat"] = answer
            self.assertEqual("dust-main: %s\n" % text, self.run_it("ask", models="dust-main"))

    def test_what_became_of_a_key(self):
        self.w.put("advisor-model", 1)
        self.assertEqual("result: active\n", self.run_it("state", "id-1"))
        self.w.keys["id-1"][1] = "expired"
        self.assertEqual("result: gone\n", self.run_it("state", "id-1"))
        self.assertEqual("result: gone\n", self.run_it("state", "id-7"))
        self.w.answers["POST /maas-api/v1/api-keys/search"] = [404, {}]   # nothing is known when the key service itself is gone
        self.run_it("state", "id-7", code=1)
        self.run_it("drop", "id-7", code=1)
        self.w.answers["GET /maas-api/v1/api-keys/"] = [200, {"status": "odd"}]
        self.run_it("state", "id-1", code=1)

    def test_an_error_that_repeats_the_key(self):
        self.w.put("advisor-model", 1)
        self.w.answer = lambda *a: (_ for _ in ()).throw(ValueError("Invalid header value b'Bearer sk-SECRET'"))
        self.assertEqual("FAILED: ValueError in check\n", self.run_it("check", code=1))

    def test_switch_restore_and_settle(self):
        self.w.put("advisor-model", 1)
        self.w.put("advisor-model-next", 2)
        self.assertIn("no tested key", self.run_it("switch", code=1))
        self.w.put("advisor-model-next", 2, tested="yes")
        self.run_it("switch")
        self.assertEqual((["id-2", "", "id-1"], "yes"), (self.ids(), self.w.note("advisor-model", "pending")))
        self.assertEqual([self.w.keys["id-2"][0], "", self.w.keys["id-1"][0]], [self.w.held(n)[0] for n in NAMES])
        self.run_it("switch", code=1)
        self.run_it("restore")
        self.assertEqual((["id-1", "id-2", "id-1"], "yes"), (self.ids(), self.w.note("advisor-model", "pending")), "the mark says that id-2 is on its way out")
        self.run_it("clear")
        self.run_it("settle")
        self.assertEqual((["id-1", "", ""], ""), (self.ids(), self.w.note("advisor-model", "pending")))
        self.assertEqual(self.w.keys["id-1"][0], self.w.held("advisor-model")[0])
        self.run_it("restore", code=1)
        self.assertEqual("id-1", self.ids()[0], "an empty previous key never replaces the one in use")

    def test_drop_and_list(self):
        for n in range(1, 6):
            self.w.keys["id-%d" % n] = ["sk-oai-SECRET-number-%d" % n, "active", OWNER]
        self.assertEqual("keys: id-1 id-2 id-3 id-4 id-5\n", self.run_it("list"))
        self.run_it("drop", "id-3")
        self.assertEqual(["id-1", "id-2", "id-4", "id-5"], self.w.active())
        plain = self.w.answer
        self.w.answer = lambda m, p, body, b: (plain(m, p, body, b), (504, {}))[1] if m == "DELETE" else plain(m, p, body, b)
        self.run_it("drop", "id-4")   # the answer got lost, so it is looked up
        self.w.answer = plain
        self.w.answers["DELETE /"] = [500, {}]
        self.assertIn("not revoked: id-5", self.run_it("drop", "id-5", code=1))
        self.run_it("drop", "", code=1)
        self.run_it("drop", "../id-5", code=1)
        self.w.keys["id-1"][2] = "somebody"
        self.assertIn("somebody else", self.run_it("list", code=1))


class ModelKeyTLS(unittest.TestCase):
    """The same file as a program over HTTPS. Needs a port of this machine and openssl."""
    def account(self):
        """A folder as a pod has it, with a certificate made for this test."""
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d)
        cert, key = make_certificate(d)
        for name in ("ca.crt", "service-ca.crt"):
            shutil.copy(cert, d + "/" + name)
        with open(d + "/token", "w") as f:
            f.write(ACCOUNT)
        return d, cert, key

    def test_over_https(self):
        world, seen = World(), []
        folder, cert, key = self.account()

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *_):
                pass

            def handle_one(self):
                n = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(n)) if n else None
                seen.append((self.command, self.path, self.headers["Content-Type"]))
                status, answer = world.answer(self.command, self.path, body, self.headers["Authorization"][7:])
                data = json.dumps(answer).encode()
                self.send_response(status)
                self.send_header("Location", "/maas-api/v1/models")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)
            do_GET = do_POST = do_PATCH = do_DELETE = handle_one

        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        trust = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        trust.load_cert_chain(cert, key)
        server.socket = trust.wrap_socket(server.socket, server_side=True)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        port = server.server_address[1]

        def run(address="https://127.0.0.1:%d" % port, account=folder):
            r = subprocess.run([sys.executable, "-I", os.path.join(ROOT, "gitops/platform/model/model-key.py")], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, universal_newlines=True, timeout=60,
                               env={"MODE": "make", "GATEWAY": address, "CLUSTER": "https://localhost:%d" % port, "ACCOUNT_DIR": account, "MODELS": "dust-main", "WAIT_S": "0"})
            self.assertFalse("SECRET" in r.stdout or "TOKEN" in r.stdout)
            return r
        self.assertIn("only https", run("http://127.0.0.1:1").stdout)
        # the certificate is not for this name, then it is from an unknown authority: nothing may be sent
        self.assertIn("status 0", run("https://127.1:%d" % port).stdout)
        self.assertIn("status 0", run(account=self.account()[0]).stdout)
        self.assertEqual([], seen)
        r = run()
        self.assertEqual(0, r.returncode, r.stdout)
        self.assertEqual([("POST", "/maas-api/v1/api-keys", "application/json"), ("PATCH", "/api/v1/namespaces/dust-app/secrets/advisor-model-next", "application/merge-patch+json"),
                          ("POST", "/v1/chat/completions", "application/json")], seen[:3])
        del seen[:]
        world.answers["POST /v1/chat"] = [307, {}]
        self.assertEqual(1, run().returncode)
        self.assertFalse([x for x in seen if x[1] == "/maas-api/v1/models"], "a redirect is not followed")


class ModelKeyRun(unittest.TestCase):
    """scripts/model-key.sh with the cluster of key_world.py, in which a Job really runs model-key.py."""

    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir)
        for name, text in (("oc", '#!/bin/sh\nWORLD="%s/world.json" exec "%s" -SE "%s" "$@"\n' % (self.dir, sys.executable, os.path.join(ROOT, "scripts/test/key_world.py"))),
                           ("sleep", "#!/bin/sh\n")):
            with open(self.dir + "/" + name, "w") as f:
                f.write(text)
            os.chmod(self.dir + "/" + name, 0o755)
        self.w = World()

    def run_it(self, *args, code=0):
        self.w.s.update(did=[], log=[])
        used = self.w.s["backend"] in self.w.active()
        with open(self.dir + "/world.json", "w") as f:
            json.dump(self.w.s, f)
        r = subprocess.run(["bash", os.path.join(ROOT, "scripts/model-key.sh"), *args], env={"PATH": self.dir + ":" + os.environ["PATH"]}, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, universal_newlines=True, timeout=120)
        with open(self.dir + "/world.json") as f:
            self.w = World(json.load(f))
        self.assertFalse("SECRET" in r.stdout or "TOKEN" in r.stdout, "a key is in the output")
        self.assertEqual(code, r.returncode, r.stdout)
        if used:
            self.assertIn(self.w.s["backend"], self.w.active(), "the key of the backend works after every run, however it ended")
        return r.stdout, self.w.s["did"]

    def settled(self, key_id):
        """One key is in use and works, and nothing of a renewal is left."""
        self.assertEqual([key_id, "", ""], [self.w.held(n)[1] for n in NAMES])
        self.assertEqual(self.w.keys[key_id][0], self.w.held("advisor-model")[0])
        self.assertEqual("", self.w.note("advisor-model", "pending"))
        self.assertIn(key_id, self.w.active())

    def test_the_first_key_and_then_a_new_one(self):
        self.assertEqual(["check", "make", "switch", "settle", "list"], self.run_it()[1])
        self.settled("id-1")
        self.assertEqual(["check"], self.run_it()[1])
        self.assertEqual(["make", "switch", "drop id-1", "settle", "list"], self.run_it("renew")[1])
        self.settled("id-2")
        self.assertEqual(["id-2"], self.w.active())

    def test_a_refused_key(self):
        self.w.put("advisor-model", 1)
        self.w.answers["GET /maas-api/v1/models"] = [403, {}]
        out, did = self.run_it(code=1)   # a policy says no: the key itself is fine
        self.assertEqual(["check", "state id-1"], did)
        self.assertIn("on record as active. Cause unknown", out)
        self.w.keys["id-1"][1] = "revoked"
        self.assertEqual(["check", "state id-1", "make", "switch", "drop id-1", "settle", "list"], self.run_it()[1])
        self.settled("id-2")

    def test_the_script_ends_before_any_job(self):
        self.interrupted([("no_job", m) for m in ("make", "switch", "drop", "settle")], ((), ("renew",)))

    def test_making_a_key_ends_before_any_change(self):
        self.interrupted([("cut", ["make", n]) for n in range(4)])

    def test_a_switch_ends_before_any_change(self):
        self.interrupted([("cut", ["switch", n]) for n in range(3)])

    def test_the_cleanup_ends_before_any_change(self):
        self.interrupted([("cut", [m, n]) for m, n in (("drop", 0), ("settle", 0), ("settle", 1))])

    def interrupted(self, faults, runs=((),)):
        """One run with the fault, then one without. That must bring it to an end."""
        for fault, what in faults:
            for again in runs:
                self.w = World()
                self.w.put("advisor-model", 1)
                self.w.s[fault] = what
                self.run_it("renew", code=1)
                self.assertIn(self.w.held("advisor-model")[1], self.w.active(), "the key in use works at any moment")
                self.run_it(*again)
                at = "%s %s, then %s" % (fault, what, again)
                now = self.w.held("advisor-model")[1]
                self.settled(now)
                # a Job that ended between the gateway's answer and its note leaves a key that nobody knows
                self.assertEqual([now] if what != ["make", 1] else [now, "id-2"], sorted(self.w.active(), key=lambda i: i != now), at)

    def test_a_key_that_nobody_knows_is_named(self):
        self.w.put("advisor-model", 1)
        self.w.s["cut"] = ["make", 1]
        self.run_it("renew", code=1)
        out, _ = self.run_it("renew")
        self.assertIn("key id-2 also works, and nothing here uses it. To revoke it: scripts/model-key.sh drop id-2", out)
        self.run_it("drop", "id-2")
        self.assertEqual(["id-3"], self.w.active())
        self.assertIn("is in use", self.run_it("drop", "id-3", code=1)[0])

    def left(self, *, now=(), next=(), old=(), pending="", backend=None, answers=None, bad=()):
        """What an earlier run left. Each key: its number, whether it still works, and its days."""
        self.w = World()
        for name, key, notes in ((NAMES[0], now, {"pending": pending}), (NAMES[1], next, {"tested": "yes"}), (NAMES[2], old, {})):
            if key:
                number, status, days = (*key, 20)[:3]
                self.w.put(name, number, days, **notes)
                self.w.keys["id-%d" % number][1] = status
        self.w.s.update(backend=backend, bad=list(bad))
        self.w.answers.update(answers or {})

    NO_NEW = {"POST /maas-api/v1/api-keys": [503, {}]}   # also the search, so what is unknown stays unknown
    NO_MODEL = {"POST /v1/chat": [503, {}]}

    def test_a_saved_key_is_called_again_before_it_takes_over(self):
        self.left(now=(1, "active", 1), next=(2, "active", 5), answers=self.NO_NEW)   # both end soon: the one that lasts longer
        self.assertEqual(["prove id-2", "prove id-1", "switch", "drop id-1", "settle", "check", "make"], self.run_it(code=1)[1])
        self.settled("id-2")
        for saved in ((2, "revoked"), (2, "expired"), (2, "active", 5)):
            self.left(now=(1, "active"), next=saved, answers=self.NO_NEW)
            self.assertEqual(["prove id-2", "prove id-1", "drop id-2", "clear", "check"], self.run_it()[1])
            self.settled("id-1")
        self.left(now=(1, "active"), next=(2, "active"))
        self.assertEqual(["prove id-2", "switch", "drop id-1", "settle", "check"], self.run_it()[1])
        self.settled("id-2")

    def test_a_saved_key_when_the_one_in_use_does_not_work(self):
        self.left(now=(1, "revoked"), next=(2, "active", 5))   # better than none. It is replaced in the same run
        self.assertEqual(["prove id-2", "prove id-1", "switch", "drop id-1", "settle", "check", "make", "switch", "drop id-2", "settle", "list"], self.run_it()[1])
        self.settled("id-3")
        self.left(now=(1, "revoked"), next=(2, "revoked"))
        self.assertEqual(["prove id-2", "prove id-1", "state id-2", "drop id-2", "clear", "check", "state id-1", "make", "switch", "drop id-1", "settle", "list"], self.run_it()[1])
        self.settled("id-3")

    def test_nothing_changes_while_no_model_answers(self):
        for kw in (dict(now=(1, "active"), next=(2, "active")), dict(now=(2, "active"), old=(1, "active"), pending="yes"), dict(now=(2, "revoked"), old=(1, "active"), pending="yes"),
                   dict(now=(1, "active"), next=(2, "active"), old=(1, "active"), pending="yes")):
            self.left(answers=self.NO_MODEL, **kw)
            before, active = json.dumps(self.w.secrets, sort_keys=True), self.w.active()
            out, did = self.run_it("renew", code=1)
            self.assertIn("none is changed or revoked", out)
            self.assertEqual((before, active), (json.dumps(self.w.secrets, sort_keys=True), self.w.active()), did)

    def test_the_new_key_is_called_again_before_the_old_one_goes(self):
        self.left(now=(2, "revoked"), old=(1, "active"), pending="yes", answers=self.NO_NEW)
        self.assertEqual(["prove id-2", "prove id-1", "restore", "drop id-2", "clear", "settle", "check"], self.run_it()[1])
        self.settled("id-1")
        for days, stays, did in ((20, "id-1", ["restore", "drop id-2", "clear", "settle", "check"]), (4, "id-1", ["restore", "drop id-2", "clear", "settle", "check", "make"]), (0.5, "id-2", ["drop id-1", "settle", "check", "make"]),
                                 (1.9, "id-1", ["restore", "drop id-2", "clear", "settle", "check", "make"])):   # less than a day apart
            self.left(now=(2, "active", 1), old=(1, "active", days), pending="yes", answers=self.NO_NEW)   # the new one ends soon
            self.assertEqual(["prove id-2", "prove id-1", *did], self.run_it(code=0 if days == 20 else 1)[1])
            self.settled(stays)
        self.left(now=(2, "active"), old=(1, "active"), pending="yes")
        self.assertEqual(["prove id-2", "drop id-1", "settle", "check"], self.run_it()[1])
        self.settled("id-2")

    def test_both_keys_are_gone(self):
        for backend in (None, "id-2"):
            self.left(now=(2, "revoked"), old=(1, "revoked"), pending="yes", backend=backend)
            did = self.run_it()[1]
            self.assertEqual(["prove id-2", "prove id-1", "state id-1", *(["restart"] if backend else []), "drop id-1", "settle", "check", "state id-2", "make", "switch"], did[:10 if backend else 9])
            self.assertEqual(["id-3"], self.w.active())
            self.assertEqual("id-3", self.w.held("advisor-model")[1])

    def test_no_way_back_to_a_key_that_does_not_work(self):
        self.left(now=(1, "revoked"), backend="id-1", bad=["id-2"])   # the backend does not start with the new key
        out, _ = self.run_it("renew", code=1)
        self.assertIn("so the new one stays", out)
        self.assertEqual((["id-2"], "id-2"), (self.w.active(), self.w.held("advisor-model")[1]))
        # a way back that was cut short, and the old key was revoked since
        self.left(now=(1, "revoked"), next=(2, "active"), old=(1, "revoked"), pending="yes", answers=self.NO_NEW)
        self.assertEqual(["prove id-1", "prove id-2", "switch", "drop id-1", "settle", "check"], self.run_it()[1])
        self.settled("id-2")

    def test_status(self):
        """It says how the key is and changes nothing."""
        def ask(*args, code=0):
            before = json.dumps([self.w.secrets, self.w.keys], sort_keys=True)
            out, did = self.run_it("status", *args, code=code)
            self.assertEqual(before, json.dumps([self.w.secrets, self.w.keys], sort_keys=True))
            return [line for line in out.splitlines() if re.match("ok: |PROBLEM: |unknown: |FAILED: ", line)], did
        starts = lambda lines: [": ".join(line.split(": ")[:2]) for line in lines]
        self.assertEqual((["PROBLEM: gateway key: there is none. To make a new one: ./install.sh --step model-key"], []), ask())
        self.w.put("advisor-model", 1)
        good, call = ["ok: gateway key", "ok: model list", "ok: name dust-main"], "ok: call dust-main: it answers and asks for a tool with the right numbers"
        lines, did = ask()
        self.assertEqual((good, ["state id-1", "check"]), (starts(lines), did))
        self.assertIn("20 more days", lines[1])
        lines, did = ask("call")
        self.assertEqual((good + ["ok: call dust-main"], call, ["state id-1", "check", "ask"]), (starts(lines), lines[-1], did))
        for data, line in (({"data": [{"id": "dust-main-2"}]}, "PROBLEM: name dust-main"), ({}, "unknown: model list")):
            self.w.answers["GET /maas-api/v1/models"] = [200, data]
            self.assertEqual(good[:2] + [line], starts(ask()[0]))
        # the list is given and the call refused, or the other way round: the record of the key is looked up in any case
        for refused, at in (("GET /maas-api/v1/models", 1), ("POST /v1/chat", 3)):
            for status in (401, 403):
                for record, first, why in (([200, {"status": "active"}], "ok", "Cause unknown"), ([200, {"status": "revoked"}], "PROBLEM", "The key is revoked or has ended"), ([200, {"status": "expired"}], "PROBLEM", "The key is revoked or has ended"),
                                           ([500, {}], "unknown", "Cause unknown"), ([200, {}], "unknown", "Cause unknown")):
                    self.w.answers.clear()
                    self.w.answers.update({refused: [status, {}], "GET /maas-api/v1/api-keys/": record})
                    lines, did = ask("call")
                    self.assertEqual(["state id-1", "check", "ask"], did)
                    self.assertEqual(first + ": gateway key", starts(lines)[0])
                    self.assertTrue(lines[at].startswith("PROBLEM: ") and why in lines[at], lines)
                    self.assertEqual(first == "PROBLEM", "To make a new one" in "".join(lines), lines)

    def test_status_when_a_log_cannot_be_read(self):
        self.w.put("advisor-model", 1)
        self.w.s["no_log"] = True
        out, did = self.run_it("status", "call")
        self.assertEqual(["state id-1", "check", "ask"], did)
        self.assertEqual(["gateway key", "model list", "call dust-main"], re.findall(r"^unknown: ([^:]*):", out, re.M))
        self.assertNotRegex(out, "(?m)^(ok|PROBLEM): |To make a new one")
        self.w.answers["GET /maas-api/v1/models"] = [403, {}]
        self.assertNotRegex(self.run_it("status")[0], "(?m)^(ok|PROBLEM): |To make a new one")

    def test_status_of_a_gateway_or_model_that_does_not_answer(self):
        self.w.put("advisor-model", 1)
        for status, text in ((0, "no answer"), (503, "no usable answer (status 503)")):
            self.w.answers["POST /v1/chat"] = [status, {}]
            self.assertIn("PROBLEM: call dust-main: " + text, self.run_it("status", "call")[0])
        self.w.answers["POST /v1/chat"] = [200, {"choices": [{"message": {"tool_calls": [{"function": {"name": "add", "arguments": "{}"}}]}}]}]
        self.assertIn("PROBLEM: call dust-main: it answers, but with a tool call that cannot be used", self.run_it("status", "call")[0])
        self.w.answers["GET /maas-api/v1/models"] = [0, {}]
        self.assertIn("PROBLEM: model list: the gateway does not answer", self.run_it("status")[0])
        self.w.answers["GET /api/"] = [403, {}]
        self.assertIn("unknown: model list: the check did not end well", self.run_it("status")[0])
        self.left(now=(2, "active", 3), old=(1, "active"), pending="yes")
        out, did = self.run_it("status")
        self.assertIn("PROBLEM: renewal: it is not finished", out)
        self.assertIn("PROBLEM: gateway key: it ends in 3 days", out)
        self.assertEqual((["state id-2", "check"], ["id-1", "id-2"]), (did, sorted(self.w.active())))
        self.w.secrets["advisor-model"]["data"] = {}
        self.assertIn("PROBLEM: gateway key: Secret advisor-model has no usable key", self.run_it("status")[0])

    def test_a_job_of_somebody_else_stays(self):
        for ns in ("dust-app", "dust-model"):
            for state in ("Complete", "Failed", ""):
                for args in ((), ("renew",), ("drop", "id-9")):
                    self.w = World()
                    self.w.put("advisor-model", 1)
                    self.w.s["jobs"][ns] = [state, "", "somebody" if state else ""]
                    out, did = self.run_it(*args, code=1)
                    self.assertIn("Job model-key in %s was not made by this installer" % ns, out)
                    self.assertEqual(([], [ns]), (did, list(self.w.s["jobs"])))
        self.w = World()
        self.w.put("advisor-model", 1)
        self.run_it()
        self.assertEqual(["dust-install"], [j[2] for j in self.w.s["jobs"].values()])

    def test_a_job_of_another_run_blocks(self):
        for ns in ("dust-app", "dust-model"):
            for state in ("", "Suspended"):   # waiting or at work
                self.w = World()
                self.w.put("advisor-model", 1)
                self.w.s["jobs"][ns] = [state, "", "dust-install"]
                out, did = self.run_it("renew", code=1)
                self.assertEqual([], did)
                self.assertIn("from another run is not finished", out)

    def test_a_backend(self):
        """It is ready also without a model, so the old key stays until the backend has called a model with the new one."""
        head = "HTTP/1.1 200 OK\r\n\r\n"
        for says in (None, head + "first: timeout\nsecond: ok\n", head + "first: ok\nsecond: key_refused\n"):
            self.w = World()
            self.w.put("advisor-model", 1)
            self.w.s.update(backend="id-1", says=says)
            self.assertEqual(["make", "switch", "restart", "ask", "drop id-1", "settle", "list"], self.run_it("renew")[1])
            self.settled("id-2")
        for says in ("", "HTTP/1.1 503 X\r\n\r\nfirst: ok\n", "first: ok\n", head, head + "first: key_refused\nsecond: not_configured\n", head + "first: not: ok\n", head + "first: ok it is\n"):
            self.w = World()
            self.w.put("advisor-model", 1)
            self.w.s.update(backend="id-1", says=says)
            out, did = self.run_it("renew", code=1)
            self.assertEqual(["make", "switch", "restart", "ask", "ask", "ask"], did, says)
            self.assertIn("not proven that the backend can call a model", out)
            self.assertEqual((["id-1", "id-2"], "id-2", "id-1"), (self.w.active(), self.w.s["backend"], self.w.held("advisor-model-previous")[1]))
            self.assertEqual(["prove id-2", "restart", "ask", "ask", "ask"], self.run_it("renew", code=1)[1], "no third key before the second is settled")
        self.w.s["says"] = None
        self.assertEqual(["prove id-2", "restart", "ask", "drop id-1", "settle", "make", "switch", "restart", "ask", "drop id-2", "settle", "list"], self.run_it("renew")[1])
        self.settled("id-3")

    def test_a_backend_that_does_not_start_gets_the_old_key_back(self):
        """The new key stays valid until the backend runs with the old one again and can prove a call. Until it can, nothing is revoked."""
        self.back((None, ("no_job", "restore")))

    def test_going_back_ends_early(self):
        self.back((("cut", ["restore", 0]), ("cut", ["restore", 1])))

    def back(self, faults):
        for fault in faults:
            self.w = World()
            self.w.put("advisor-model", 1)
            self.w.s.update(backend="id-1", bad=["id-2"], says="")   # and it cannot be asked
            if fault:
                self.w.s[fault[0]] = fault[1]
            out, did = self.run_it("renew", code=1)
            self.assertEqual(["id-1", "id-2"], self.w.active(), fault)
            if fault:
                out, did = self.run_it(code=1)
            else:
                self.assertEqual(["make", "switch", "restart", "prove id-1", "restore", "restart", "ask", "ask", "ask"], did)
                self.assertRegex(out, "(?m)^  restore: done$")   # scripts/test/trial/trial.sh looks for these words
                self.assertNotIn("so the old one is used again", out)
            self.assertIn("So key id-2 is not revoked yet", out)
            for _ in range(2):   # also when it is repeated
                self.assertEqual((["id-1", "id-2"], "id-1", ["id-1", "id-2", "id-1"]), (self.w.active(), self.w.s["backend"], [self.w.held(n)[1] for n in NAMES]), fault)
                self.assertEqual(["prove id-1", "restart", "ask", "ask", "ask"], self.run_it("renew", code=1)[1])
            self.w.s["says"] = None                                      # now it says that a model answers it
            self.assertEqual(["prove id-1", "restart", "ask", "drop id-2", "clear", "settle", "check"], self.run_it()[1])
            self.settled("id-1")
            self.assertEqual(["id-1"], self.w.active())

    def test_going_back_when_the_backend_is_stopped_at_each_point(self):
        """The displaced key is in advisor-model-next and the backend still runs with it."""
        self.left(now=(1, "active"), next=(2, "active"), old=(1, "active"), pending="yes", backend="id-2", bad=["id-1"])
        out, did = self.run_it(code=1)
        self.assertIn("the backend does not start with it. Key id-2 is not revoked", out)
        self.assertEqual((["prove id-1", "restart"], ["id-1", "id-2"]), (did, self.w.active()))

    def test_the_cleanup_after_going_back(self):
        """Without a backend nothing holds it up. It can end at any point."""
        for fault in (None, ("no_job", "drop"), ("cut", ["drop", 0]), ("no_job", "clear"), ("cut", ["clear", 0]), ("no_job", "settle")):
            self.left(now=(1, "active"), next=(2, "active"), old=(1, "active"), pending="yes")
            if fault:
                self.w.s[fault[0]] = fault[1]
                self.run_it(code=1)
                self.assertIn("id-1", self.w.active())
                self.run_it()
            else:
                out, did = self.run_it()
                self.assertEqual(["prove id-1", "drop id-2", "clear", "settle", "check"], did)
                self.assertRegex(out, "(?m)^the present key works and is kept$")   # trial.sh looks for it
            self.settled("id-1")
            self.assertEqual(["id-1"], self.w.active())

    def test_the_first_key_when_the_backend_is_there(self):
        self.w.s["backend"] = ""
        self.assertEqual(["check", "make", "switch", "restart", "settle", "list"], self.run_it()[1])
        self.settled("id-1")


class ModelSetup(unittest.TestCase):
    """scripts/model-setup.sh and scripts/model-objects.py with a fake oc."""
    ENV = {"MAIN_HOST": "model.example.com", "MAIN_PORT": "8443", "MAIN_PATH": "/v1/chat/completions", "MAIN_MODEL": "org/granite-a", "MAIN_ID": "aaaaaaaaaa"}
    SECOND = {"SECOND_HOST": "second.example.com", "SECOND_PORT": "443", "SECOND_PATH": "/api/v1/chat/completions", "SECOND_MODEL": "granite-b", "SECOND_ID": "bbbbbbbbbb"}
    CHANGES = ("apply", "create -f", "delete", "patch", "replace")

    def run_it(self, *state, env=ENV, code=0):
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d)
        for name, text in (("oc", FAKE), ("sleep", FAKE), ("python3", '#!/bin/sh\nexec "%s" "$@"\n' % sys.executable)):
            with open(d + "/" + name, "w") as f:
                f.write(text)
            os.chmod(d + "/" + name, 0o755)
        with open(d + "/state.json", "w") as f:
            json.dump(list(state) + [["get secret maas-upstream", 0, "secret/x"], ["dry-run=client -o json", 0, '{"kind": "ConfigMap", "metadata": {}}'], ["status.phase", 0, "there Ready/"], SERVERS], f)
        r = subprocess.run(["bash", os.path.join(ROOT, "scripts/model-setup.sh")], env={"PATH": d + ":" + os.environ["PATH"], **env}, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, universal_newlines=True, timeout=60)
        with open(d + "/calls") as f:
            self.calls = [json.loads(line) for line in f if '"name": "oc"' in line]
        self.changes = [c for c in self.calls if c["args"].startswith(self.CHANGES)]
        self.assertEqual(code, r.returncode, r.stdout)
        return r.stdout

    def deleted(self):
        return [c["args"] for c in self.changes if c["args"].startswith("delete")]

    def test_the_models(self):
        self.run_it(env={**self.ENV, **self.SECOND})
        made, = [json.loads(c["stdin"])["items"] for c in self.calls if '"kind": "List"' in c["stdin"]]
        by = {(d["kind"], d["metadata"]["name"]): d for d in made}
        self.assertEqual(8, len(by))
        self.assertEqual({"provider": "openai", "endpoint": "model.example.com", "auth": {"type": "apikey", "secretRef": {"name": "maas-upstream-main-aaaaaaaaaa"}}}, by["ExternalProvider", "dust-main-aaaaaaaaaa"]["spec"])
        model = by["ExternalModel", "dust-main"]
        self.assertEqual({"maas.opendatahub.io/port": "8443"}, model["metadata"]["annotations"])
        ref, = model["spec"]["externalProviderRefs"]
        self.assertEqual(("dust-main-aaaaaaaaaa", "org/granite-a", "openai-chat", "/v1/chat/completions"), (ref["ref"]["name"], ref["targetModel"], ref["apiFormat"], ref["path"]))
        account = ["system:serviceaccount:dust-model:dust-model-client"]
        self.assertEqual({"users": account}, by["MaaSAuthPolicy", "dust"]["spec"]["subjects"], "one account, never its namespace")
        self.assertEqual({"users": account}, by["MaaSSubscription", "dust"]["spec"]["owner"])
        self.assertEqual([[{"limit": 7100000, "window": "24h"}]] * 2, [m["tokenRateLimits"] for m in by["MaaSSubscription", "dust"]["spec"]["modelRefs"]])
        secrets = [json.loads(c["stdin"])["metadata"] for c in self.changes if '"kind":"Secret"' in c["stdin"]]
        self.assertEqual(list(NAMES), [s["name"] for s in secrets])
        self.assertTrue(all(s["labels"] == {"app.kubernetes.io/managed-by": "dust-install"} for s in secrets))
        self.assertEqual([], self.deleted())
        policies = [d["spec"] for c in self.changes if c["args"] == "apply -f -" for d in yaml.safe_load_all(c["stdin"]) if d and d["kind"] == "NetworkPolicy"]
        self.assertEqual(2, len(policies))
        for p in policies:
            self.assertEqual([], p["ingress"])
            self.assertTrue(all(e.get("to") for e in p["egress"]), "no port without an address")
            self.assertEqual({"to": [{"ipBlock": {"cidr": c}} for c in RANGES], "ports": [{"port": 6443}]}, p["egress"][-1])
        self.assertIn("addresses of the cluster's API cannot be read", self.run_it(["get endpointslices", 1, "forbidden"], code=1))
        self.assertEqual([], self.changes)

    def test_a_secret_of_ours_stays(self):
        self.run_it(["get secret(/| )advisor-model", 0, "there dust-install"])
        self.assertFalse([c for c in self.changes if '"kind":"Secret"' in c["stdin"]])

    def test_nothing_changes_when_something_belongs_to_somebody_else(self):
        for name in ("secret/advisor-model -n dust-app", "secret/advisor-model-next", "secret/advisor-model-previous", "secret/maas-upstream-main-aaaaaaaaaa", "namespace/dust-app", "serviceaccount/dust-model-client", "cronjob.batch/model-key",
                     "configmap/dust-models", "configmap/advisor-models", "externalmodels.inference.opendatahub.io/dust-main", "externalmodels.inference.opendatahub.io/dust-second", "maasmodelrefs.maas.opendatahub.io/dust-second",
                     "maassubscriptions.maas.opendatahub.io/dust", "maasauthpolicies.maas.opendatahub.io/dust", "externalprovider.inference.opendatahub.io/dust-main-aaaaaaaaaa"):
            for env in (self.ENV, {}):
                if not env and "aaaa" in name:
                    continue
                for code, text in ((0, "there somebody"), (0, "there "), (1, "forbidden")):
                    if (code or text == "there ") and name != "secret/advisor-model-next":
                        continue
                    out = self.run_it(["get " + name.replace(" -n", " +-n") + "( |$)", code, text], env=env, code=1)
                    self.assertIn("Nothing is changed", out)
                    self.assertEqual([], [c["args"] for c in self.changes], name)

    def told(self):
        """What the advisor is told, and the mark in its pod."""
        made, = [re.findall(r"--from-literal=(\S+)", c["args"]) for c in self.calls if c["args"].startswith("create configmap advisor-models -n dust-app")]
        marks = [json.loads(c["args"].split(" -p ")[1])["spec"]["template"]["metadata"]["annotations"]["dust/models"] for c in self.calls if c["args"].startswith("patch deployment advisor -n dust-app")]
        return dict(m.split("=", 1) for m in made), marks

    def test_what_the_advisor_is_told(self):
        there = ["get deployment advisor ", 0, "there dust-install"]
        self.run_it()
        one, marks = self.told()
        self.assertEqual({"endpoint": "https://maas-default-gateway-openshift-default.openshift-ingress.svc.cluster.local/v1", "model": "dust-main", "label": "org/granite-a"}, one)
        self.assertEqual([], marks, "there is no advisor yet")
        self.run_it(["get deployment advisor ", 0, "there somebody"])
        self.assertEqual([], self.told()[1], "not ours")
        self.run_it(there, env={**self.ENV, **self.SECOND})
        two, first = self.told()
        self.assertEqual({**one, "second-model": "dust-second", "second-label": "granite-b"}, two)
        self.assertRegex(first[0], "^[0-9a-f]{16}$")
        self.run_it(there, env={**self.ENV, **self.SECOND})
        self.assertEqual(first, self.told()[1], "the same mark, so it does not restart")
        self.run_it(there)
        self.assertNotEqual(first, self.told()[1])
        self.run_it(there, env={})
        self.assertEqual({}, self.told()[0])
        self.assertIn("does not start with these models", self.run_it(["rollout status deployment/advisor", 1, "timed out"], there, code=1))
        with open(os.path.join(ROOT, "gitops/platform/model/model-key.py")) as f:
            self.assertIn('"%s"' % one["endpoint"][:-3], f.read())

    def test_what_is_not_used_any_more_goes_last(self):
        left = [["get externalproviders.* -l app", 0, "dust-main-aaaaaaaaaa\ndust-main-0123456789\ndust-other\n"], ["get secret -n models-as-a-service -l app", 0, "maas-upstream-main-aaaaaaaaaa\nmaas-upstream-second-0123456789\nsomething\n"]]
        self.run_it(*left)
        self.assertEqual(["delete maasmodelrefs.maas.opendatahub.io dust-second -n models-as-a-service --ignore-not-found", "delete externalmodels.inference.opendatahub.io dust-second -n models-as-a-service --ignore-not-found",
                          "delete externalproviders.inference.opendatahub.io dust-main-0123456789 -n models-as-a-service", "delete secret maas-upstream-second-0123456789 -n models-as-a-service"], self.deleted())
        out = self.run_it(["get maasmodelrefs.*phase", 0, "Pending/False"], *left, code=1)   # the old address may still be in use
        self.assertIn("maasmodelrefs.maas.opendatahub.io/dust-main is not ready", out)
        self.assertFalse([d for d in self.deleted() if "0123456789" in d])

    def test_no_model_or_no_key(self):
        self.assertIn("no model is set", self.run_it(env={}))
        self.assertFalse([c for c in self.calls if '"kind": "List"' in c["stdin"]])
        self.assertIn("Secret maas-upstream-main-aaaaaaaaaa is missing", self.run_it(["get secret(/| )maas-upstream", 0, ""], code=1))
        self.assertEqual([], self.changes)

    def test_the_rights(self):
        with open(os.path.join(ROOT, "gitops/platform/model/accounts.yaml")) as f:
            docs = [d for d in yaml.safe_load_all(f) if d]
        roles = {d["metadata"]["name"]: d["rules"] for d in docs if d["kind"] == "Role"}
        rule = lambda names, verbs: [{"apiGroups": [""], "resources": ["secrets"], "resourceNames": names, "verbs": verbs}]
        self.assertEqual({"model-key-next": rule(["advisor-model-next"], ["patch"]), "model-key": rule(list(NAMES), ["get", "patch"])}, roles)
        to = {(d["metadata"]["namespace"], d["roleRef"]["name"]): sorted(s["namespace"] + "/" + s["name"] for s in d["subjects"]) for d in docs if d["kind"] == "RoleBinding"}
        self.assertEqual({("dust-app", "model-key-next"): ["dust-model/dust-model-client"], ("dust-app", "model-key"): ["dust-app/model-key"],
                          ("dust-install", "system:image-puller"): ["dust-app/model-key", "dust-model/dust-model-client"]}, to)
        self.assertFalse([d for d in docs if d["kind"] in ("ClusterRole", "ClusterRoleBinding", "Secret")])
        for d in docs:
            self.assertEqual("dust-install", d["metadata"]["labels"]["app.kubernetes.io/managed-by"], d["metadata"]["name"])
            if d["kind"] == "CronJob":
                self.assertIs(True, d["spec"]["suspend"])
                pod = d["spec"]["jobTemplate"]["spec"]["template"]["spec"]
                self.assertEqual({"dust-model": "dust-model-client", "dust-app": "model-key"}[d["metadata"]["namespace"]], pod["serviceAccountName"])


def each(suite):
    for t in suite:
        yield from each(t) if isinstance(t, unittest.TestSuite) else (t,)


if __name__ == "__main__":   # every test has its own folder and its own fakes, so four run at a time
    def one(test):
        result = unittest.TestResult()
        test.run(result)
        return test, result.failures + result.errors
    tests = [t for t in each(unittest.defaultTestLoader.loadTestsFromModule(sys.modules["__main__"])) if re.search("|".join(sys.argv[1:]), t.id())]
    with ThreadPoolExecutor(4) as pool:
        done = list(pool.map(one, tests))
    for test, problems in done:
        for _, text in problems:
            print("FAIL %s\n%s" % (test.id(), text))
    if not done:
        print("no test with that name")
    failed = sum(1 for _, problems in done if problems)
    print("%d tests, %d failed" % (len(done), failed))
    sys.exit(1 if failed or not done else 0)
