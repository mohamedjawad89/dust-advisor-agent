"""Offline tests of install.sh, the bootstrap chart and the step scripts."""
import json, os, re, shutil, subprocess, sys, tempfile, unittest
from concurrent.futures import ThreadPoolExecutor

import yaml

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
KEY, KEY2 = "sk-test-main-7f3a91", "sk-test-second-c04e"
COMMIT = "0123456789abcdef0123456789abcdef01234567"

# Writes one line for each call: program, arguments, environment, standard input. Answers from the file state.json:
# a list of [regular expression for the arguments, exit code, output].
FAKE = r'''#!%s
import json, os, re, sys
here = os.path.dirname(os.path.abspath(__file__))
name, args = os.path.basename(__file__), " ".join(sys.argv[1:])
stdin = sys.stdin.read() if re.search(r"(^| )-f -( |$)", args) or name == "ensure" else ""
with open(here + "/calls", "a") as f:
    f.write(json.dumps({"name": name, "args": args, "env": dict(os.environ), "stdin": stdin}) + "\n")
for pattern, code, out in json.load(open(here + "/state.json")):
    if re.search(pattern, name + " " + args):
        out = out.replace("@stdin", stdin)
        (sys.stderr if code else sys.stdout).write(out)
        sys.exit(code)
''' % sys.executable

READY = [
    ["^oc auth can-i", 0, "yes\n"],
    ["^git ls-remote", 0, COMMIT + "\trefs/heads/main\n"],
    ["ingresses.config.openshift.io", 0, "apps.example.test"],
    ["get argocd openshift-gitops", 0, "4Gi"],
    ["get application .*operationState.phase", 0, "Succeeded"],
    ["get route", 0, "gitops.example.test"],
    ["get job install-.*succeeded", 0, "1//"],
]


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
        full = {"PATH": self.dir + ":/usr/bin:/bin", "HOME": self.dir, "INSTALL_ENV": settings, "WATCH_S": "0", **(env or {})}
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
        return r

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
        self.assertEqual({"inference.llm-d.ai/ipp-managed": "true"}, secret["metadata"]["labels"])
        self.assertTrue(all("--server-side" in c["args"] for c in self.calls if '"kind":"Secret"' in c["stdin"]),
                        "else oc keeps a second copy of the key in a note on the Secret")
        app, = self.applications()
        self.assertEqual(COMMIT, app["spec"]["source"]["targetRevision"])
        values = app["spec"]["source"]["helm"]["valuesObject"]
        self.assertEqual("base", values["part"])
        self.assertEqual((COMMIT, "model.example.com", "443", "/v1/chat/completions", "granite-a"),
                         tuple(values["env"][k] for k in ("REPO_COMMIT", "MAIN_HOST", "MAIN_PORT", "MAIN_PATH", "MAIN_MODEL")))
        self.assertNotIn("SECOND_HOST", values["env"])
        self.assertNotIn("automated", app["spec"].get("syncPolicy", {}))
        self.assertTrue(any("delete clusterrolebinding dust-installer-base" in c["args"] for c in self.calls))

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
                (good + "PROVIDER_MODEL=m\nPROVIDER_KEY=%s\nPROVIDER_ENDPOINT=https://me:%s@a.example/v1\n" % (KEY, KEY), "must look like https"),
                ("REPO_URL=https://me:%s@git.example.com/dust.git\n" % KEY, "REPO_URL must be"),
                ("REPO_URL=<your repository>\n", "not filled in")):
            r = self.run_it(text=text)
            self.assertEqual(1, r.returncode, message)
            self.assertIn(message, r.stdout)
            self.assertEqual([], self.applications())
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
        r = self.run_it(state=[["operationState.phase", 0, "Failed"], ["get job install-operators .*succeeded", 0, "/1/"],
                               ["logs job/install-operators", 0, "FAILED: rhods-operator\n"]])
        self.assertEqual(1, r.returncode)
        self.assertIn("step operators, last lines:\nFAILED: rhods-operator", r.stdout)
        self.assertTrue(any("delete clusterrolebinding dust-installer-base" in c["args"] for c in self.calls))

    def test_one_step_again(self):
        spec = {"serviceAccountName": "installer", "containers": [{"name": "step"}]}
        state = [["get job install-rhoai .*dust-install/part", 0, "base"], ["get job install-rhoai .*activeDeadline", 0, "3600"],
                 ["get job install-rhoai .*spec.template.spec", 0, json.dumps(spec)]]
        for end, code in (("1//", 0), ("/1/", 1)):
            r = self.run_it("--step", "rhoai", state=[["get job again-rhoai", 0, end]] + state)
            self.assertEqual(code, r.returncode, r.stdout)
            job, = [json.loads(c["stdin"]) for c in self.calls if c["args"].startswith("create -f")]
            self.assertEqual((spec, 3600), (job["spec"]["template"]["spec"], job["spec"]["activeDeadlineSeconds"]))
            self.assertIn("delete clusterrolebinding dust-installer-again", self.calls[-1]["args"])
            self.assertEqual([], self.secrets())

    def test_step_secrets_writes_the_key_again(self):
        r = self.run_it("--step", "secrets", state=[["get job install-secrets", 1, ""]])
        self.assertEqual((0, 1, []), (r.returncode, len(self.secrets()), self.applications()))


class Chart(unittest.TestCase):
    def render(self, part):
        out = subprocess.run(["helm", "template", "dust", "gitops/bootstrap", "--set", "part=" + part, "--set-string", "env.REPO_COMMIT=" + COMMIT],
                             cwd=ROOT, stdout=subprocess.PIPE, check=True).stdout
        return [d for d in yaml.safe_load_all(out) if d]

    def test_steps_and_rights(self):
        with open(os.path.join(ROOT, "scripts/install-step.sh")) as f:
            script = f.read()
        listed = re.search(r"^# Steps, in order: (.*)$", script, re.M)[1].split()
        with open(os.path.join(ROOT, "gitops/bootstrap/values.yaml")) as f:
            steps = yaml.safe_load(f)["steps"]
        self.assertEqual(listed, [s["name"] for s in steps])
        self.assertEqual(listed, re.findall(r"^([a-z-]+)\)$", script, re.M))
        for part in ("base", "gateway"):
            docs = self.render(part)
            jobs = {d["metadata"]["name"]: d for d in docs if d["kind"] == "Job"}
            for d in jobs.values():
                pod = d["spec"]["template"]["spec"]
                self.assertEqual("installer", pod["serviceAccountName"])
                text = json.dumps(d)
                self.assertNotIn("--token", text)
                self.assertNotIn("secretRef", text, "no Job of the installer gets a key")
                self.assertTrue(all(c["securityContext"]["runAsNonRoot"] for c in pod["containers"]))
            close = jobs["install-close-" + part]
            self.assertEqual("PostSync,SyncFail", close["metadata"]["annotations"]["argocd.argoproj.io/hook"])
            binding, = [d for d in docs if d["kind"] == "ClusterRoleBinding"]
            self.assertIn(binding["metadata"]["name"], close["spec"]["template"]["spec"]["containers"][0]["command"])
            for s in steps:
                self.assertEqual(s["part"] == part, "install-" + s["name"] in jobs)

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
    def run_it(self, channel):
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d)
        with open(d + "/oc", "w") as f:
            f.write(FAKE)
        os.chmod(d + "/oc", 0o755)
        empty = json.dumps({"items": []})
        catalog = {"items": [{"metadata": {"name": "rhods-operator"}, "status": {"channels": [
            {"name": "stable-3.x", "entries": [{"name": n} for n in channel]}]}}]}
        sub = {"metadata": {"name": "rhods-operator"}, "spec": {"name": "rhods-operator", "installPlanApproval": "Manual", "startingCSV": "rhods-operator.3.5.4"},
               "status": {"installedCSV": "rhods-operator.3.5.4"}}
        plans = {"items": [{"metadata": {"name": "p1"}, "spec": {"approved": False, "clusterServiceVersionNames": ["rhods-operator.3.5.4"]}},
                           {"metadata": {"name": "p2"}, "spec": {"approved": False, "clusterServiceVersionNames": ["rhods-operator.3.5.5"]}}]}
        with open(d + "/state.json", "w") as f:
            json.dump([["get packagemanifests", 0, json.dumps(catalog)], ["get ns", 0, "default"], ["-A", 0, empty],
                       ["get subscriptions", 0, json.dumps({"items": [sub]})], ["get installplans", 0, json.dumps(plans)],
                       ["get csv", 0, "Succeeded"]], f)
        with open(os.path.join(ROOT, "gitops/bootstrap/operators/rhoai.yaml")) as f:
            wanted = f.read()
        r = subprocess.run([sys.executable, os.path.join(ROOT, "scripts/ensure-operators.py")], env={"PATH": d + ":/usr/bin:/bin"}, input=wanted,
                           stdout=subprocess.PIPE, stderr=subprocess.STDOUT, universal_newlines=True, timeout=60)
        with open(d + "/calls") as f:
            return r, [json.loads(line)["args"] for line in f]

    def test_only_the_fixed_version_is_approved(self):
        r, calls = self.run_it(["rhods-operator.3.5.5", "rhods-operator.3.5.4"])
        self.assertEqual(0, r.returncode, r.stdout)
        self.assertEqual(["p1"], [re.search(r"installplan (\S+)", c)[1] for c in calls if c.startswith("patch installplan")])

    def test_a_version_that_is_not_offered_stops_at_once(self):
        r, calls = self.run_it(["rhods-operator.3.5.5"])
        self.assertEqual(1, r.returncode)
        self.assertIn("does not offer rhods-operator.3.5.4. It offers: rhods-operator.3.5.5", r.stdout)
        self.assertFalse(any(c.startswith("apply") for c in calls))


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

    def test_ready_for_older_settings_is_not_ready(self):
        r, _ = self.run_it([["conditions", 0, "True/2/1"], ["get datasciencecluster -o", 0, "mine"], self.SHOW])
        self.assertEqual(1, r.returncode)
        self.assertIn("DashboardReady: no pods", r.stdout)


def each(suite):
    for t in suite:
        yield from each(t) if isinstance(t, unittest.TestSuite) else (t,)


if __name__ == "__main__":   # every test has its own folder and its own fakes, so four run at a time
    def one(test):
        result = unittest.TestResult()
        test.run(result)
        return test, result.failures + result.errors
    with ThreadPoolExecutor(4) as pool:
        done = list(pool.map(one, each(unittest.defaultTestLoader.loadTestsFromModule(sys.modules["__main__"]))))
    for test, problems in done:
        for _, text in problems:
            print("FAIL %s\n%s" % (test.id(), text))
    failed = sum(1 for _, problems in done if problems)
    print("%d tests, %d failed" % (len(done), failed))
    sys.exit(1 if failed or not done else 0)
