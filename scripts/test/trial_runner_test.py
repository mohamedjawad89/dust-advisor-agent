"""Offline tests of scripts/test/trial/trial.sh: the cluster is trial_world.py. The scripts model-setup.sh and model-key.sh have their own tests, so here they only leave a note."""
import json, os, re, shutil, subprocess, sys, tempfile, unittest

import yaml

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(HERE + "/../..")
API, HOST = "https://api.example.com:6443", "trial-model.dust-trial.svc.cluster.local"
KEYNS = "models-as-a-service"


STUB_SETUP = """#!/usr/bin/env bash
set -euo pipefail
echo "setup $MAIN_HOST:$MAIN_PORT $SECOND_HOST:$SECOND_PORT" >> "$NOTES"
"$PYTHON" "$(dirname "$0")/model-objects.py" | oc apply -f -
"""
STUB_KEY = """#!/usr/bin/env bash
echo "key $*" >> "$NOTES"
"""


class Runner(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.dir = os.path.realpath(folder.name)
        repo = self.repo = self.dir + "/repo"
        for part in ("scripts/test/trial", "gitops/bootstrap/templates"):
            shutil.copytree(ROOT + "/" + part, repo + "/" + part, ignore=shutil.ignore_patterns("__pycache__"))
        shutil.copy(ROOT + "/scripts/model-objects.py", repo + "/scripts/")
        os.mkdir(self.dir + "/bin")
        for path, text in ((repo + "/scripts/model-setup.sh", STUB_SETUP), (repo + "/scripts/model-key.sh", STUB_KEY),
                           (self.dir + "/bin/oc", '#!/bin/sh\nexec "%s" -S "%s" "$@"\n' % (sys.executable, HERE + "/trial_world.py"))):
            with open(path, "w") as f:
                f.write(text)
            os.chmod(path, 0o755)
        gateway = {"kind": "Gateway", "metadata": {"name": "maas-default-gateway"}}
        self.world = {"objects": {"gateway openshift-ingress maas-default-gateway": gateway}, "log": [{"n": 0, "what": "ready"}], "arrivals": 0, "pod": "trial-model-1/0 ", "gateway_keys": ["id-1", "id-2"], "limits": [], "calls": []}
        self.env = {"PATH": self.dir + "/bin:" + os.environ["PATH"], "HOME": self.dir, "TMPDIR": self.dir, "PYTHON": sys.executable, "WORLD": self.dir + "/world", "NOTES": self.dir + "/notes",
                    "CLUSTER": API, "RESULTS": self.dir + "/results", "SETTLE": "0", "WAIT_S": "0", "PYTHONDONTWRITEBYTECODE": "1",
                    "PYYAML": os.path.dirname(os.path.dirname(yaml.__file__))}
        with open(self.env["NOTES"], "w"):
            pass

    def run_it(self, *command, bash=(), **env):
        with open(self.env["WORLD"], "w") as f:
            json.dump(self.world, f)
        r = subprocess.run(["bash", *bash, self.repo + "/scripts/test/trial/trial.sh", *command], env={k: v for k, v in {**self.env, **env}.items() if v is not None}, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, universal_newlines=True)
        with open(self.env["WORLD"]) as f:
            self.world = json.load(f)
        self.assertNotIn("Traceback", r.stdout)
        for text in (r.stdout, json.dumps(self.world["calls"])):
            self.assertFalse(re.search("trial-key-[0-9a-f]|dHJpYWwta2V5L", text), "a test key is in the output or in an argument")
        return r.returncode, r.stdout

    def changes(self):
        return [c for c in self.world["calls"] if c.split()[0] in ("create", "apply", "delete", "start-build", "patch") and "--dry-run=client" not in c]

    def notes(self):
        with open(self.env["NOTES"]) as f:
            return f.read().splitlines()

    def refuses(self, text, *command, **env):
        self.world["calls"] = []
        code, out = self.run_it(*command, **env)
        self.assertEqual(1, code, out)
        self.assertIn(text, out)
        self.assertEqual([], self.changes(), out)

    def up(self):
        code, out = self.run_it("up")
        self.assertEqual(0, code, out)

    def test_from_start_to_end(self):
        before = dict(self.world["objects"])
        self.up()
        objects = self.world["objects"]
        keys = objects["secret dust-trial trial-keys"]["data"]
        self.assertTrue(keys["first"] != keys["second"])
        self.assertEqual({keys["first"], keys["second"]}, {d["data"]["api-key"] for k, d in objects.items() if "maas-upstream" in k})
        self.assertEqual("USER 1001", re.search("USER.*", json.dumps(objects["buildconfig dust-install installer"]["spec"]["source"]["dockerfile"]))[0].split("\\n")[0])
        self.assertEqual(["setup %s:8443 %s:8443" % (HOST, HOST), "key "], self.notes())
        code, out = self.run_it("run")
        self.assertEqual(0, code, out)
        self.assertEqual(5, out.count("passed: /"), out)
        self.assertIn("passed: calls tls limit key", out)
        self.assertIn("limit: dust-main is stopped after 1 calls", out)
        self.assertIn("changed key: the gateway uses the new one", out)
        self.assertEqual("setup %s:8443 %s:8443" % (HOST, HOST), self.notes()[-1])
        small, = [x for x in self.world["limits"] if x["limit"] != 7100000]
        self.assertRegex(small["window"], r"^[1-9]\d{1,3}m$")   # not the window of the usual limit: its tokens are used already
        # everything is as "up" left it: the first key, the usual limit
        objects = self.world["objects"]
        main = objects["externalmodel %s dust-main" % KEYNS]["spec"]["externalProviderRefs"][0]["ref"]["name"].replace("dust-", "maas-upstream-")
        self.assertEqual(keys["first"], objects["secret %s %s" % (KEYNS, main)]["data"]["api-key"])
        self.assertEqual({7100000}, {r["tokenRateLimits"][0]["limit"] for r in objects["maassubscription %s dust" % KEYNS]["spec"]["modelRefs"]})
        texts = ""
        for name in os.listdir(self.env["RESULTS"]):
            with open(self.env["RESULTS"] + "/" + name) as f:
                texts += f.read()
        self.assertEqual(20, len(os.listdir(self.env["RESULTS"])), "four files for each of five")
        self.assertNotIn("trial-key-", texts)
        objects["cronjob dust-model model-key"] = {"metadata": {"name": "model-key"}}
        code, out = self.run_it("down")
        self.assertEqual(0, code, out)
        self.assertIn("gateway keys revoked: 2", out)
        self.assertEqual([], self.world["gateway_keys"])
        self.assertEqual(before, self.world["objects"], "nothing is left, and nothing else is gone")

    def test_a_part_that_fails_stops_the_trial(self):
        self.up()
        self.world["fault"] = "no check"
        code, out = self.run_it("run")
        self.assertEqual(1, code, out)
        self.assertIn("NOT PASSED", out)
        self.assertIn("PROBLEM: certificate, unknown-authority: the call was sent", out)
        self.assertIn("PROBLEM: certificate, other-name: the call was sent", out)
        self.assertIn("tls did not pass, so the trial stops here. No real key goes into the cluster", out)
        self.assertNotIn("==> limit", out)
        self.assertEqual("setup %s:8443 %s:8443" % (HOST, HOST), self.notes()[-1], "put back also after a failure")

    def test_a_log_that_is_not_whole(self):
        self.up()
        self.world["fault"] = "restart"
        code, out = self.run_it("calls")
        self.assertEqual(1, code)
        self.assertIn("the made-up service was replaced during the calls", out)
        for pod in ("", "trial-model-1/1 ", "trial-model-1/0 trial-model-2/0 "):
            self.world.update(fault="", pod=pod)
            code, out = self.run_it("calls")
            self.assertEqual(1, code)
            self.assertIn("is not one pod that has run all the time", out)

    def test_another_cluster(self):
        self.refuses("oc is signed in to " + API, "up", CLUSTER="https://api.other.example.com:6443")
        self.refuses("CLUSTER is not set", "up", CLUSTER=None)
        self.world["admin"] = "no"
        self.refuses("as a cluster admin first", "up")
        for wrong in ((), ("x",), ("up", "x"), ("down", "x"), ("calls", "leave-keys")):
            self.assertEqual(3, self.run_it(*wrong)[0], wrong)

    def test_up_only_on_an_empty_base(self):
        clean = dict(self.world["objects"])
        label = {"app.kubernetes.io/managed-by": "dust-install"}
        for key in ("namespace  dust-app", "namespace  dust-install", "namespace  dust-model", "namespace  dust-trial", "secret %s maas-upstream-main-0123456789" % KEYNS, "externalmodel %s dust-main" % KEYNS,
                    "externalprovider %s x" % KEYNS, "maasauthpolicy %s dust" % KEYNS, "maassubscription %s dust" % KEYNS, "maasmodelref %s x" % KEYNS):
            self.world["objects"] = {**clean, key: {"metadata": {"name": key.split(" ")[2], "labels": label}}}
            self.refuses("was not made by this script" if "dust-trial" in key else "there already", "up")
        self.world["objects"] = {}
        self.refuses("there is no model gateway", "up")
        self.world["objects"] = clean
        for kind in ("namespace", "gateway", "secret", "externalmodel", "crd"):
            self.world["fault"] = "cannot read " + kind
            self.refuses("Nothing is changed", "up")

    def test_never_next_to_the_demo(self):
        self.up()
        self.world["objects"].update({"crd  applications.argoproj.io": {"metadata": {"name": "applications.argoproj.io"}}, "application openshift-gitops dust-gateway": {"metadata": {"name": "dust-gateway"}}})
        for command in ("up", "run", "down"):
            self.refuses("the demo is installed here", command)

    def test_never_with_another_model(self):
        self.up()
        self.world["objects"]["externalprovider %s dust-main-0123456789" % KEYNS] = {"metadata": {"name": "dust-main-0123456789", "labels": {"app.kubernetes.io/managed-by": "dust-install"}}, "spec": {"endpoint": "model.example.com"}}
        for command in ("calls", "down"):
            self.refuses("a model in the gateway leads to another address", command)

    def test_what_down_does_not_touch(self):
        self.refuses("there is no trial", "down")
        self.up()
        self.world["objects"]["namespace  dust-app"]["metadata"]["annotations"] = {}
        self.refuses("namespace dust-app was not made by the trial", "down")

    def test_down_when_a_key_cannot_be_revoked(self):
        self.up()
        self.world["objects"]["cronjob dust-model model-key"] = {"metadata": {"name": "model-key"}}
        kept = set(self.world["objects"])
        for fault, text in (("gateway down", "the gateway does not list its keys, so nothing is removed"), ("one key stays", "key id-2 is not revoked, so nothing is removed")):
            self.world["fault"] = fault
            code, out = self.run_it("down")
            self.assertEqual(1, code)
            self.assertIn(text, out)
            self.assertEqual(set(), kept - set(self.world["objects"]))
        code, out = self.run_it("down", "leave-keys")
        self.assertEqual(0, code, out)
        self.assertIn("WARN: the gateway keys of the trial are not revoked", out)

    def test_down_after_a_start_that_failed(self):
        before = dict(self.world["objects"])
        self.world["fault"] = "build"
        code, out = self.run_it("up")
        self.assertEqual(1, code)
        self.assertIn("the image could not be built", out)
        self.assertEqual(1, self.run_it("up")[0], "not twice")
        self.world["fault"] = ""
        code, out = self.run_it("down")
        self.assertEqual(0, code, out)
        self.assertEqual(before, self.world["objects"])

    def test_the_results_stay_outside_the_repository(self):
        self.up()
        self.refuses("RESULTS is not set", "calls", RESULTS=None)
        self.refuses("must be outside this repository", "calls", RESULTS=self.repo + "/x")

    def test_no_key_with_tracing(self):
        code, _ = self.run_it("up", bash=("-x",))
        self.assertEqual(0, code)
        code, out = self.run_it("key", bash=("-xv",))
        self.assertEqual(1, code, "the log shows no call with the old key")
        self.assertIn("unknown: changed key", out)
        for part in ("calls", "key"):
            self.assertEqual(0, self.run_it(part, bash=("-xv",))[0])


if __name__ == "__main__":
    unittest.main()
