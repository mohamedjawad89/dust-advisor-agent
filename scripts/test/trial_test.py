"""Offline tests of the made-up model service of the gateway's trial, over real TLS on 127.0.0.1."""
import base64, contextlib, http.client, io, json, os, re, socket, ssl, subprocess, sys, tempfile, time, unittest
from unittest import mock

import yaml

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "trial"))
import client  # noqa: E402
import gateway_check as g  # noqa: E402
import key_search  # noqa: E402
import measure  # noqa: E402
import model_service as m  # noqa: E402
import refused_check as r  # noqa: E402

KEYS = {"first": "trial-key-SECRET-1", "second": "trial-key-SECRET-2"}


class Refused(unittest.TestCase):
    """The verdicts of refused_check.py."""
    LOG = [{"n": 0, "what": "ready"}]

    def said(self, account="a/x", answer=lambda method, path, bearer, body=None: (403, {}), names=tuple(r.TRIES), run=r.attempt):
        out, (user, groups) = [], r.identity(account)
        send = lambda method, path, bearer, body=None: (201, {"status": {"userInfo": {"username": user, "groups": groups}}}) if path == r.REVIEW else answer(method, path, bearer, body)
        run(account, "TOKEN", out.append, send, 0, **({"names": names} if run is r.attempt else {}))
        return out

    def both(self, *some, revoked="revoked"):
        """These tries between two controls."""
        answer = lambda method, path, *_: (200, {"status": revoked}) if method == "DELETE" else (201, {"key": "SECRET", "id": "mine"})
        control = self.said("a/right", answer, ("key-dust",))
        return control + [x for one in some for x in one] + control

    def words(self, said, lines=LOG, since=1, accounts=("a/x",)):
        out = r.judge(said, lines, since, "a/right", list(accounts))
        self.assertNotIn("SECRET", " ".join(out))
        return [x.split(":")[0] for x in out], "\n".join(out)

    def test_what_is_asked(self):
        asked = []
        self.said(answer=lambda method, path, bearer, body=None: (asked.append((method, path, bearer, body)), (403, {}))[1])
        self.assertEqual([r.KEYS_PATH] * 2 + [r.CHAT] * 3, [x[1] for x in asked])
        with open(os.path.join(HERE, "../../gitops/platform/model/model-key.py")) as f:
            self.assertIn(json.dumps({**r.WANTED, "name": "dust-advisor"}), f.read(), "but for the name it is the request that works")
        self.assertEqual({k: v for k, v in r.WANTED.items() if k != "subscription"}, asked[1][3])
        self.assertEqual(["TOKEN"] * 3 + [""], [x[2] for x in asked[:4]])
        self.assertNotIn(asked[4][2], ("", "TOKEN"))

    def test_refused(self):
        words, _ = self.words(self.both(self.said(), self.said("b/y")), accounts=("a/x", "b/y"))
        self.assertEqual(["ok"] * 13, words)

    def test_not_a_refusal(self):
        for status in (0, 200, 302, 400, 404, 429, 500, 503):
            words, text = self.words(self.both(self.said(answer=lambda *a: (status, {}))))
            self.assertEqual({"PROBLEM" if status == 200 else "unknown", "ok"}, set(words), text)
            self.assertNotIn("a/x: a new key for the subscription dust is refused", text)

    def test_the_control(self):
        no = self.said("a/right", names=("key-dust",))
        for said in (no + self.said() + no, self.both(self.said())[:-len(no) - 1] + no):
            self.assertIn("unknown: control", self.words(said)[1])
        self.assertIn("PROBLEM: a/right: it got a new key for the subscription dust, and that key is NOT known", self.words(self.both(self.said(), revoked="active"))[1])
        self.assertIn("unknown: tries", self.words(self.said())[1])

    def test_a_key_for_a_stranger(self):
        for gone, key_id, text in (("revoked", "id-1", "is revoked again"), ("active", "id-1", "NOT known to be revoked. It may work for 30 days, id: id-1"), ("revoked", "../x", "id: not known"), ("revoked", None, "id: not known")):
            for status in (201, 500):   # an answer with a key in it counts, whatever its status
                said = self.said(answer=lambda method, path, *a: (200, {"status": gone}) if method == "DELETE" else (status, {"key": "SECRET", "id": key_id}) if path == r.KEYS_PATH else (403, {}))
                words, out = self.words(self.both(said))
                self.assertEqual(["PROBLEM", "PROBLEM"], words[:2])
                self.assertIn(text, out)
                self.assertEqual("revoked again" in text, r.settled(said))

    def test_a_pod_that_ends_at_any_point(self):
        whole = self.said(answer=lambda method, path, *a: (200, {"status": "revoked"}) if method == "DELETE" else (201, {"key": "SECRET", "id": "id-1"}) if path == r.KEYS_PATH else (403, {}))
        self.assertTrue(r.settled(whole))
        self.assertIn({"what": "issued", "name": "key-dust", "id": "id-1"}, whole)
        for n in range(len(whole)):
            self.assertFalse(r.settled(whole[:n]), n)
            self.assertIn("unknown", self.words(self.both(whole[:n]))[0])
        self.assertIn("NOT known to be revoked", self.words(self.both(whole[:4]))[1])
        self.assertTrue(r.settled(self.said()))
        for status in (0, 302, 500, 504):   # the key can have been made all the same
            self.assertFalse(r.settled(self.said(answer=lambda *a: (status, {}))))

    def test_clean(self):
        for name, stays, listed, good in ((r.NAME, False, 200, True), ("other", False, 200, True), (r.NAME, True, 200, False), (r.NAME, False, 403, False), (None, False, 200, False)):
            there = {"id-1": name, "id-2": "other"}
            def answer(method, path, bearer, body=None):
                if method == "DELETE":
                    if not stays:
                        del there[path.split("/")[-1]]
                    return 200, {"status": "revoked"}
                n = body["pagination"]["offset"]
                return listed, {"data": [{"id": k, "name": v} for k, v in there.items()][n:n + 1], "has_more": n + 1 < len(there)}
            said = self.said(answer=answer, run=r.clean)
            self.assertEqual(good, r.settled(said), said)
            self.assertIn("id-2", there)
            self.assertEqual("id-1" in there, name != r.NAME or stays or listed != 200)

    def test_rights(self):
        who, routes = ["a/x", "person"], ["models-as-a-service/one", "redhat-ai-gateway-infra/two"]
        asked = r.ask(who, routes)["items"]
        self.assertEqual(2 * (2 * 5 + 15), len(asked))
        text = lambda change=lambda i, x: {"allowed": False}, some=asked: "\n".join(json.dumps({**x, "status": change(i, x)}, indent=1) for i, x in enumerate(some))
        judged = lambda *a: [x.split(":")[0] for x in r.rights(text(*a), who, routes)]
        self.assertEqual(["ok"] * 6, judged())
        self.assertEqual(["ok"] * 6, [x.split(":")[0] for x in r.rights(json.dumps({"items": [{**x, "status": {"allowed": False}} for x in asked]}), who, routes)])
        for i, x in enumerate(asked):   # each question counts by itself
            for status, word in (({"allowed": True}, "PROBLEM"), ({"allowed": False, "evaluationError": "x"}, "unknown"), ({}, "unknown")):
                self.assertEqual(1, judged(lambda n, _: status if n == i else {"allowed": False}).count(word))
        self.assertIn("unknown", judged(lambda i, x: {"allowed": False}, asked[1:]))
        self.assertIn("unknown", [x.split(":")[0] for x in r.rights(text().replace('"system:serviceaccounts:a"', '"other"'), who, routes)])

    def test_what_arrived_or_is_not_whole(self):
        said = self.said()
        arrived = self.LOG + [{"n": 1, "what": "arrival", "id": 1}, {"n": 2, "what": "outcome", "id": 1, "status": 401}]
        self.assertEqual("PROBLEM", self.words(self.both(said), arrived)[0][0])
        self.assertNotIn("PROBLEM", self.words(self.both(said), arrived, 3)[0])
        for bad in (said[:-1], said[:2] + said[4:], said + said, [], said + self.said("b/y")):
            self.assertIn("unknown", self.words(self.both(bad))[0], bad)
        for lines, since in ((self.LOG, 0), (self.LOG, 2), ([], 1), (arrived[:2], 2), ([{"n": 1, "what": "ready"}], 1)):
            self.assertIn("unknown", self.words(self.both(said), lines, since)[0])
        self.assertIn("unknown", self.words(self.both(said), accounts=("a/x", "b/y"))[0])
        said[1]["same"] = False
        self.assertIn("unknown: a/x: the cluster gives its token another name", self.words(self.both(said))[1])

    def test_as_a_command(self):
        with tempfile.TemporaryDirectory() as d:
            for name, lines in (("tries", self.both(self.said())), ("one", self.said()), ("log", self.LOG), ("broken", ["x"]), ("cut", self.said()[:-1])):
                with open(d + "/" + name, "w") as f:
                    f.write("".join(json.dumps(x) + "\n" for x in lines))
            run = lambda *a: subprocess.run([sys.executable, "-I", os.path.join(HERE, "trial/refused_check.py"), *a], stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            code = lambda *a: run(*a).returncode
            self.assertEqual(0, code("judge", d + "/tries", d + "/log", "since=1", "allowed=a/right", "a/x"))
            self.assertEqual(2, code("judge", d + "/broken", d + "/log", "since=1", "allowed=a/right", "a/x"))
            self.assertEqual(2, code("judge", d + "/tries", d + "/none", "since=1", "allowed=a/right", "a/x"))
            self.assertEqual([0, 1, 2], [code("settled", d + "/" + n) for n in ("one", "cut", "broken")])
            asked = json.loads(run("ask", "a/x", "person", "route=models-as-a-service/one").stdout)
            with open(d + "/answers", "w") as f:
                f.write("".join(json.dumps({**x, "status": {"allowed": False}}) for x in asked["items"]))
            self.assertEqual(0, code("rights", d + "/answers", "a/x", "person", "route=models-as-a-service/one"))
            self.assertEqual(2, code("rights", d + "/answers", "a/x", "person", "route=models-as-a-service/two"))
            self.assertEqual(2, code("rights", d + "/log", "a/x"))
            for wrong in ((), ("judge", d + "/tries", d + "/log", "since=1", "allowed=a/right"), ("judge", d + "/tries", d + "/log", "a/x", "b/y"), ("try", "x"), ("ask",), ("ask", "x"), ("rights", d + "/log")):
                self.assertEqual(3, code(*wrong), wrong)


class Client(unittest.TestCase):
    """client.py, with calls that are made up."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.file = folder.name + "/key"
        self.put("sk-oai-SECRET\n")
        patch = mock.patch.dict(os.environ, KEY=self.file)
        patch.start()
        self.addCleanup(patch.stop)
        os.environ.pop("ONLY", None)

    def put(self, text):
        with open(self.file, "w") as f:
            f.write(text)

    def test_the_key_in_the_file_changes(self):
        """The gateway takes the first key all the time. What the file holds later must not look like a refusal."""
        for later in ("", "sk-oai-OTHER"):
            self.put("sk-oai-SECRET\n")
            sent, out = [], io.StringIO()

            def post(body, timeout, key=None):
                sent.append(key)
                self.put(later)
                return (200, "", json.dumps(m.play("ok", "")[1]).encode()) if key == "sk-oai-SECRET" else (401, "", b"")

            with mock.patch.object(client, "post", post), mock.patch.dict(os.environ, PAUSE="0", PATIENCE="0.2"), contextlib.redirect_stdout(out):
                self.assertEqual(0, client.main(["watch"]))
            self.assertEqual(["works", "still works"], [json.loads(x)["is"] for x in out.getvalue().splitlines()])
            self.assertEqual({"sk-oai-SECRET"}, set(sent))
            self.assertLess(1, len(sent))
        self.put("\n")
        with contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual([1, 1], [client.main([x]) for x in ("serve", "watch")])
        self.assertNotIn("works", out.getvalue())

    def serve(self, *answers, **env):
        out, answers = [], iter(answers)
        with mock.patch.dict(os.environ, **env):
            ready = client.serve(out.append, "sk-oai-SECRET", lambda n, key: next(answers), 0)
        self.assertNotIn("SECRET", json.dumps(out))
        return ready, [x["is"] for x in out]

    def watch(self, answers, patience=100):
        out, time = [], iter(range(1000))
        client.watch(out.append, "sk-oai-SECRET", lambda n, key: answers[min(n, len(answers)) - 1], 0, patience, lambda: next(time))
        return [x["is"] for x in out]

    def test_serve(self):
        self.assertEqual((True, ["answered"]), self.serve((200, True)))
        self.assertEqual((True, ["not answered", "not answered", "answered"]), self.serve((401, False), (401, False), (200, False), (200, True)))
        self.assertEqual((True, ["answered"]), self.serve((200, True), ONLY=client.mark("sk-oai-SECRET")))
        self.assertEqual((False, ["not the key it wants"]), self.serve(ONLY="other"))

    def test_watch(self):
        good, no, broken = (200, True), (401, False), (503, False)
        self.assertEqual(["works", "refused"], self.watch([good, good, no]))
        self.assertEqual(["works", "still works"], self.watch([good]))
        self.assertEqual(["works", "still works"], self.watch([good, no, no, good]))
        self.assertEqual(["works", "still works"], self.watch([good, broken]), "an error is not a refusal")
        for never in ([no], [broken], [(200, False)]):
            self.assertEqual(["unclear"], self.watch(never))


class Measure(unittest.TestCase):
    def test_quantities(self):
        self.assertEqual([0.25, 2, 2**29, 1e9, 0], [measure.number(x) for x in ("250m", "2", "512Mi", "1G", 0)])
        for bad in ("", "x", "1Xi", "-1", None):
            self.assertRaises(ValueError, measure.number, bad)

    def test_what_a_pod_reserves(self):
        c = lambda cpu, **more: {"resources": {"requests": {"cpu": cpu}}, **more}
        stays = lambda cpu: c(cpu, restartPolicy="Always")
        for want, spec in ((3, {"containers": [c("1"), c("2")]}), (5, {"containers": [c("1")], "initContainers": [c("5")]}), (3, {"containers": [c("1")], "initContainers": [stays("2")]}), (0, {"containers": [{}]}),
                           (5, {"containers": [c("1")], "initContainers": [c("5"), stays("2")]}), (7, {"containers": [c("1")], "initContainers": [stays("2"), c("5")]}),
                           (6, {"containers": [c("1")], "initContainers": [stays("2"), c("1"), stays("3"), c("1")]}), (5.5, {"containers": [c("1")], "initContainers": [c("5")], "overhead": {"cpu": "500m"}}),
                           (6, {"containers": [c("1")], **c("6")}), (2.5, {"containers": [c("4")], "overhead": {"cpu": "500m"}, **c("2")})):
            self.assertEqual([want, 0], measure.asked({"spec": spec}), spec)
        whole = {"containers": [{"resources": {"requests": {"cpu": "1", "memory": "1Ki"}}}], **c("6")}
        self.assertEqual([6, 1024], measure.asked({"spec": whole}), "only what is asked for the pod as a whole")

    def pod(self, name, phase="Running", worker="one", **states):
        """states: the kind of container -> its state. None is a container that has no status."""
        spec, status = {"containers": [], "nodeName": worker}, {"phase": phase}
        for kind, state in (states or {"container": "running"}).items():
            spec.setdefault(kind + "s", []).append({"name": kind[0]})
            if state is not None:
                status[kind + "Statuses"] = [{"name": kind[0], "state": {state: {}} if state else {}}]
        return {"metadata": {"name": name, "namespace": "kuadrant-system"}, "spec": spec, "status": status}

    def row(self, name, containers="c", cpu="1m"):
        return {"metadata": {"name": name}, "timestamp": "2030-01-01T00:00:00Z", "containers": [{"name": c, "usage": {"cpu": cpu, "memory": "1Mi"}} for c in containers]}

    def test_a_number_that_is_missing(self):
        """It is never a zero."""
        pod, row = self.pod, self.row
        a, b, prepares, waits = pod("a"), pod("b"), pod("b", "Pending", initContainer="running", container="waiting"), pod("b", "Pending", container="waiting")
        two = lambda **states: pod("b", container="running", **states)
        silent = pod("b")   # two containers, of which only one has a status
        silent["spec"]["containers"].append({"name": "d"})
        for pods, rows, code, there in (([a, b], [row("a"), row("b")], 0, True), ([a, b], [row("a")], 0, False), ([a], [], 0, False), ([a], [row("a")], 1, False), ([a], [row("a", "x")], 0, False), ([a], [row("a", cpu="?")], 0, False),
                                        ([a, prepares], [row("a")], 0, False), ([a, prepares], [row("a"), row("b", "i")], 0, True), ([a, prepares], [row("a"), row("b", "ic")], 0, False), ([a, waits], [row("a")], 0, True),
                                        ([prepares], [], 1, False), ([waits], [], 1, False),
                                        # a container without a status, next to others that are measured
                                        ([a, pod("b", container=None)], [row("a")], 0, False), ([a, pod("b", container="")], [row("a")], 0, False), ([a, silent], [row("a"), row("b")], 0, False), ([a, silent], [row("a"), row("b", "cd")], 0, False),
                                        ([a, two(initContainer=None)], [row("a"), row("b")], 0, False), ([a, two(ephemeralContainer=None)], [row("a"), row("b")], 0, False),
                                        ([a, two(initContainer="terminated")], [row("a"), row("b")], 0, True), ([a, two(ephemeralContainer="running")], [row("a"), row("b", "ce")], 0, True), ([a, two(ephemeralContainer="running")], [row("a"), row("b")], 0, False),
                                        ([a, pod("b", "Pending", None, container=None)], [row("a")], 0, True),   # no worker yet
                                        # numbers of something that is not there
                                        ([a], [row("a"), row("gone", cpu="100")], 0, False), ([a], [row("a", "cx")], 0, False), ([a], [row("a"), row("a")], 0, False), ([a, waits], [row("a"), row("b")], 0, False)):
            seen = measure.used(lambda *x: (code if x[1] == "--raw" else 0, json.dumps({"items": rows if x[1] == "--raw" else pods})))
            self.assertEqual(there, seen["kuadrant-system"] is not None, (pods, rows))
            if there:
                self.assertEqual({d["metadata"]["name"]: sorted(c["name"] for c in d["containers"]) for d in rows}, seen["kuadrant-system"]["measured"])
        self.assertEqual({None}, set(measure.used(lambda *a: (1, "")).values()))
        for idle, busy in (([], [{}, {}]), ([{}], [{}])):
            self.assertIn("too few", measure.report(idle, busy, None)[0])

    def test_readings_that_are_not_whole(self):
        def one(n, cpu=1, pods=("a",), containers="c"):
            return {"kuadrant-system": {"cpu": cpu, "memory": 0, "measured": {p: list(containers) for p in pods}, "first": "2030-01-01T00:0%d:00Z" % n, "last": "2030-01-01T00:0%d:30Z" % n}}
        lost, idle = {"kuadrant-system": None}, [one(0)]
        here = [self.pod("a")]
        run = lambda *a: (0, json.dumps({"items": here if "pods" in a else []}))
        said = lambda idle, busy: next(x for x in measure.report(idle, busy, run) if "kuadrant-system" in x)
        self.assertIn("seen: kuadrant-system, 1 pods: idle 1.00 processors, 0.0 GiB; in use at most 5.00 processors, 0.0 GiB in 3 readings", said(idle, [one(1), one(2, 5), one(3)]))
        for before, busy, why in ((idle, [one(1), lost, one(3)], "1 of 4 readings are not complete"), (idle, [one(1), {}, one(3)], "1 of 4"), ([lost], [one(1), one(2)], "1 of 3"), (idle, [lost, lost], "2 of 3"),
                                  (idle, [one(1), one(2, pods=("a", "b")), one(3)], "its pods or containers changed"), (idle, [one(1, pods=("b",))] * 2, "its pods or containers changed"), (idle, [one(1), one(2, containers="cd"), one(3)], "its pods or containers changed"), (idle, [one(0), one(0)], "not newer")):
            self.assertRegex(said(before, busy), "^unknown: .*" + why)
        here[0] = self.pod("a", container=None)
        self.assertRegex(said(idle, [one(1), one(2)]), "^unknown: .*not clear which of its containers run")

    def test_a_line_that_was_cut_off(self):
        with tempfile.TemporaryDirectory() as d:
            with open(d + "/x", "w") as f:
                f.write('{"a": 1}\n{"a"')
            self.assertEqual([{"a": 1}], measure.read(d + "/x"))


class KeySearch(unittest.TestCase):
    FIRST, SECOND, MINE = "trial-key-" + "1a" * 16, "trial-key-" + "2b" * 16, "sk-oai-SECRET-SECRET-SECRET"

    def setUp(self):
        code = lambda text: base64.b64encode(text.encode()).decode()
        secret = lambda ns, name, **data: (ns, {"kind": "Secret", "metadata": {"name": name}, "data": {k.replace("_", "-"): code(v) for k, v in data.items()}})
        pod = lambda ns, name, **more: (ns, {"kind": "Pod", "metadata": {"name": name}, "spec": {"containers": [{"name": "c"}]}, "status": {"containerStatuses": [{"name": "c", "restartCount": 0, "state": {"running": {}}, **more}]}})
        self.objects = [secret("dust-trial", "trial-keys", first=self.FIRST, second=self.SECOND), secret("dust-app", "advisor-model", key=self.MINE), secret("dust-app", "advisor-model-next", key=""),
                        secret("models-as-a-service", "maas-upstream-main-0123456789", api_key=self.FIRST), secret("models-as-a-service", "maas-upstream-second-0123456789", api_key=self.SECOND),
                        pod("dust-trial", "service"), pod("openshift-ingress", "gateway"), pod("dust-app", "starting", state={"waiting": {}})]
        self.logs, self.fails, self.missing = {}, (), ("redhat-ods-applications",)

    def run_oc(self, *a):
        text = " ".join(a)
        if any(f in text for f in self.fails):
            return 1, b""
        if a[0] == "api-resources":
            return 0, b"pods\nevents\nsecrets\nconfigmaps\njobs.batch\n"
        if a[:2] == ("get", "namespace"):
            return 0, b"" if a[2] in self.missing else b"namespace/x"
        if a[0] == "logs":
            return 0, self.logs.get(a[1][4:] + (" previous" if "--previous" in a else ""), "nothing").encode()
        return 0, json.dumps({"items": [d for ns, d in self.objects if ns == a[a.index("-n") + 1] and (a[1] != "secrets" or d["kind"] == "Secret")]}).encode()

    def found(self):
        out = "\n".join(key_search.search(self.run_oc))
        for key in (self.FIRST, self.SECOND, self.MINE):
            self.assertNotIn(key, out)
        return [x for x in out.split("\n") if not x.startswith("seen")]

    def test_nothing(self):
        self.assertEqual(["ok: no key in arguments, settings, notes, events and logs of these namespaces"], self.found())

    def test_a_key_in_a_log_or_an_object(self):
        coded = base64.b64encode(b"Bearer " + self.MINE.encode() + b" x").decode()
        for text, says in ((self.MINE, "the key of dust-app/advisor-model, key"), (coded, "the key of dust-app/advisor-model, key"), ("x" + self.SECOND + "y", "the key of dust-trial/trial-keys, second"),
                           ("trial-key-" + "0" * 32, "something that looks like a key"), ("sk-oai-" + "A" * 30, "something that looks like a key")):
            self.logs = {"gateway": "a\n" + text + "\nb"}
            self.assertEqual(["PROBLEM: log of openshift-ingress/gateway, c: " + says], self.found())
            self.logs = {}
            for d in ({"kind": "Event", "metadata": {"name": "e"}, "message": text}, {"kind": "Job", "metadata": {"name": "e"}, "spec": {"args": [text]}}, {"kind": "Secret", "metadata": {"name": "e", "annotations": {"last": text}}, "data": {}}):
                self.objects.append(("dust-model", d))
                self.assertEqual(["PROBLEM: %s dust-model/e: %s" % (d["kind"], says)], self.found())
                self.objects.pop()

    def test_the_log_before_a_restart(self):
        self.objects[5][1]["status"]["containerStatuses"][0]["restartCount"] = 1
        self.logs = {"service previous": self.FIRST}
        self.assertEqual(["PROBLEM: log of dust-trial/service, c, before its restart: the key of dust-trial/trial-keys, first"], self.found())

    def test_a_container_without_a_state(self):
        """Next to other pods whose logs are read. A key in its log is found, and without one it is still not a pass."""
        there = {"name": "c", "restartCount": 0, "state": {"running": {}}}
        for kind, status in (("containers", {}), ("containers", {"containerStatuses": [there]}), ("initContainers", {"containerStatuses": [there]}), ("ephemeralContainers", {"containerStatuses": [there]}), ("containers", {"containerStatuses": [there, {"name": "quiet", "restartCount": 0}]})):
            spec = {"containers": [{"name": "c"}]}
            spec[kind] = spec.get(kind, []) + [{"name": "quiet"}]
            self.objects.append(("dust-trial", {"kind": "Pod", "metadata": {"name": "p"}, "spec": spec, "status": status}))
            self.logs = {}
            self.assertIn("unknown: not read: the state of container dust-trial/p, quiet", self.found())
            self.logs = {"p": self.MINE}
            self.assertIn("PROBLEM: log of dust-trial/p, quiet: the key of dust-app/advisor-model, key", self.found())
            self.objects.pop()
        self.objects.append(("dust-trial", {"kind": "Pod", "metadata": {"name": "p"}}))
        self.assertEqual(["unknown: not read: the containers of pod dust-trial/p"], self.found())

    def test_what_cannot_be_read(self):
        for fails, text in ((("logs pod/gateway",), "the log of openshift-ingress/gateway, c"), (("events",), "the objects in dust-trial"), (("api-resources",), "cannot be listed"), (("get secrets -n dust-app",), "not all in their Secrets")):
            self.fails = fails
            out = "\n".join(self.found())
            self.assertIn(text, out)
            self.assertNotIn("ok:", out)
        self.fails, self.missing = (), ("kuadrant-system",)
        self.assertEqual(["unknown: not read: namespace kuadrant-system, which is not there"], self.found())
        self.missing = ()
        for i, text in ((6, "unknown: not read: any log in openshift-ingress"), (3, "unknown: control")):
            gone = self.objects.pop(i)
            self.assertIn(text, "\n".join(self.found()))
            self.objects.insert(i, gone)
        self.objects[1][1]["data"]["key"] = ""
        self.assertIn("not all in their Secrets", self.found()[0])


class WithService(unittest.TestCase):
    """The service, with real certificates on ports of this computer."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.dir, self.lines, certs = folder.name, [], {}
        for port, host in (("right", "localhost"), ("unknown-authority", "localhost"), ("other-name", "other.invalid")):
            os.mkdir(self.dir + "/" + port)
            certs[port] = m.unknown_authority(self.dir + "/" + port, host)
        os.mkdir(self.dir + "/keys")
        os.mkdir(self.dir + "/keys/..data")   # as in a mounted Secret
        self.key("first")
        self.trust = ssl.create_default_context(cafile=certs["right"][0])
        self.trust.load_verify_locations(certs["other-name"][0])   # its authority is known, its name is wrong
        self.service = m.Service(certs, self.dir + "/keys", self.lines.append, dict.fromkeys(m.PORTS, 0), "127.0.0.1", patience=1.5)
        self.addCleanup(self.service.close)

    def key(self, name):
        with open(self.dir + "/keys/" + name, "w") as f:
            f.write(KEYS[name] + "\n")

    def call(self, case, key="first", port="right", path="/v1/chat/completions", headers=(), body=None, method="POST"):
        c = http.client.HTTPSConnection("localhost", self.service.servers[port].server_address[1], context=self.trust, timeout=20)
        self.addCleanup(c.close)
        self.sent = body or {"model": "x", "messages": [{"role": "user", "content": "trial: " + case}], "tools": [{"type": "function"}]}
        c.request(method, path, json.dumps(self.sent) if method == "POST" else None, {**({"Authorization": "Bearer " + KEYS.get(key, key)} if key else {}), **dict(headers)})
        r = c.getresponse()
        self.location, text = r.getheader("Location"), r.read().decode()
        self.assertFalse("SECRET" in json.dumps(self.lines), "a key is in the log")
        try:
            return r.status, json.loads(text)
        except ValueError:
            return r.status, text

    def merged(self, count, wrong=()):
        """The arrivals, once each one has its outcome."""
        for _ in range(50):
            arrivals, bad = m.merge(list(self.lines))
            if len(arrivals) >= count and not [b for b in bad if b.startswith("no outcome")]:
                break
            time.sleep(0.1)
        self.assertEqual((count, list(wrong)), (len(arrivals), bad), self.lines)
        self.assertFalse("SECRET" in json.dumps(self.lines), "a key is in the log")
        return arrivals

    def last(self):
        return self.merged(sum(x["what"] == "arrival" for x in self.lines))[-1]

    def raw(self, *parts, port="right"):
        """Sends bytes as they are, and returns what comes back until the end."""
        with socket.create_connection(("localhost", self.service.servers[port].server_address[1]), 10) as plain:
            with self.trust.wrap_socket(plain, server_hostname="localhost") as c:
                for part in parts:
                    c.sendall(part.encode())
                got = b""
                with contextlib.suppress(OSError):
                    while True:
                        part = c.recv(65536)
                        if not part:
                            break
                        got += part
                return got

    def connections(self):
        time.sleep(0.3)
        return [x["how"] for x in list(self.lines) if x["what"] == "connection"]


class ModelService(WithService):
    def test_answers(self):
        status, d = self.call("ok")
        self.assertEqual((200, "OK.", 30), (status, d["choices"][0]["message"]["content"], d["usage"]["total_tokens"]))
        self.assertEqual({"n": 1, "what": "arrival", "id": 1, "port": "right", "method": "POST", "path": "chat", "key": "first",
                          "outcome": {"status": 200, "bytes": len(json.dumps(self.sent)), "case": "ok", "checksum": m.checksum(self.sent), "stream": False}}, self.last())
        self.assertEqual(4999, self.call("tokens-4999")[1]["usage"]["total_tokens"])
        self.assertNotIn("usage", self.call("no-usage")[1])
        self.assertEqual((200, "this is not JSON"), self.call("broken"))
        call, = self.call("tool")[1]["choices"][0]["message"]["tool_calls"]
        self.assertEqual(m.TOOL_ARGUMENTS, call["function"]["arguments"])
        self.assertEqual(12345678901234567, json.loads(m.TOOL_ARGUMENTS)["big"])
        self.assertEqual(200, self.call("slow-1")[0])

    def test_errors(self):
        for n in (400, 401, 403, 404, 429, 500, 503, 599):
            status, d = self.call("status-%d" % n)
            self.assertEqual((n, True), (status, KEYS["first"] in d["error"]["message"]), "it repeats the key to the caller, never to the log")
        for case in ("status-200", "status-600", "slow-121", "nothing", "ok-1", "tokens-", "OK"):
            self.assertEqual(400, self.call(case)[0], case)
        for body in ([], {}, {"messages": []}, {"messages": "x"}, {"messages": [{"role": "user", "content": None}]}, {"messages": [1]}):
            self.assertEqual(400, self.call("", body=body or [0])[0], body)
        self.assertEqual(404, self.call("ok", path="/v1/SECRET")[0])
        self.assertEqual("other", self.last()["path"])
        self.assertEqual(404, self.call("ok", method="GET")[0])

    def test_a_redirect_is_counted_where_it_leads(self):
        self.assertEqual(307, self.call("redirect")[0])
        self.assertEqual((m.LANDED, "chat"), (self.location, self.last()["path"]))
        self.assertEqual((200, "landed"), (lambda s, d: (s, d["choices"][0]["message"]["content"]))(*self.call("ok", path=self.location)))
        self.assertEqual(["chat", "landed"], [a["path"] for a in self.merged(2)])
        # an arrival in any form counts, also when it is refused or not finished
        chunked = "POST /trial/landed HTTP/1.1\r\nHost: x\r\nTransfer-Encoding: chunked\r\n\r\n2\r\n{}\r\n0\r\n\r\n"
        for request, outcome in ((chunked, {"status": 411, "reason": "no usable length"}), ("POST /trial/landed HTTP/1.1\r\nHost: x\r\n\r\n", {"status": 411, "reason": "no usable length"}),
                                 ("POST /trial/landed HTTP/1.1\r\nHost: x\r\nContent-Length: 20\r\n\r\n{}", {"reason": "the body is incomplete"}),
                                 ("POST /trial/landed HTTP/1.1\r\nHost: x\r\nContent-Length: 2\r\nContent-Length: 3\r\n\r\n{}", {"status": 411, "reason": "no usable length"}),
                                 ("POST /trial/landed HTTP/1.1\r\nHost: x\r\nContent-Length: 99999999\r\n\r\n", {"status": 413, "reason": "too long"}),
                                 ("HEAD /trial/landed HTTP/1.1\r\nHost: x\r\nConnection: close\r\n\r\n", {"status": 200, "bytes": 0}), ("BREW /trial/landed HTTP/1.1\r\nHost: x\r\nConnection: close\r\n\r\n", {"status": 200, "bytes": 0})):
            before = self.merged(sum(x["what"] == "arrival" for x in self.lines))
            self.raw(request)
            arrival = self.merged(len(before) + 1)[-1]
            self.assertEqual(("landed", outcome), (arrival["path"], arrival["outcome"]), request)
        self.assertEqual([], self.connections())

    def test_two_requests_on_one_connection(self):
        body = json.dumps({"messages": [{"role": "user", "content": "trial: ok"}]})
        one = "POST /v1/chat/completions HTTP/1.1\r\nHost: x\r\nAuthorization: Bearer %s\r\nContent-Length: %d\r\n" % (KEYS["first"], len(body))
        got = self.raw(one + "\r\n" + body, "GET /x HTTP/1.1\r\nHost: x\r\nContent-Length: 30\r\n\r\nGET /trial/landed HTTP/1.1\r\n\r\n", one + "Expect: 100-continue\r\nConnection: close\r\n\r\n" + body)
        self.assertEqual([200, 404, 200], [a["outcome"]["status"] for a in self.merged(3)], "a body is never taken for a request")
        self.assertEqual((2, 1), (got.count(b"HTTP/1.1 200"), got.count(b"HTTP/1.1 100")))
        self.assertEqual([], self.connections())

    def test_a_client_that_goes_away(self):
        body = json.dumps({"messages": [{"role": "user", "content": "trial: ok"}]})
        with mock.patch.object(m.http.server.BaseHTTPRequestHandler, "end_headers", side_effect=BrokenPipeError("SECRET")):
            self.raw("GET /trial/landed HTTP/1.1\r\nHost: x\r\n\r\n")
            self.assertEqual({"status": 200, "bytes": 0, "reason": "the answer could not be sent"}, self.merged(1)[0]["outcome"])
            self.raw("GET /trial/landed HTTP/1.1\r\nHost: x\r\nExpect: 100-continue\r\n\r\n")
            self.assertEqual({"reason": "the answer could not be sent"}, self.merged(2)[1]["outcome"])
        self.assertEqual([], self.connections(), "a request came, so this is not a connection without one")
        with mock.patch.object(m, "play", side_effect=RuntimeError("SECRET")):
            self.raw("POST /v1/chat/completions HTTP/1.1\r\nHost: x\r\nContent-Length: %d\r\n\r\n%s" % (len(body), body))
            self.assertEqual({"bytes": len(body), "reason": "fault: RuntimeError"}, self.merged(3, ["RuntimeError"])[2]["outcome"])

    def test_connections_without_a_request(self):
        self.raw()
        self.assertEqual(["ended without a request"], self.connections())
        self.merged(0)
        self.raw("GET /trial/landed HTTP/1.1\r\nHost: x\r\nX-Half: SEC")
        self.assertIn("broke inside the headers", self.connections())
        self.raw("SECRET\r\n")
        self.merged(0, ["broke inside the headers", "not a request of HTTP"])
        with socket.create_connection(self.service.servers["right"].server_address, 5) as c:
            c.sendall(b"GET / HTTP/1.1\r\n\r\n")   # no TLS
            with contextlib.suppress(OSError):
                c.recv(100)
        self.assertEqual("handshake failed", self.connections()[-1])

    def test_a_first_line_that_is_not_whole_or_too_long(self):
        self.raw("GET /trial/lan")
        self.merged(0, ["ended inside the first line"])
        self.raw("GET /" + "x" * 70000 + " HTTP/1.1\r\n\r\n")
        self.merged(0, ["ended inside the first line", "not a request of HTTP"])

    def test_a_log_with_a_gap_proves_nothing(self):
        self.call("ok")
        self.call("ok")
        self.merged(2)
        lines = list(self.lines)
        for i in range(len(lines)):
            self.assertTrue(m.merge(lines[:i] + lines[i + 1:])[1] or i == len(lines) - 1 and lines[i]["what"] == "connection", i)
        self.assertTrue(m.merge([])[1])
        self.assertTrue(m.merge(lines + [{"n": len(lines), "what": "outcome", "id": 1}])[1])
        self.assertTrue(m.merge(lines + [{"n": len(lines), "what": "outcome", "id": 9}])[1])

    def test_ready_needs_the_three_open_ports(self):
        head = "  sl  local_address rem_address   st tx_queue\n"
        row = lambda local, remote, state: "   0: 00000000:%04X 0100007F:%04X %s 00000000:00000000\n" % (local, remote, state)
        good = [row(p, 0, "0A") for p in m.PORTS.values()]
        for rows, six, code in ((good, "", 0), (good, None, 0), (good[:2], good[2], 0), (good[:1], "", 1), (good[1:], "", 1), ([row(1, p, "01") for p in m.PORTS.values()], "", 1),
                                ([row(p, 9, "01") for p in m.PORTS.values()], "", 1), ([row(p, 0, "06") for p in m.PORTS.values()], "", 1), ([], "", 1)):
            files = {"/proc/net/tcp": head + "".join(rows), **({} if six is None else {"/proc/net/tcp6": head + six})}
            with mock.patch.object(sys, "argv", ["x", "--ready"]), mock.patch.object(m.os.path, "exists", files.__contains__), mock.patch("builtins.open", lambda name: io.StringIO(files[name])):
                with self.assertRaises(SystemExit) as end:
                    m.main()
            self.assertEqual(code, end.exception.code, files)

    def test_keys(self):
        for key, name in (("", "none"), ("wrong", "unknown"), ("second", "unknown")):
            self.assertEqual((401, name), (self.call("ok", key)[0], self.last()["key"]))
        self.key("second")   # a changed Secret, without a restart
        self.assertEqual((200, "second"), (self.call("ok", "second")[0], self.last()["key"]))
        self.assertNotIn("gateway_key", json.dumps(self.lines))
        self.call("ok", headers={"X-Other": "sk-oai-SECRET"})
        self.assertTrue(self.last()["gateway_key"])
        self.call("ok", "sk-oai-SECRET")
        self.assertEqual((True, "unknown"), (self.last()["gateway_key"], self.last()["key"]))
        self.call("ok", path="/x?k=sk-oai-SECRET")
        self.assertTrue(self.last()["gateway_key"])
        self.call("ok", body={"messages": [], "x": "sk-oai-SECRET"})
        self.assertTrue(self.last()["outcome"]["gateway_key"])
        with open(self.dir + "/keys/name-SECRET", "w") as f:   # only the two names count, and no other name is written
            f.write("other")
        self.assertEqual((401, "unknown"), (self.call("ok", "other")[0], self.last()["key"]))

    def test_keys_that_cannot_be_read(self):
        """The request still counts, has one outcome, and the log says that it proves nothing."""
        said, first = "the keys could not be read", self.dir + "/keys/first"
        gone = lambda path, *a, **kw: (_ for _ in ()).throw(FileNotFoundError(2, "SECRET", path))
        with mock.patch.object(m, "open", gone, create=True):   # it goes away between the look and the opening
            self.raw("GET /trial/landed HTTP/1.1\r\nHost: x\r\nConnection: close\r\n\r\n")
            arrival, = self.merged(1, [said])
            self.assertEqual(("landed", "not read", {"status": 200, "bytes": 0}), (arrival["path"], arrival["key"], arrival["outcome"]))
            self.assertEqual(500, self.call("ok")[0])
            self.assertEqual((500, said), (lambda o: (o["status"], o["reason"]))(self.merged(2, [said] * 2)[1]["outcome"]))
            self.raw("GET /trial/landed HTTP/1.1\r\nHost: x\r\nExpect: 100-continue\r\nConnection: close\r\n\r\n")
            self.merged(3, [said] * 3)
        with open(first, "wb") as f:
            f.write(b"\xff")   # not text
        self.assertEqual(500, self.call("ok")[0])
        os.remove(first)   # no key at all
        self.assertEqual(500, self.call("ok")[0])
        os.symlink(self.dir + "/nowhere", first)   # as in a mounted Secret whose content is gone
        self.key("second")   # the other key does not hide it
        self.assertEqual(500, self.call("ok")[0])
        self.assertEqual(["not read"] * 6, [a["key"] for a in self.merged(6, [said] * 6)])
        self.assertEqual([], self.connections())
        os.remove(first)   # one of the two is enough
        self.assertEqual(200, self.call("ok", "second")[0])

    def test_a_key_that_changes_between_headers_and_body(self):
        body = json.dumps({"messages": [{"role": "user", "content": "trial: ok"}]})
        request = lambda name: "POST /v1/chat/completions HTTP/1.1\r\nHost: x\r\nConnection: close\r\nAuthorization: Bearer %s\r\nContent-Length: %d\r\n\r\n" % (KEYS[name], len(body))

        def swap(path, new, count):
            for _ in range(50):   # the body follows only after the arrival is written down
                if sum(x["what"] == "arrival" for x in list(self.lines)) == count:
                    break
                time.sleep(0.02)
            with open(self.dir + "/keys/" + path, "w") as f:
                f.write(new)
            return body

        class Late:   # a part of the request that is made when it is its turn
            def __init__(self, *a):
                self.a = a

            def encode(self):
                return swap(*self.a).encode()

        self.raw(request("first"), Late("first", "changed", 1))
        self.raw(request("second"), Late("second", KEYS["second"], 2))
        self.assertEqual([("first", 200), ("unknown", 401)], [(a["key"], a["outcome"]["status"]) for a in self.merged(2)])

    def test_the_questions_of_the_key_job(self):
        ask = lambda question: self.call("", body={"messages": [{"role": "user", "content": question}]})[1]["choices"][0]["message"]
        self.assertEqual("OK.", ask("Say OK.")["content"])
        self.assertEqual({"a": 2, "b": 3}, json.loads(ask("Use the tool to add 2 and 3.")["tool_calls"][0]["function"]["arguments"]))
        with open(HERE + "/../../gitops/platform/model/model-key.py") as f:
            text = f.read()
        for question in m.QUESTIONS:
            self.assertIn('"content": "%s"' % question, text)

    def test_a_change_on_the_way_changes_the_checksum(self):
        body = {"model": "a", "messages": [{"role": "user", "content": "trial: ok"}], "tools": [{"x": 1, "y": [1, 2]}]}
        self.assertEqual(m.checksum(body), m.checksum({"tools": [{"y": [1, 2], "x": 1}], "messages": body["messages"], "model": "b"}))
        for other in ({**body, "tools": [{"x": 1, "y": [2, 1]}]}, {**body, "tools": None}, {**body, "messages": body["messages"] * 2}):
            self.assertNotEqual(m.checksum(body), m.checksum(other))

    def test_a_certificate_that_is_refused_brings_no_request(self):
        for port in ("unknown-authority", "other-name"):
            with self.assertRaises(ssl.SSLCertVerificationError):
                self.call("ok", port=port)
        self.connections()
        self.merged(0)
        refused = [x for x in self.lines if x["what"] == "connection"]
        self.assertEqual({"unknown-authority", "other-name"}, {x["port"] for x in refused})
        self.assertTrue(any("ALERT" in x.get("reason", "") for x in refused), refused)
        self.trust.check_hostname, self.trust.verify_mode = False, ssl.CERT_NONE   # a client that does not look
        for port in ("unknown-authority", "other-name"):
            self.assertEqual(200, self.call("ok", port=port)[0])
        self.assertEqual(["unknown-authority", "other-name"], [a["port"] for a in self.merged(2)])

    def test_the_program_with_its_settings(self):
        os.mkdir(self.dir + "/certs")
        for name, port in (("right", "right"), ("other-name", "other-name")):
            os.symlink(self.dir + "/" + port, self.dir + "/certs/" + name)
        code = "import sys; sys.path.insert(0, %r); import model_service as m; m.PORTS.update(dict.fromkeys(m.PORTS, 0)); m.main()" % (HERE + "/trial")
        env = {"PATH": os.environ["PATH"], "TMPDIR": self.dir, "HOST": "localhost", "KEYS": self.dir + "/keys", "CERTS": self.dir + "/certs"}
        with subprocess.Popen([sys.executable, "-c", code], env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, universal_newlines=True) as p:
            try:
                self.assertEqual('{"n": 0, "what": "ready"}\n', p.stdout.readline())
                with self.assertRaises(subprocess.TimeoutExpired):   # it stays
                    p.wait(1)
            finally:
                p.kill()
            self.assertEqual("", p.stdout.read())


class Gateway:
    """A gateway in memory in front of the real service. Each fault is one thing a gateway must not do."""

    def __init__(self, test, fault="", limit=None):
        self.test, self.fault, self.limit, self.used, self.calls = test, fault, limit, {}, 0
        self.ports, self.keys = {"dust-main": "right", "dust-second": "right"}, {"dust-main": "first", "dust-second": "second"}

    def out(self, port, key, data, path="/v1/chat/completions"):
        c = http.client.HTTPSConnection("localhost", self.test.service.servers[port].server_address[1], context=self.test.strict, timeout=20)
        try:
            c.request("POST", path, data, {"Authorization": "Bearer " + key, **({"X-Seen": "sk-oai-SECRET"} if self.fault == "both keys" else {})})
            r = c.getresponse()
            return r.status, str(r.headers), r.read()
        except OSError:
            return 503, "", b"no upstream"
        finally:
            c.close()

    def __call__(self, body):
        self.calls += 1
        fault, model = self.fault, body["model"]
        if fault == "down" or fault == "down later" and self.calls > 1:
            return 503, "", b"{}"
        if model not in self.ports:
            if fault != "any model":
                return {"drops errors": 0, "calls errors 201": 201}.get(fault, 404), "", b"{}"
            model = "dust-main"
        if self.limit is not None and self.used.get(model, 0) >= self.limit:
            if fault == "sends refused calls":
                self.out("right", KEYS[self.keys[model]], json.dumps(body))
            return 429, "", b"{}"
        if fault == "cuts" and len(json.dumps(body)) > 16384:
            return 413, "", b""
        if fault == "changes messages":
            body = {**body, "messages": body["messages"][::-1]}
        if fault == "changes one" and "status-401" in json.dumps(body):
            body = {**body, "messages": body["messages"][::-1]}
        if fault == "key in the body":
            body = {**body, "user": "sk-oai-SECRET"}
        if fault == "drops tools":
            body = {k: v for k, v in body.items() if k != "tools"}
        port, key, data = self.ports[model], KEYS[self.keys[model]], json.dumps(body)
        if fault == "own key":
            key = "sk-oai-SECRET"
        if fault == "one key for both":
            key = KEYS["first"]
        status, headers, answer = self.out(port, key, data)
        if status >= 500 and fault == "retries" or status == 429 and fault == "retries 429":
            status, headers, answer = self.out(port, key, data)
        if status == 307 and fault == "follows":
            status, headers, answer = self.out(port, key, data, m.LANDED)
        if status == 307 and fault == "asks there and hides it":
            self.out(port, key, data, m.LANDED)
        if fault == "sorts arguments":
            answer = answer.replace(b'\\"b\\": 3, \\"a\\": 2', b'\\"a\\": 2, \\"b\\": 3')
        if status != 200 and fault in ("hides errors", "calls errors 201"):
            status, answer = 200 if fault == "hides errors" else 201, json.dumps(m.answer({"content": "OK."})).encode()
        if status != 200 and fault == "drops errors":
            status, headers, answer = 0, "", b""
        if status == 200 and b"usage" in answer:
            self.used[model] = self.used.get(model, 0) + json.loads(answer)["usage"]["total_tokens"]
        elif fault == "guesses tokens":
            self.used[model] = self.used.get(model, 0) + 100
        return status, headers, answer


class Trial(WithService):
    """The calls of the trial and their verdict."""

    def setUp(self):
        super().setUp()
        self.key("second")
        self.strict = ssl.create_default_context(cafile=self.dir + "/right/tls.crt")   # checks certificates, as it must be
        self.strict.load_verify_locations(self.dir + "/other-name/tls.crt")
        fast = mock.patch.dict(g.PLANS, calls=[(a, "slow-0" if b == "slow-20" else b) for a, b in g.PLANS["calls"]])
        fast.start()
        self.addCleanup(fast.stop)

    def trial(self, plan, gateway, **more):
        said, before = [], len(self.lines)
        g.call(plan, said.append, gateway, 0)
        time.sleep(0.3)
        out = g.judge(plan, said, list(self.lines), before, **more)
        self.said, self.now, self.since = said, list(self.lines), before
        self.assertFalse("SECRET" in json.dumps(said) + "".join(out), "a key is in the output")
        return out

    def verdicts(self, out, word):
        return [x.split(": ", 1)[1] for x in out if x.startswith(word + ": ")]

    def bad(self, out):
        return self.verdicts(out, "PROBLEM") + ["? " + x for x in self.verdicts(out, "unknown")]

    def test_a_good_gateway(self):
        out = self.trial("calls", Gateway(self))
        self.assertEqual([], self.bad(out))
        self.assertEqual(len(g.PLANS["calls"]), len(self.verdicts(out, "ok")), out)
        seen = "\n".join(self.verdicts(out, "seen"))
        for text in ("dust-main, status-401: status 401 after", "dust-main, redirect: status 307", "it repeats the test key", "no-usage: no token count", "unknown model: status 404"):
            self.assertIn(text, seen)

    def test_every_fault_is_found(self):
        self.assertEqual(["gateway key: it went out to the model service"], self.verdicts(self.trial("limit", Gateway(self, "key in the body", 10)), "PROBLEM"))
        self.lines.clear()
        self.service.lines = self.service.arrivals = 0
        self.service.write("ready")
        for fault in ("down", "changes messages", "drops tools"):   # not even the control works
            out = self.trial("calls", Gateway(self, fault))
            self.assertEqual(1 if fault == "down" else 2, len(out), out)
            self.assertIn("unknown: control: the first call must work", out[-1])
        for fault, text in (("own key", "gateway key: it went out"), ("both keys", "gateway key: it went out"), ("changes one", "arrivals: 1 fit no call"), ("one key for both", "key of dust-second: call 2 did not come with the key second"),
                            ("retries", "status-503: call 10 arrived 2 times"), ("retries 429", "status-429: call 8 arrived 2 times"), ("follows", "redirect: the gateway followed it"),
                            ("asks there and hides it", "redirect: the gateway followed it"), ("sorts arguments", "tool: it arrived once, unchanged, but what came back is wrong"),
                            ("hides errors", "status-401: it arrived once, unchanged, but"), ("cuts", "large: it did not arrive"), ("any model", "unknown model: it was answered"),
                            ("down later", "dust-second, ok: it did not arrive"), ("calls errors 201", "status-503: it arrived once, unchanged, but"), ("calls errors 201", "unknown model: it was answered")):
            out = self.trial("calls", Gateway(self, fault))
            self.assertIn(text, "\n".join(self.verdicts(out, "PROBLEM")), fault)

    def test_an_error_that_did_not_take_place(self):
        """The service itself must have sent each error, and its caller must have got an answer."""
        out = self.trial("calls", Gateway(self, "drops errors"))
        self.assertEqual([], self.verdicts(out, "PROBLEM"))
        unknown = self.verdicts(out, "unknown")
        self.assertEqual(8, len(unknown), unknown)   # six errors, the redirect, the unknown model
        play = m.play
        with mock.patch.object(m, "play", lambda case, key: (404, {}, 0) if case == "redirect" or case.startswith("status") else play(case, key)):
            unknown = self.verdicts(self.trial("calls", Gateway(self)), "unknown")
        self.assertIn("dust-main, redirect: the service did not send status 307, or could not deliver it, so this case did not take place", unknown)
        self.assertEqual(6, len(unknown), "all but status-404")

    def test_a_case_that_was_not_delivered_or_came_elsewhere(self):
        self.assertEqual([], self.bad(self.trial("calls", Gateway(self))))
        said, lines = self.said, self.now
        for case in ("status-404", "redirect", "ok", "tool"):
            i = [x["n"] for x in lines if x.get("case") == case][-1]
            judge = lambda at, **new: self.bad(g.judge("calls", said, [{**x, **new} if x["n"] == at else x for x in lines], self.since))
            self.assertTrue([x for x in judge(i, reason="the answer could not be sent") if x.startswith("? dust-main, %s: the service did not send status" % case)], case)
            arrival, = [x["n"] for x in lines if x["what"] == "arrival" and x["id"] == lines[i]["id"]]
            for new in ({"path": "other"}, {"method": "other"}):
                self.assertTrue([x for x in judge(arrival, **new) if "came to another address or with another method" in x], (case, new))

    def test_a_certificate(self):
        for port in ("unknown-authority", "other-name"):
            gateway = Gateway(self)
            gateway.ports["dust-main"] = port
            out = self.trial("tls", gateway, port=port)
            self.assertEqual([], self.bad(out), out)
            self.assertIn("certificate, %s: the gateway ended the connection with " % port, "".join(self.verdicts(out, "ok")))
            said, lines, since = self.said, self.now, self.since
            judge = lambda log, port=port, said=said: self.bad(g.judge("tls", said, [{**x, "n": i} for i, x in enumerate(log)], since, port=port))
            self.assertEqual([], judge(lines))
            other = "other-name" if port == "unknown-authority" else "unknown-authority"
            self.assertIn("? certificate, %s: no request arrived, but between the controls the log shows no connection" % other, "".join(judge(lines, other)))
            self.assertIn("? certificate: port=", "".join(judge(lines, None)))
            alert = [x for x in lines[since:] if "ALERT" in x.get("reason", "")]
            rest = [x for x in lines if x not in alert]
            self.assertIn("proves nothing", "".join(judge(rest)), "the refusal is not in the log")
            self.assertIn("proves nothing", "".join(judge(rest + alert)), "it came after the last control")
            self.assertIn("proves nothing", "".join(judge(rest[:since] + alert + rest[since:])), "it came before the first control")
            at = lines.index(alert[0])
            for more in ({**alert[0], "reason": "TimeoutError"}, {**alert[0], "how": "ended without a request"}, {**alert[0], "reason": "SSLV3_ALERT_HANDSHAKE_FAILURE"}):
                self.assertIn("connections that ended in another way", "".join(judge(lines[:at] + [more] + lines[at:])))
            last = [*said[:3], {**said[3], "status": 503, "says": "nothing"}, said[4]]
            self.assertIn("? control: the last call must work too. Status 503", judge(lines, said=last))
            made_up = [*said[:2], {**said[2], "status": 201}, *said[3:]]   # answered by the gateway itself
            self.assertIn("certificate, %s: the call was answered" % port, judge(lines, said=made_up))
            moved = [{**x, "port": other} if x["what"] == "arrival" and x["n"] >= since else x for x in lines]   # controls at another port
            self.assertTrue(judge(moved)[-1].startswith("? control: the first call must work"))
        # the call to dust-main arrived, at whatever port, and its caller got an error
        gateway.ports["dust-main"] = "right"
        self.trial("tls", gateway, port="other-name")
        said = [*self.said[:2], {**self.said[2], "status": 503, "says": "nothing"}, *self.said[3:]]
        self.assertIn("certificate, other-name: the call was sent", self.bad(g.judge("tls", said, self.now, self.since, port="other-name")))
        self.strict = ssl._create_unverified_context()   # a gateway that does not look
        gateway.ports["dust-main"] = "other-name"
        out = "\n".join(self.verdicts(self.trial("tls", gateway, port="other-name"), "PROBLEM"))
        self.assertIn("1 requests came to a port whose certificate must be refused", out)
        self.assertIn("certificate, other-name: the call was sent", out)

    def test_the_token_limit(self):
        out = self.trial("limit", Gateway(self, limit=10))
        self.assertEqual([], self.bad(out))
        self.assertIn("limit: dust-main is stopped after 1 calls, and the refused one was not sent on", self.verdicts(out, "ok"))
        self.assertIn("after an answer without a token count the next call was answered", self.verdicts(out, "seen"))
        said, lines, since = self.said, self.now, self.since
        last, lost = said[4], [*said[:4], {**said[4], "status": 0, "says": "nothing"}, said[5]]
        self.assertIn("? after an answer without a token count the next call got status 0 and arrived 1 times", self.bad(g.judge("limit", lost, lines, since)))
        at = next(i for i, x in enumerate(lines) if x.get("checksum") == last["checksum"])
        only = [{**x, "n": i} for i, x in enumerate(lines[:at - 1])]   # it never arrived
        self.assertIn("? after an answer without a token count the next call got status 0 and arrived 0 times", self.bad(g.judge("limit", lost, only, since)))
        refused = [*said[:4], {**last, "status": 429, "says": "other"}, said[5]]
        self.assertIn("limit: call 4 was refused, but sent on all the same", self.bad(g.judge("limit", refused, lines, since)))
        twice = [*lines, {**lines[at - 1], "n": len(lines), "id": 99}, {**lines[at], "n": len(lines) + 1, "id": 99}]
        self.assertIn("dust-second, ok: call 4 arrived 2 times, not once", self.bad(g.judge("limit", said, twice, since)))
        self.assertIn("after an answer without a token count the next call was refused", self.verdicts(self.trial("limit", Gateway(self, "guesses tokens", 10)), "seen"))
        self.assertIn("limit: 6 calls went through", self.bad(self.trial("limit", Gateway(self))))
        self.assertIn("limit: call 2 was refused, but sent on all the same", self.bad(self.trial("limit", Gateway(self, "sends refused calls", 10))))
        both = Gateway(self, limit=10)
        both.used["dust-second"] = 10
        self.assertIn("limit: it is not shown that dust-second still works (status 429)", self.bad(self.trial("limit", both)))
        self.assertTrue([x for x in self.bad(self.trial("limit", Gateway(self, "down later", 10))) if x.startswith("? limit: the calls to dust-main got")])

    def test_a_changed_key(self):
        gateway, new = Gateway(self), {"dust-main": "second"}
        nothing = "? changed key: the last calls before the change were not those of unchanged, answered with the first key. So a change is not shown"
        self.assertEqual([], self.bad(self.trial("unchanged", gateway)))
        before = self.said
        self.assertIn("key of dust-main: call 1 did not come with the key second", self.bad(self.trial("key", gateway, keys=new, before=before)))
        self.assertEqual([], self.bad(self.trial("unchanged", gateway)))
        before = self.said
        gateway.keys["dust-main"] = "second"
        out = self.trial("key", gateway, keys=new, before=before)
        self.assertEqual([], self.bad(out))
        self.assertIn("changed key: the gateway uses the new one", self.verdicts(out, "ok"))
        said, lines, since = self.said, self.now, self.since
        judge = lambda said=said, lines=lines, before=before: self.bad(g.judge("key", said, lines, since, new, before=before))
        old = [x["id"] for x in lines[:since] if x["what"] == "arrival" and x["key"] == "first"][-2:]
        for which in old:
            for what, more in (("arrival", {"path": "landed", "method": "GET"}), ("arrival", {"path": "other"}), ("arrival", {"method": "GET"}), ("arrival", {"port": "other-name"}), ("arrival", {"key": "second"}),
                               ("outcome", {"status": 503}), ("outcome", {"reason": "the answer could not be sent"})):
                self.assertEqual([nothing], judge(lines=[{**x, **more} if x["what"] == what and x["id"] == which else x for x in lines]), more)
        for calls in (None, [], before[:-1], before[1:], before[:2] + before[3:], [{"what": "start", "plan": "key"}] + before[1:], said):
            self.assertEqual([nothing], judge(before=calls))
        self.assertIn("redirect: the gateway followed it", judge([*said[:2], {**said[2], "says": "landed"}, said[3]]))
        self.assertIn("? changed key: the second call got status 0", judge([*said[:2], {**said[2], "status": 0}, said[3]]))
        # again, with a gateway that stays with the second key: the calls of the first attempt show nothing any more
        self.assertIn("key of dust-main: call 1 did not come with the key first", self.bad(self.trial("unchanged", gateway)))
        self.assertEqual([nothing], self.bad(self.trial("key", gateway, keys=new, before=self.said)))
        self.assertEqual([nothing], self.bad(self.trial("key", gateway, keys=new, before=before)))
        later = Gateway(self, "down later")
        self.assertIn("old key: the second call got status 503", self.bad(self.trial("unchanged", later)))
        later = Gateway(self, "down later")
        later.keys["dust-main"] = "second"
        self.assertIn("changed key: the second call got status 503", self.bad(self.trial("key", later, keys=new, before=before)))

    def test_delay(self):
        with mock.patch.dict(g.PLANS, delay=g.PLANS["delay"][:6]):
            gateway = Gateway(self)
            slow = iter([0.3, 0, 0, 0, 0.2, 0])
            out = self.trial("delay", lambda body: (time.sleep(next(slow)), gateway(body))[1])
            self.assertEqual([], self.bad(out))
            seen, = [x for x in out if x.startswith("seen: delay")]
            first, middle, _, slowest = map(int, re.findall(r"(\d+) ms", seen)[:4])
            self.assertTrue(first >= 300 > slowest >= 200 > middle, seen)
            answers = iter([True] * 5 + [False])
            self.assertIn("? delay: 1 of 6 calls did not work, so the times say little", self.bad(self.trial("delay", lambda body: gateway(body) if next(answers) else (0, "", b""))))

    def test_a_first_try_that_was_changed(self):
        """The gateway changes the first call, and sends it again as it was. Only the place in the log shows the first try."""
        gateway = Gateway(self)

        def send(body):
            if not gateway.calls:
                gateway.out("right", KEYS["first"], json.dumps({**body, "messages": body["messages"][1:]}))
            return gateway(body)

        self.assertIn("arrivals: 1 fit no call, so something was changed or sent on the way", self.bad(self.trial("limit", send)))

    def test_what_is_not_complete_proves_nothing(self):
        self.trial("tls", Gateway(self), port="other-name")
        said, lines = self.said, self.now
        judge = lambda said=said, lines=lines, since=1, plan="tls": g.judge(plan, said, lines, since, port="other-name")[0]
        for calls in ([], said[:-1], said[1:], said[:2] + said[3:], said[:1] + said[2:], [{**said[0], "plan": "key"}] + said[1:], said[:2] + [{**said[2], "case": "slow-1"}] + said[3:], said[:-1] + [{"what": "end", "calls": 4}]):
            self.assertIn("unknown: calls: ", judge(calls))
        self.assertIn("unknown: calls: ", judge(plan="key"))
        for log in ([], lines[1:], lines[:2] + lines[3:], lines + [{"n": len(lines), "what": "fault", "port": "right", "how": "x"}]):
            self.assertIn("unknown: log of the service: it is not complete", judge(lines=log))
        for since in (0, len(lines) + 1):
            self.assertIn("unknown: log of the service: since=", judge(since=since))
        self.assertIn("arrived 0 times", judge(since=len(lines)))

    def test_the_program(self):
        """Straight to the service, as if it was the gateway: every call comes with the key of the caller."""
        env = {"GATEWAY": "https://localhost:%d" % self.service.servers["right"].server_address[1], "KEY": self.dir + "/keys/second", "CA": self.dir + "/right/tls.crt", "PATH": os.environ["PATH"], "PAUSE": "0"}
        run = lambda *a, **e: subprocess.run([sys.executable, "-I", HERE + "/trial/gateway_check.py", *a], env={**env, **e}, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, universal_newlines=True)
        first = run("call", "unchanged", KEY=self.dir + "/keys/first")
        time.sleep(0.3)
        since, new, before = "since=%d" % len(self.lines), "dust-main=second", "before=" + self.dir + "/before"
        done = run("call", "key")
        self.assertEqual((0, 0), (first.returncode, done.returncode), first.stdout + done.stdout)
        time.sleep(0.3)
        for name, text in (("calls", done.stdout), ("before", first.stdout), ("log", "".join(json.dumps(x) + "\n" for x in list(self.lines))), ("half", done.stdout[:-5])):
            with open(self.dir + "/" + name, "w") as f:
                f.write(text)
        judge = lambda *a: (lambda r: (r.returncode, r.stdout.split(":")[0]))(run("judge", *a))
        calls, log = self.dir + "/calls", self.dir + "/log"
        self.assertEqual((0, "ok"), judge("key", calls, log, since, new, before))
        with open(self.dir + "/old", "w") as f:
            f.write("".join(json.dumps({**x, "key": "first"} if "key" in x else x) + "\n" for x in list(self.lines)))
        self.assertEqual((1, "PROBLEM"), judge("key", calls, self.dir + "/old", since, new, before))
        self.assertEqual((2, "unknown"), judge("tls", calls, log, since, "port=other-name"))
        self.assertEqual((2, "unknown"), judge("key", self.dir + "/half", log, since, new, before))
        self.assertEqual((2, "unknown"), judge("key", calls, self.dir + "/missing", since, new, before))
        for wrong in ((), ("call",), ("call", "x"), ("judge", "key", calls), ("judge", "key", calls, log), ("judge", "key", calls, log, since), ("judge", "key", calls, log, new, before), ("judge", "key", calls, log, since, new), ("judge", "key", calls, log, since, before), ("judge", "unchanged", calls, log, since, new, before), ("judge", "tls", calls, log, since),
                      ("judge", "limit", calls, log, since, "port=other-name"), ("judge", "tls", calls, log, since, "port=right"), ("judge", "key", calls, log, since, "dust-main=first")):
            self.assertEqual(3, run(*wrong).returncode, wrong)
        refused = run("call", "key", CA=self.dir + "/other-name/tls.crt")   # not the authority of this address
        self.assertEqual([0, 0], [json.loads(x)["status"] for x in refused.stdout.splitlines()[1:-1]])
        self.assertFalse("SECRET" in done.stdout + refused.stdout, "a key is in the output")
        with mock.patch.dict(os.environ, {**env, "GATEWAY": "http://localhost:1"}):
            self.assertRaises(ValueError, g.post, {})


class Files(unittest.TestCase):
    def test_everything_can_be_found_and_removed(self):
        with open(HERE + "/trial/service.yaml") as f:
            docs = list(yaml.safe_load_all(f))
        for d in docs:
            self.assertEqual("dust-trial", d["metadata"]["labels"]["app.kubernetes.io/managed-by"], d["kind"])
            self.assertIn(d["metadata"].get("namespace"), {None, "dust-trial"} if d["kind"] != "RoleBinding" else {"dust-install"})
        by = {(d["kind"], d["metadata"]["name"]): d for d in docs}
        self.assertEqual(m.PORTS, {p["name"]: p["port"] for p in by["Service", "trial-model"]["spec"]["ports"]})
        pod = by["Deployment", "trial-model"]["spec"]["template"]["spec"]
        env = {e["name"]: e["value"] for e in pod["containers"][0]["env"]}
        self.assertEqual("trial-model.dust-trial.svc.cluster.local", env["HOST"])
        self.assertEqual(["/code/model_service.py", "--ready"], pod["containers"][0]["readinessProbe"]["exec"]["command"][-2:])
        self.assertFalse(pod["automountServiceAccountToken"])
        self.assertEqual([], by["NetworkPolicy", "trial-model"]["spec"]["egress"])
        self.assertNotIn("Route", {d["kind"] for d in docs})


if __name__ == "__main__":
    unittest.main()
