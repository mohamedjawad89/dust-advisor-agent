"""Offline tests of install.sh, the bootstrap chart and the step scripts."""
import base64, json, os, re, shutil, subprocess, sys, tempfile, unittest
from concurrent.futures import ThreadPoolExecutor

import yaml

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
KEY, KEY2 = "sk-test-main-7f3a91", "sk-test-second-c04e"
COMMIT = "0123456789abcdef0123456789abcdef01234567"

# Writes one line for each call: program, arguments, environment, standard input. Answers from the file state.json:
# a list of [regular expression for the arguments, exit code, output].
FAKE = r'''#!%s -SE
import json, os, re, sys
here = os.path.dirname(os.path.abspath(__file__))
name, args = os.path.basename(__file__), " ".join(sys.argv[1:])
stdin = sys.stdin.read() if re.search(r"(^| )-f -( |$)", args) or name == "ensure" else ""
with open(here + "/calls", "a") as f:
    f.write(json.dumps({"name": name, "args": args, "env": dict(os.environ), "stdin": stdin}) + "\n")
for pattern, code, out in json.load(open(here + "/state.json")):
    if re.search(pattern, name + " " + args):
        out = out.replace("@stdin", stdin)
        if "@run" in out or "@commit" in out:   # the run and the commit that the last sync was started with
            with open(here + "/calls") as f:
                sync = [json.loads(a[a.index("{"):])["operation"] for a in (json.loads(l)["args"] for l in f) if a.startswith("patch application")]
            out = out.replace("@run", sync[-1]["info"][0]["value"] if sync else "").replace("@commit", sync[-1]["sync"]["revision"] if sync else "")
        (sys.stderr if code else sys.stdout).write(out)
        sys.exit(code)
''' % sys.executable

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
        full = {"PATH": self.dir + ":/usr/bin:/bin", "HOME": self.dir, "INSTALL_ENV": settings, "WATCH_S": "0", "WATCH_LIMIT_S": "20", **(env or {})}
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

    def secrets(self):
        return [json.loads(c["stdin"]) for c in self.calls if '"kind":"Secret"' in c["stdin"]]

    def applications(self):
        return [yaml.safe_load(c["stdin"]) for c in self.calls if "kind: Application" in c["stdin"]]

    def test_a_full_install(self):
        r = self.run_it()
        self.assertEqual(0, r.returncode, r.stdout)
        secret, = self.secrets()
        self.assertEqual(("maas-upstream-main", "models-as-a-service", {"api-key": KEY}),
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
        for after, limit, message in (("", "20", "cannot be read, or belongs"), ("seen|Running||||\noperation:{}\nmessage:", "2", "is not finished after")):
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

    def test_step_secrets_writes_the_key_again(self):
        r = self.run_it("--step", "secrets")
        self.assertEqual((0, 1, []), (r.returncode, len(self.secrets()), self.applications()), r.stdout)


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
                           stdout=subprocess.PIPE, stderr=subprocess.STDOUT, universal_newlines=True, timeout=60)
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


class Gateway(unittest.TestCase):
    """scripts/gateway-enable.sh with a fake oc, and the files it applies."""
    PASSWORD = "0123456789abcdef" * 3
    DSC = json.dumps({"spec": {"components": {"aigateway": {"managementState": "Managed"}}}, "status": {"conditions": []}})
    CA = "/etc/ssl/certs/openshift-service-ca"
    WRITES = ("apply", "create", "replace", "patch", "delete", "annotate", "set ", "label")

    def run_it(self, state=(), script="gateway-enable.sh", bash=(), secret=False):
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d)
        for name in ("oc", "sleep", "openssl"):
            with open(d + "/" + name, "w") as f:
                f.write(FAKE)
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
                ["get service maas-default-gateway-openshift-default", 0, "ClusterIP"],
                ["get routes", 0, "console other-service\n"],
                ["get kuadrant .*Ready", 0, "True"],
                ["get deployment authorino .*mountPath", 0, "/tmp " + self.CA],
                ["get deployment authorino .*SSL_CERT_FILE", 0, self.CA + "/service-ca-bundle.crt"],
                ["get authorino .*tls.enabled", 0, "true"],
                ["get dscinitialization", 0, "dsci/x"], ["get datasciencecluster .*ModelsAsAServiceReady", 0, "True"],
                ["get datasciencecluster .*conditions", 0, "True/2/2"], ["get datasciencecluster .*-o json$", 0, self.DSC], ["get datasciencecluster -o", 0, "mine"]], f)
        r = subprocess.run(["bash", *bash, os.path.join(ROOT, "scripts", script)], env={"PATH": d + ":" + os.environ["PATH"], "password": "from-outside"},
                           stdout=subprocess.PIPE, stderr=subprocess.STDOUT, universal_newlines=True, timeout=60)
        with open(d + "/calls") as f:
            self.calls = [json.loads(line) for line in f]
        self.writes = [c for c in self.calls if c["name"] == "oc" and c["args"].startswith(self.WRITES)]
        self.assertFalse(self.PASSWORD in r.stdout, "the password is in the output")
        for c in self.calls:
            self.assertFalse(self.PASSWORD in c["args"] or any(self.PASSWORD in v for v in c["env"].values()), "the password is in an argument or handed to a program")
            self.assertFalse(self.PASSWORD in c["stdin"] and '"kind":"Secret"' not in c["stdin"], "the password is written to something that is not a Secret")
        return r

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
                         ["get secret/maas-|get pvc/|get gateway.gateway|get deployment/maas|get service/maas|get configmap/", 0, "there dust-install"]], secret=True)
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
                               ([["get secret/maas-db-config", 0, "there somebody"]], "maas-db-config in redhat-ai-gateway-infra was not made"),
                               ([["get deployment/maas-postgres", 1, "forbidden"]], "cannot read deployment/maas-postgres"),
                               ([["get gatewayclass", 0, "example.com/other"]], "belongs to example.com/other"),
                               ([["get kuadrant -A", 0, "elsewhere"]], "already in: elsewhere"),
                               ([["get kuadrant -A", 0, "kuadrant-system kuadrant-system"]], "once"),
                               ([crd, ["get authorino ", 0, "false"], ["get authpolicies", 0, "authpolicy/x"]], "use Authorino without TLS"),
                               ([crd, ["get authorino ", 1, "forbidden"]], "cannot read Authorino")):
            r = self.run_it(state)
            self.assertEqual((1, []), (r.returncode, [c["args"] for c in self.writes]), message)
            self.assertRegex(r.stdout, message)

    def test_a_lost_password_is_not_replaced(self):
        r = self.run_it([["get secret/maas-db-config pvc/maas-postgres", 0, "persistentvolumeclaim/maas-postgres"]])
        self.assertEqual(1, r.returncode)
        self.assertIn("password of the database is lost", r.stdout)
        self.assertFalse([c for c in self.writes if "Secret" in c["stdin"]])

    def test_a_gateway_that_can_be_reached_from_outside_is_an_error(self):
        for state, message in ((["get service maas-default", 0, "LoadBalancer"], "its Service is LoadBalancer"),
                               (["get routes", 0, "made-by-itself maas-default-gateway-openshift-default\n"], "through Route: made-by-itself"),
                               (["get routes", 1, "forbidden"], "cannot read the Routes")):
            r = self.run_it([state])
            self.assertEqual(1, r.returncode, r.stdout)
            self.assertIn(message, r.stdout)
            self.assertFalse([c for c in self.writes if "datasciencecluster" in c["args"]], "no key service behind an open gateway")

    def test_what_is_not_ready_is_an_error(self):
        for state, message in ((["get datasciencecluster .*ModelsAsAServiceReady", 0, "False"], "Models-as-a-Service: not there"),
                               (["get deployment authorino .*SSL_CERT_FILE", 0, ""], "TLS settings of Authorino did not stay"),
                               (["wait gateway", 1, "timed out"], "timed out"), (["rollout status deployment/maas-postgres", 1, "timed out"], "timed out"),
                               (["get secret authorino-server-cert", 1, "not found"], "the certificate of Authorino: not there")):
            r = self.run_it([state])
            self.assertEqual(1, r.returncode, r.stdout)
            self.assertIn(message, r.stdout)
            self.assertNotIn("the model gateway is ready", r.stdout)

    def test_authorino_without_the_volume_of_the_guide(self):
        file = "/var/run/secrets/kubernetes.io/serviceaccount/service-ca.crt"
        r = self.run_it([["get deployment authorino .*mountPath", 0, "/tmp"], ["get deployment authorino .*SSL_CERT_FILE", 0, file]])
        self.assertEqual(0, r.returncode, r.stdout)
        self.assertIn("SSL_CERT_FILE=" + file, self.calls[self.first("set env")]["args"])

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
        down = ["get kuadrant .*Ready", 0, "False"]
        r = self.run_it([down, ["get pods -A", 0, "openshift-operators kuadrant-operator-1\n"]], "kuadrant-ready.sh")
        self.assertEqual((1, ["delete pod kuadrant-operator-1 -n openshift-operators --wait=false"]), (r.returncode, [c["args"] for c in self.writes]))
        r = self.run_it([down, ["get pods -A", 0, ""]], "kuadrant-ready.sh")
        self.assertIn("was not found", r.stdout)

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
        # what the script checks before it starts must cover everything it could overwrite
        with open(os.path.join(ROOT, "scripts/gateway-enable.sh")) as f:
            script = f.read()
        for d in docs:
            if d["metadata"].get("labels", {}).get("app.kubernetes.io/managed-by") == "dust-install" and d["kind"] != "NetworkPolicy":
                self.assertRegex(script, "[/.](%s|%s)" % (d["metadata"]["name"], d["metadata"]["name"].replace("maas-default-gateway", re.escape("$GW"))))
        with open(os.path.join(ROOT, "gitops/bootstrap/operators/gateway/rhcl.yaml")) as f:
            sub = next(d for d in yaml.safe_load_all(f) if d["kind"] == "Subscription")["spec"]
        self.assertEqual(("Manual", "rhcl-operator.v1.5.2"), (sub["installPlanApproval"], sub["startingCSV"]))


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
