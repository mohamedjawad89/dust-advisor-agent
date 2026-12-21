"""Offline tests of scripts/test/trial/trial.sh: the cluster is trial_world.py. model-setup.sh runs as it is where
that matters. model-key.sh has its own
tests, so here it only makes a key."""
import json, os, re, shutil, signal, subprocess, sys, tempfile, time, unittest

import yaml

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(HERE + "/../..")
API, HOST = "https://api.example.com:6443", "trial-model.dust-trial.svc.cluster.local"
KEYNS = "models-as-a-service"


# What is left of model-setup.sh in the tests that are not about it: it takes a minute of a test with all its checks
STUB_SETUP = """#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
printf '{"kind": "CronJob", "metadata": {"name": "model-key", "namespace": "dust-model"}}' | oc apply -f -
python3 scripts/model-objects.py | oc apply -f -
"""
STUB_KEY = """#!/usr/bin/env bash
rc=0
oc make-key "$@" || rc=$?
if [ "${1:-}" = renew ]; then
  for i in 1 2 3 4 5 6 7 8 9 10; do ! oc make-key seen || break; sleep 0.3; done
  oc make-key gone
fi
exit $rc
"""


RESERVED = ["%s %s %s" % (kind, KEYNS, name) for kind, name in (("externalmodel", "dust-main"), ("externalmodel", "dust-second"), ("maasmodelref", "dust-main"), ("maassubscription", "dust"), ("maasauthpolicy", "dust"),
                                                              ("externalprovider", "dust-main-0123456789"), ("secret", "maas-upstream-second-0123456789"))]


class Runner(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.dir = os.path.realpath(folder.name)
        repo = self.repo = self.dir + "/repo"
        for part in ("scripts/test/trial", "gitops/bootstrap/templates"):
            shutil.copytree(ROOT + "/" + part, repo + "/" + part, ignore=shutil.ignore_patterns("__pycache__"))
        for name in ("model-objects.py", "model-setup.sh", "owner.sh", "ready.sh", "cluster-api.sh"):
            shutil.copy(ROOT + "/scripts/" + name, repo + "/scripts/")
        shutil.copytree(ROOT + "/gitops/platform/model", repo + "/gitops/platform/model")
        os.mkdir(self.dir + "/bin")
        for path, text in ((self.dir + "/bin/python3", '#!/bin/sh\nexec "%s" "$@"\n' % sys.executable), (repo + "/scripts/model-key.sh", STUB_KEY),
                           (self.dir + "/bin/oc", '#!/bin/sh\nexec "%s" -S "%s" "$@"\n' % (sys.executable, HERE + "/trial_world.py"))):
            with open(path, "w") as f:
                f.write(text)
            os.chmod(path, 0o755)
        gateway = {"kind": "Gateway", "metadata": {"name": "maas-default-gateway"}}
        places = {"namespace  " + n: {"kind": "Namespace", "metadata": {"name": n}} for n in ("models-as-a-service", "openshift-ingress", "redhat-ai-gateway-infra", "kuadrant-system")}
        places["pod openshift-ingress gateway-1"] = {"kind": "Pod", "metadata": {"name": "gateway-1"}, "spec": {"containers": [{"name": "istio-proxy"}]}, "status": {"containerStatuses": [{"name": "istio-proxy", "state": {"running": {}}, "restartCount": 0}]}}
        self.world = {"objects": {"gateway openshift-ingress maas-default-gateway": gateway, **places}, "log": [{"n": 0, "what": "ready"}], "arrivals": 0, "pod": "trial-model-1/0 ", "gateway_keys": [], "limits": [], "used": {}, "order": [], "count": 0, "calls": []}
        self.env = {"PATH": self.dir + "/bin:" + os.environ["PATH"], "HOME": self.dir, "TMPDIR": self.dir, "PYTHON": sys.executable, "WORLD": self.dir + "/world",
                    "CLUSTER": API, "RESULTS": self.dir + "/results", "SETTLE": "0", "WAIT_S": "0", "INTERVAL": "0", "PYTHONDONTWRITEBYTECODE": "1",
                    "PYYAML": os.path.dirname(os.path.dirname(yaml.__file__))}

    def save(self):
        with open(self.env["WORLD"], "w") as f:
            json.dump(self.world, f)

    def load(self):
        with open(self.env["WORLD"]) as f:
            self.world = json.load(f)

    def run_it(self, *command, bash=(), **env):
        self.save()
        r = subprocess.run(["bash", *bash, self.repo + "/scripts/test/trial/trial.sh", *command], env={k: v for k, v in {**self.env, **env}.items() if v is not None}, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, universal_newlines=True)
        self.load()
        self.assertNotIn("Traceback", r.stdout)
        for text in (r.stdout, json.dumps(self.world["calls"])):
            self.assertFalse(re.search("trial-key-[0-9a-f]|dHJpYWwta2V5L|SECRET|c2stb2FpL", text), "a test key is in the output or in an argument")
        return r.returncode, r.stdout

    def changes(self):
        return [c for c in self.world["calls"] if c.split()[0] in ("create", "apply", "delete", "start-build", "patch") and "--dry-run=client" not in c]

    def quick(self):
        with open(self.repo + "/scripts/model-setup.sh", "w") as f:
            f.write(STUB_SETUP)

    def usual(self):
        """Whether the gateway has the settings that "up" makes: port, keys, limit."""
        o = self.world["objects"]
        keys, model = o["secret dust-trial trial-keys"]["data"], lambda n: o["externalmodel %s dust-%s" % (KEYNS, n)]
        for n, key in (("main", "first"), ("second", "second")):
            name = model(n)["spec"]["externalProviderRefs"][0]["ref"]["name"].replace("dust-", "maas-upstream-")
            if model(n)["metadata"]["annotations"]["maas.opendatahub.io/port"] != "8443" or o["secret %s %s" % (KEYNS, name)]["data"]["api-key"] != keys[key]:
                return False
        return {7100000} == {r["tokenRateLimits"][0]["limit"] for r in o["maassubscription %s dust" % KEYNS]["spec"]["modelRefs"]}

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
        self.assertTrue(self.usual())
        self.assertEqual(["note dust/keys=possible dust/keys-before=none", "key"], self.world["order"], "written down before there is a key")
        self.assertEqual("USER 1001", re.search("USER.*", json.dumps(objects["buildconfig dust-install installer"]["spec"]["source"]["dockerfile"]))[0].split("\\n")[0])
        code, out = self.run_it("tls")   # the step itself removes the providers and Secrets of the other two ports
        self.assertEqual(0, code, out)
        self.assertEqual(2, len([k for k in self.world["objects"] if "maas-upstream" in k]))
        self.quick()
        code, out = self.run_it("run")
        self.assertEqual(0, code, out)
        self.assertEqual(12, out.count("passed: /"), out)
        self.assertIn("passed: closed calls tls limit key renew", out)
        self.assertIn("limit: dust-main is stopped after 1 calls", out)
        self.assertIn("changed key: the gateway uses the new one", out)
        self.assertTrue(self.usual())
        self.assertRegex(out, r"settings: externalproviders/dust-\w+-[0-9a-f]{10}@\d+ .*secrets/maas-upstream-second-")
        code, out = self.run_it("limit")   # again, with a window of its own
        self.assertEqual(0, code, out)
        self.assertEqual(["61m", "62m"], [x["window"] for x in self.world["limits"] if x["limit"] != 7100000])
        texts = ""
        for name in os.listdir(self.env["RESULTS"]):
            with open(self.env["RESULTS"] + "/" + name) as f:
                texts += f.read()
        self.assertEqual(62, len(os.listdir(self.env["RESULTS"])), "four files for each of fourteen, and six of renew")
        self.assertNotIn("trial-key-", texts)
        self.assertIn("Window of the small limit: 61m", texts)
        code, out = self.run_it("down")
        self.assertEqual(0, code, out)
        self.assertIn("gateway keys revoked: 1", out)
        self.assertEqual([], self.world["gateway_keys"])
        self.assertEqual(before, self.world["objects"], "nothing is left, and nothing else is gone")

    def test_a_renewal(self):
        self.quick()
        self.world["gateway_keys"] = ["old-1"]
        self.up()
        self.world["order"] = []
        code, out = self.run_it("renew")
        self.assertEqual(0, code, out)
        self.assertEqual(["note dust/keys=possible", "key"], self.world["order"], "written down before there is a key")
        for text in ("ok: renewal: a pod started with another key and refused it", "ok: cold restart: a model answers the old key", "ok: new key: a model answers it", "ok: no key in arguments",
                     "ok: run again, twice: the key in use is the same", "ok: revoked key: it is refused"):
            self.assertIn(text, out)
        self.assertEqual(["old-1", "id-11"], self.world["gateway_keys"])
        self.assertEqual([], [k for k in self.world["objects"] if k.endswith((" advisor", " trial-watch"))])
        self.assertEqual(0, self.run_it("search")[0])

    def test_a_renewal_that_is_not_as_it_must_be(self):
        self.quick()
        self.up()
        for change, text in (({"fault": "no new key"}, "unknown: renewal: it did not fail at the restart"), ({"fault": "renewal goes well"}, "unknown: renewal: it did not fail at the restart"),
                             ({"fault": "no restart"}, "unknown: renewal: no pod was seen that started with the new key"), ({"fault": "the old key is refused"}, "unknown: renewal: no pod was seen"),
                             ({"fault": "another key"}, "unknown: new key: it is not the one that the pod refused"),
                             ({"fault": "old key is lost"}, "PROBLEM: renewal: the restart failed, but the old key is not in place"),
                             ({"fault": "new key does not work"}, "unknown: new key: it is not shown that it worked"), ({"fault": "a key too many"}, "PROBLEM: run again"),
                             ({"fault": "revoked key works on"}, "PROBLEM: revoked key: five minutes later it is not refused (still works)"),
                             ({"leak": "sk-oai-SECRET-of-id-11\n"}, "PROBLEM: log of openshift-ingress/gateway-1, istio-proxy: the key of dust-app/advisor-model, key")):
            self.world.update({"fault": "", "leak": "", **change})
            for name in ("advisor-model", "advisor-model-next", "advisor-model-previous"):
                self.world["objects"].pop("secret dust-app " + name, None)
            self.world.update(gateway_keys=[], made=0)
            self.save()
            subprocess.run([self.dir + "/bin/oc", "make-key"], env=self.env, stdout=subprocess.DEVNULL)
            self.load()
            code, out = self.run_it("renew")
            self.assertEqual(1, code, change)
            self.assertIn(text, out)
            self.assertIn("NOT PASSED", out)

    def test_what_is_used(self):
        self.quick()
        pod = lambda name: {"metadata": {"name": name}, "spec": {"nodeName": "one", "containers": [{"name": "c", "resources": {"requests": {"cpu": "500m", "memory": "1Gi"}}}]}, "status": {"phase": "Running", "containerStatuses": [{"name": "c", "restartCount": 0, "state": {"running": {}}}]}}
        self.world["objects"].update({"pod openshift-ingress gateway-1": pod("gateway-1"), "pod kuadrant-system limits": pod("limits"), "pod redhat-ai-gateway-infra keys": pod("keys"),
                                      "node  one": {"metadata": {"name": "one"}, "status": {"allocatable": {"cpu": "7500m", "memory": "30Gi"}}},
                                      "persistentvolumeclaim redhat-ai-gateway-infra data": {"metadata": {"name": "data"}, "spec": {"storageClassName": "fast"}, "status": {"capacity": {"storage": "1Gi"}}}})
        self.up()
        code, out = self.run_it("measure")
        self.assertEqual(0, code, out)
        for text in ("ok: delay: all 40 calls worked", "seen: openshift-ingress, 1 pods: idle 0.25 processors, 0.5 GiB; in use at most 0.25 processors, 0.5 GiB in ", " readings; reserved 0.50 processors, 1.0 GiB",
                     "seen: worker 1: 1.50 processors, 3.0 GiB of 7.50 processors, 30.0 GiB are reserved, by all pods on it", "seen: volume redhat-ai-gateway-infra/data: 0.25 of 1.0 GiB, storage class fast"):
            self.assertIn(text, out)
        self.world["fault"] = "no numbers"
        code, out = self.run_it("measure")
        self.assertEqual(1, code)
        self.assertIn("unknown: openshift-ingress: what it uses, because", out)
        self.assertIn("NOT ALL MEASURED", out)
        self.assertNotIn("No real key", out)

    def test_who_has_no_right(self):
        self.quick()
        self.world["objects"]["httproute models-as-a-service maas"] = {"metadata": {"name": "maas"}}
        self.up()
        code, out = self.run_it("closed")
        self.assertEqual(0, code, out)
        self.assertIn("ok: route from a namespace without the label", out)
        self.assertEqual(14, len(re.findall("^ok: route in .* may not make one$", out, re.M)), out)
        self.assertEqual(7, len(re.findall("^ok: .* may not make or change a route in models-as-a-service .5 questions.$", out, re.M)), out)
        self.assertEqual(7, len(re.findall("^ok: .* may not make a namespace or change its label .15 questions.$", out, re.M)), out)
        self.assertEqual(25, len(re.findall(r"^ok: .* is refused \(status 40[13]\)$", out, re.M)), out)
        self.assertEqual(2, out.count("ok: control: the account that has the right gets a key"))
        self.assertNotIn("httproute dust-trial trial-route", self.world["objects"])
        self.assertEqual({}, self.world["strangers"])

    def test_who_has_a_right_too_many(self):
        self.quick()
        self.world["objects"]["httproute redhat-ai-gateway-infra maas"] = {"metadata": {"name": "maas"}}
        self.up()
        sa = "system:serviceaccount:"
        # in one run what does not hide the other, and each kind of check also alone
        for change, texts in (({"route": "True/Accepted "}, ["PROBLEM: route from a namespace without the label"]),
                              ({"route": "", "may": [sa + "dust-app:advisor route in models-as-a-service", "trial-person route in redhat-ai-gateway-infra"], "open": ["dust-model/default key-any", "dust-app/advisor key-dust", "dust-install/default call-nothing"],
                                "rights": [[sa + "dust-model:default", "update", "namespaces", "dust-app"], ["system:authenticated:oauth", "patch", "httproutes", ""], ["system:serviceaccounts:dust-install", "update", "httproutes", "maas"]]},
                               ["the gateway says nothing about it", "PROBLEM: route in models-as-a-service: dust-app/advisor may make one", "PROBLEM: route in redhat-ai-gateway-infra: person may make one",
                                "PROBLEM: dust-model/default may make a namespace or change its label (update dust-app)", "PROBLEM: person may make or change a route in redhat-ai-gateway-infra (patch, patch maas)",
                                "PROBLEM: dust-install/default may make or change a route in redhat-ai-gateway-infra (update maas)", "PROBLEM: arrivals: 1 requests came",
                                "PROBLEM: dust-model/default: it got a new key without a named subscription, which is revoked again", "PROBLEM: dust-app/advisor: it got a new key for the subscription dust, which is revoked",
                                "PROBLEM: dust-install/default: a call without a key was answered"]),
                              ({"rights": [["system:serviceaccounts", "update", "httproutes", ""]], "route": "False/NoMatchingParent "}, ["PROBLEM: dust-app/default may make or change", "the gateway says False/NoMatchingParent"])):
            self.not_passed(change, texts)

    def test_a_refusal_that_shows_nothing(self):
        self.quick()
        self.up()
        for change, texts in (({"fault": "no rights known"}, ["unknown: whether person may make a namespace"]), ({"fault": "an answer is missing"}, ["unknown: whether person may make a namespace"]),
                              ({"fault": "no routes"}, ["an admin cannot make one either"]), ({"fault": "other refusal"}, ["It failed for another reason"]),
                              ({"fault": "no new keys"}, ["unknown: control: the account that has the right gets no key either (status 403)"]),
                              ({"groups": "dust-app/advisor"}, ["unknown: dust-app/advisor: the cluster gives its token another name or other groups"])):
            self.not_passed(change, texts)

    def not_passed(self, change, texts):
        self.world.update({"fault": "", "may": [], "open": [], "rights": [], "groups": "", "route": "False/NotAllowedByListeners ", **change})
        code, out = self.run_it("closed")
        self.assertEqual(1, code, change)
        for text in texts + ["NOT PASSED"]:
            self.assertIn(text, out)
        self.assertEqual({}, self.world["strangers"])

    def test_a_key_that_a_stranger_got_is_not_forgotten(self):
        self.quick()
        self.up()
        note = lambda: self.world["objects"]["namespace  dust-trial"]["metadata"]["annotations"].get("dust/unsettled")
        self.world.update(fault="cut", open=["dust-app/advisor key-dust"])   # the pod ends while it revokes: the next one does it
        code, out = self.run_it("closed")
        self.assertEqual(1, code)
        for text in ('"what": "issued", "name": "key-dust", "id": "stranger-2"', "no key of dust-app/advisor is left", "PROBLEM: dust-app/advisor: it got a new key for the subscription dust, and that key is NOT known to be revoked",
                     "unknown: dust-app/advisor: its tries broke off", "NOT PASSED"):
            self.assertIn(text, out)
        self.assertEqual(({}, ""), (self.world["strangers"], note()))
        for fault in ("stays", "broken for others"):   # not settled: nobody else tries, and neither a new try nor "down" forgets it
            self.world["fault"] = fault
            code, out = self.run_it("closed")
            self.assertEqual(1, code)
            self.assertIn("it is not known whether a key of", out)
            owner, left = note(), dict(self.world["strangers"])
            self.assertTrue(owner)
            for command, text in (("closed", "an earlier try is not settled"), ("down", "so nothing is removed")):
                self.world["fault"] = "no list"
                code, out = self.run_it(command)
                self.assertEqual((1, owner, left), (code, note(), self.world["strangers"]))
                self.assertIn(text, out)
                self.assertIn('"what": "asking"', out, "what the pod wrote is still there")
            self.world["fault"] = ""
            whole = json.dumps(self.world)
            self.run_it("closed")
            self.assertEqual(({}, ""), (self.world["strangers"], note()))
        self.world = json.loads(whole)
        code, out = self.run_it("down")
        self.assertEqual((0, {}), (code, self.world["strangers"]), out)
        self.world = {**json.loads(whole), "fault": "no list"}
        code, out = self.run_it("down", "leave-keys")
        self.assertEqual(0, code, out)
        self.assertIn("WARN: a key that an account without the right got can be left", out)

    def test_nobody_is_refused_by_a_gateway_that_works_for_nobody(self):
        self.quick()
        self.up()
        self.world["fault"] = "gateway down"
        code, out = self.run_it("closed")
        self.assertEqual(1, code)
        self.assertIn("so a refusal of the others shows nothing", out)

    def test_a_part_that_fails_stops_the_trial(self):
        self.quick()
        self.up()
        self.world["fault"] = "no check"
        code, out = self.run_it("run")
        self.assertEqual(1, code, out)
        self.assertIn("NOT PASSED", out)
        self.assertIn("PROBLEM: certificate, unknown-authority: the call was sent", out)
        self.assertIn("PROBLEM: certificate, other-name: the call was sent", out)
        self.assertIn("tls did not pass, so the trial stops here. No real key goes into the cluster", out)
        self.assertNotIn("==> limit", out)
        self.assertTrue(self.usual())

    def test_the_usual_settings_come_back_after_an_error(self):
        self.quick()
        self.up()
        for part in ("limit", "tls", "key"):
            for fault, pod, text in (("restart", "trial-model-1/0 ", "was replaced during the calls"), ("settings change", "trial-model-1/0 ", "were changed during the calls")):
                if fault != "restart" and part != "limit":
                    continue
                self.world.update(fault=fault, pod=pod)
                code, out = self.run_it(part)
                self.assertEqual(1, code)
                self.assertIn(text, out)
                self.assertIn("the usual settings are back", out)
                self.assertTrue(self.usual(), (part, fault))
        self.world.update(fault="limit is not written", pod="trial-model-1/0 ")   # the answer was lost, the limit is there
        code, out = self.run_it("limit")
        self.assertIn("cannot set the small limit", out)
        self.assertTrue(self.usual())

    def test_the_usual_settings_come_back_after_an_interruption(self):
        self.quick()
        self.up()
        for part, how, code in (("limit", signal.SIGTERM, 143), ("key", signal.SIGHUP, 143), ("tls", signal.SIGTERM, 143)):
            self.world["fault"] = "never ends"
            self.world["objects"].pop("job dust-app trial-calls", None)
            self.save()
            with subprocess.Popen(["bash", self.repo + "/scripts/test/trial/trial.sh", part], env={**self.env, "WAIT_S": "0.2"}, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, universal_newlines=True) as p:
                for _ in range(600):
                    time.sleep(0.1)
                    self.load()
                    job = self.world["objects"].get("job dust-app trial-calls")
                    if job and job["spec"]["template"]["spec"]["containers"][0]["command"][-1] == part:
                        break
                self.assertFalse(self.usual(), part)
                p.send_signal(how)
                out = p.communicate(timeout=60)[0]
            self.load()
            self.assertEqual(code, p.returncode, out)
            self.assertIn("the usual settings are back", out)
            self.assertTrue(self.usual(), part)

    def test_a_gateway_that_keeps_the_changed_key(self):
        """A second attempt must not pass with what the first one left."""
        self.quick()
        self.up()
        self.assertEqual(0, self.run_it("calls")[0])
        self.assertEqual(0, self.run_it("key")[0])
        self.world["stuck_key"] = "second"
        code, out = self.run_it("key")
        self.assertEqual(1, code, out)
        self.assertIn("PROBLEM: key of dust-main: call 1 did not come with the key first", out)
        self.assertNotIn("==> key", out, "no change is tried")
        self.world["stuck_key"] = "first"
        code, out = self.run_it("key")
        self.assertEqual(1, code, out)
        self.assertIn("PROBLEM: key of dust-main: call 1 did not come with the key second", out)

    def test_when_the_usual_settings_do_not_come_back(self):
        self.quick()
        self.up()
        foreign = "secret %s maas-upstream-main-0123456789" % KEYNS
        self.world["fault"] = "somebody else"   # makes a Secret with one of our names while the calls run
        code, out = self.run_it("key")
        self.assertEqual(1, code)
        self.assertIn("the usual settings are NOT back", out)
        self.assertIn("trial.sh restore", out)
        self.assertIn(foreign, self.world["objects"])
        self.world["fault"] = ""
        self.refuses("not made by the trial, in " + KEYNS, "restore")
        del self.world["objects"][foreign]
        self.assertEqual(0, self.run_it("restore")[0])
        self.assertTrue(self.usual())

    def test_a_log_that_is_not_whole(self):
        self.quick()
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
        label = {"labels": {"app.kubernetes.io/managed-by": "dust-install"}}
        for key in ("namespace  dust-app", "namespace  dust-install", "namespace  dust-model", "namespace  dust-trial", "secret %s x" % KEYNS, "externalprovider %s x" % KEYNS, "maasmodelref %s x" % KEYNS):
            self.world["objects"] = {**clean, key: {"metadata": {"name": key.split(" ")[2], **label}}}
            self.refuses("was not made by this script" if "dust-trial" in key else "there already", "up")
        for key in RESERVED:   # with nobody's label, and also when it looks like ours
            for more in ({}, {"annotations": {"dust/trial": "yes"}}):
                self.world["objects"] = {**clean, key: {"metadata": {"name": key.split(" ")[2], **more}}}
                self.refuses("there already in " + KEYNS, "up")
        self.world["objects"] = {**clean, "secret %s somebody" % KEYNS: {"metadata": {"name": "somebody"}}}
        self.up()
        self.world["objects"] = {}
        self.refuses("there is no model gateway", "up")
        self.world["objects"] = clean
        for kind in ("namespace", "gateway", "secret", "externalmodel", "crd"):
            self.world["fault"] = "cannot read " + kind
            self.refuses("Nothing is changed", "up")

    def test_never_next_to_the_demo(self):
        self.quick()
        self.up()
        self.world["objects"].update({"crd  applications.argoproj.io": {"metadata": {"name": "applications.argoproj.io"}}, "application openshift-gitops dust-gateway": {"metadata": {"name": "dust-gateway"}}})
        for command in ("up", "run", "down"):
            self.refuses("the demo is installed here", command)

    def test_never_with_things_of_somebody_else(self):
        """After "up": nothing is changed, revoked or removed next to something with our names that is not ours."""
        self.up()
        whole = json.dumps(self.world["objects"])
        for key in RESERVED:
            self.world["objects"] = {**json.loads(whole), key: {"metadata": {"name": key.split(" ")[2]}}}
            for command in ("limit", "restore", "down"):
                self.refuses("not made by the trial, in " + KEYNS, command)
        for ns in ("dust-app", "dust-model", "dust-install"):
            for command in ("calls", "restore", "down"):
                self.world["objects"] = json.loads(whole)
                self.world["objects"]["namespace  " + ns]["metadata"]["annotations"] = {}
                self.refuses("namespace %s was not made by the trial" % ns, command)
            del self.world["objects"]["namespace  " + ns]
            self.refuses("namespace %s is missing" % ns, "calls")
        self.world["objects"] = json.loads(whole)
        for d in self.world["objects"].values():
            if d.get("kind") == "ExternalProvider":
                d["spec"]["endpoint"] = "model.example.com"
        self.refuses("leads to another address", "down")
        self.world["objects"] = {}
        for command in ("down", "restore", "calls"):
            self.refuses("there is no trial", command)

    def test_a_foreign_model_after_a_start_that_failed(self):
        self.world["fault"] = "build"
        self.assertEqual(1, self.run_it("up")[0])
        self.world["fault"], self.world["objects"][RESERVED[0]] = "", {"metadata": {"name": "dust-main"}}
        self.refuses("not made by the trial, in " + KEYNS, "down")
        self.assertIn(RESERVED[0], self.world["objects"])

    def test_down_when_a_key_cannot_be_revoked(self):
        self.quick()
        self.up()
        whole, stop = json.dumps(self.world["objects"]), "so nothing is removed"
        for fault in ("gateway down", "one key stays"):
            self.world["fault"] = fault
            code, out = self.run_it("down")
            self.assertEqual(1, code)
            self.assertIn(stop, out)
            self.assertEqual(1, len(self.world["gateway_keys"]))
            self.assertEqual(set(), set(json.loads(whole)) - set(self.world["objects"]))
        self.world["fault"] = ""
        del self.world["objects"]["cronjob dust-model model-key"]   # without it nobody can tell
        code, out = self.run_it("down")
        self.assertEqual(1, code)
        self.assertIn(stop, out)
        self.world["objects"] = {**json.loads(whole), "job dust-model model-key": {"metadata": {"name": "model-key"}, "state": ""}}
        code, out = self.run_it("down")
        self.assertEqual(1, code)
        self.assertIn("a Job that makes a key is still running", out)
        self.assertEqual(1, len(self.world["gateway_keys"]))
        code, out = self.run_it("down", "leave-keys")
        self.assertEqual(0, code, out)
        self.assertIn("WARN: the gateway keys of the trial are not revoked", out)

    def test_keys_from_before_are_left_alone(self):
        self.quick()
        self.world["gateway_keys"] = ["old-1", "old-2"]
        code, out = self.run_it("up")
        self.assertEqual(0, code, out)
        self.assertIn("WARN: the account has working keys from before. They are left alone: old-1 old-2", out)
        code, out = self.run_it("down")
        self.assertEqual(0, code, out)
        self.assertEqual(["old-1", "old-2"], self.world["gateway_keys"])

    def test_no_key_without_a_note(self):
        self.quick()
        for fault in ("no notes", "gateway down"):
            self.world["fault"] = fault
            code, out = self.run_it("up")
            self.assertEqual(1, code, out)
            self.assertEqual([], self.world["gateway_keys"])
            self.world["fault"] = ""
            self.assertEqual(0, self.run_it("down")[0])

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
        self.quick()
        self.up()
        self.refuses("RESULTS is not set", "calls", RESULTS=None)
        self.refuses("must be outside this repository", "calls", RESULTS=self.repo + "/x")

    def test_no_key_with_tracing(self):
        code, _ = self.run_it("up", bash=("-x",))
        self.assertEqual(0, code)
        self.quick()
        self.assertEqual(0, self.run_it("key", bash=("-xv",))[0])


if __name__ == "__main__":
    unittest.main()
