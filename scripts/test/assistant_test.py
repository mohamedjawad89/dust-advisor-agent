"""The built advisor against the fake model provider and the real tool server, over HTTP and HTTPS on 127.0.0.1.

Run it with scripts/test/apps-test.sh, which builds first. Each test starts its own advisor. The time limits are a fifth of the real ones.
"""
import http.server, json, os, pathlib, re, socket, ssl, subprocess, sys, tempfile, threading, time, unittest, urllib.error, urllib.request
from concurrent.futures import ThreadPoolExecutor

ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "contracts"), str(ROOT / "scripts/test/model-kit")]
import check, fake_endpoint  # noqa: E402

HTTP = urllib.request.build_opener(urllib.request.ProxyHandler({}))
QUESTION = "Why is SND 214 red?"
EVERYWHERE = check.TOOLS["get_airport_report"]["arguments"]["properties"]["airport"]["enum"]
ANSWERS = {"alternate": r"^SND 214 can use its alternate Dammam \(DMM\)\. Visibility there is forecast at 9\.7 km when it would land\. It falls to 1\.1 km in the time after, which is below the sample minimum\. Its aircraft has 0\.48 sample dust units so far\."}
SENTENCE = "I can only answer questions about the sample flights and the sample dust storm."
CASES = [(c, s) for s in (False, True) for c in fake_endpoint.cases(s)]


def free():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class Service:
    """One of the two services on a free port."""

    def __init__(self, name, up=None, **env):
        port, self.inside = free(), free()
        self.url, self.file, self.port = "http://127.0.0.1:%d" % port, tempfile.TemporaryFile(), port
        up = up or (lambda: self.call("/q/health/live")[0] in (200, 401))      # 401: it asks for a sign-in
        clean = {k: v for k, v in os.environ.items() if not k.startswith(("QUARKUS_", "DUST_", "ADVISOR_"))}
        self.process = subprocess.Popen(["java", "-jar", str(ROOT / "apps" / name / "target/quarkus-app/quarkus-run.jar")], stdout=self.file, stderr=self.file, env={**clean, "QUARKUS_HTTP_PORT": str(port), "DUST_INSIDE_PORT": str(self.inside), "DUST_SIGN_IN": "off", **env})
        end = time.time() + 60
        while time.time() < end and self.process.poll() is None:
            try:
                if up():
                    return
            except OSError:
                time.sleep(0.1)
        self.__exit__()
        raise RuntimeError(name + " did not start")

    def call(self, path, body=None):
        q = urllib.request.Request(self.url + path, None if body is None else json.dumps(body).encode(), {"Content-Type": "application/json"})
        try:
            with HTTP.open(q, timeout=60) as r:
                return r.status, json.loads(r.read())
        except urllib.error.HTTPError as e:
            text = e.read()
            return e.code, json.loads(text) if text[:1] == b"{" else {}

    def log(self):
        self.file.seek(0)
        return self.file.read().decode()

    def __enter__(self):
        return self

    def __exit__(self, *a):
        self.process.kill()
        self.process.wait()
        self.file.close()


def advisor(settings, cert, at="20:00", **env):
    limits = {"ADVISOR_LIMIT_TOTAL": "10S", "ADVISOR_LIMIT_FIRST": "6S", "ADVISOR_LIMIT_SECOND": "3.6S"}
    a = Service("advisor", **{**limits, "DUST_TOOLS_URL": tools.url, **({"ADVISOR_CA_FILE": cert} if cert else {}), **settings, **env})
    status, s = a.call("/api/session")
    assert status == 200 and a.call("/api/clock", {"session_epoch": s["snapshot"]["session_epoch"], "time": at})[0] == 200
    return a


def reply(text=None, calls=(), name="fake-granite-primary", **more):
    message = {"role": "assistant", "content": text}
    if calls:
        message["tool_calls"] = [{"id": "call_%d" % i, "type": "function", "function": {"name": t, "arguments": json.dumps(a)}} for i, (t, a) in enumerate(calls)]
    return {"status": 200, "body": {"model": name, "choices": [{"index": 0, "message": message, "finish_reason": "stop", **more}]}}


def case(*primary, fallback=None):
    return {"question": QUESTION, "primary": {"exchanges": list(primary)}, "fallback": None if fallback is None else {"exchanges": fallback}}


LOOK = reply(calls=[("flight_risk_score", {"flight": "SND 214"})])
GOOD = reply("SND 214 is {{e5}}, with a score of {{e4}}.")
GOOD_WITHOUT_TOOLS = reply("SND 214 is {{e5}}.")
OWN_NUMBER = reply("SND 214 is {{e5}}, with a score of 0.99.")


def setUpModule():
    global tools
    tools = Service("tools")


def tearDownModule():
    tools.__exit__()


class Assistant(unittest.TestCase):
    maxDiff = 4000

    def play(self, what, shared=False, cert=True, ask=None, **env):
        """One question. Returns the status, the answer, what the provider logged, the log of the advisor and its readiness."""
        with fake_endpoint.Kit(what, shared=shared) as kit, advisor(kit.settings(), kit.cert if cert else None, **env) as a:
            status, out = a.call("/api/ask", ask or {"question": kit.case["question"]})
            ready, seen, log = a.call("/api/assistant")[1], kit.log(), a.log()
            for secret in list(kit.keys.values()) + [kit.other.url[:-3]]:
                self.assertFalse(secret in json.dumps([out, ready]) + log, "a key or the redirect address is shown")
            self.assertEqual([], [e["refused"] for e in seen if "refused" in e])
            self.assertEqual([], [e for e in seen if e["route"] != "chat" or e["provider"] in ("primary", "fallback") and e["key"] != kit.own(e["provider"])])
        return status, out, [e["provider"] for e in seen], log, ready

    def test_every_case_of_the_kit(self):
        def one(x):
            name, shared = x
            want = fake_endpoint.load(name)["expected"]
            status, out, asked, log, ready = self.play(name, shared)
            self.assertEqual((200, want["outcome"]), (status, out["outcome"]), out)
            self.assertEqual(want.get("model"), out.get("model"))
            self.assertEqual(want["requests"], {p: asked.count(p) for p in ("primary", "fallback")})
            self.assertEqual(sorted(asked, key=["primary", "fallback", "other-origin"].index), asked)
            failed = {f["model"]: f["reason"] for f in out["failed"]}
            self.assertEqual({k: want[p + "_failed"] for k, p in (("first", "primary"), ("second", "fallback")) if p + "_failed" in want}, failed)
            if "primary_status" in want:
                self.assertIn("status %d" % want["primary_status"], log)
            states = [m["state"] for m in ready["models"]]
            wrong = [s not in ("ok", "not_asked_yet") for s in states]
            self.assertEqual([not want.get(p + "_ready", True) for p in ("primary", "fallback")][:len(states)], wrong)
            self.assertEqual(not all(wrong), ready["ready"])
            if want["outcome"] == "answer":
                self.assertEqual("Numbers matched to tool results", out["message"])
                self.assertRegex("".join(p["text"] for p in out["text"]), ANSWERS.get(name) or r"^SND 214 is red, with a score of 0\.99\. The worse end is the arrival\. The visibility forecast there is 0\.8 km, which is below the sample minimum\.")
                self.assertEqual([], [c for c, _ in check.check_calls(out["calls"])])
                values = {e["evidence_id"]: e for c in out["calls"] for e in c["result"]["evidence"]}
                self.assertTrue(all(p["evidence_id"] in values for p in out["text"] if "evidence_id" in p))
            else:
                self.assertNotIn("text", out)
            self.assertEqual("As of 20:00, forecast issued 18:00, rule v2.0", out["as_of"])
        with ThreadPoolExecutor(4) as pool:
            done = list(zip(CASES, [pool.submit(one, x) for x in CASES]))
        for x, f in done:
            with self.subTest(case=x[0], shared=x[1]):
                f.result()

    def test_an_answer_refused_twice(self):
        status, out, asked, log, _ = self.play(case(LOOK, OWN_NUMBER, OWN_NUMBER, fallback=[GOOD]))
        self.assertEqual((200, "withheld", "Explanation withheld: check failed", 3), (status, out["outcome"], out["message"], len(asked)))
        self.assertNotIn("text", out)
        self.assertEqual("flight_risk_score", out["calls"][0]["request"]["tool"], "the tool results stay")
        self.assertNotIn("0.99", json.dumps(out["message"]) + log)

    def test_a_question_that_is_not_about_the_demo(self):
        for first in ([], [LOOK]):
            _, out, asked, _, _ = self.play(case(*first, reply(" OUTSIDE\n"), fallback=[GOOD]))
            self.assertEqual(("outside", SENTENCE, len(first)), (out["outcome"], out["message"], len(out["calls"])))
            self.assertEqual(["primary"] * (len(first) + 1), asked)
            self.assertNotIn("text", out)
        _, out, asked, _, _ = self.play(case(reply("OUTSIDE. SND 214 is fine."), reply("OUTSIDE of this I know nothing.")))
        self.assertEqual(("withheld", 2), (out["outcome"], len(asked)), "in a longer reply it is only a word")

    def test_replies_that_cannot_be_used(self):
        cut = reply("SND 214 is {{e5}}.", finish_reason="length")
        for bad, word in ((cut, "malformed_reply"), (dict(GOOD, body=dict(GOOD["body"], more="y" * (1 << 20))), "malformed_reply"), ({"status": 418, "body": {}}, "rejected"),
                          ({"status": 400, "body": {"error": {"message": "invalid model name"}}}, "unknown_model"), (reply(calls=[("connection_check", {"flight": "SND 214"})] * 9), "too_many_tool_calls"),
                          (reply(calls=[("visibility_forecast", {"airports": sorted(EVERYWHERE), "time": "22:15"})] * 3), "too_long")):
            _, out, _, _, _ = self.play(case(LOOK, bad))
            self.assertEqual(("unavailable", word), (out["outcome"], out["failed"][0]["reason"]))

    def test_what_the_model_is_sent(self):
        seen = []

        class Watch(fake_endpoint.Kit):
            def __enter__(self):
                super().__enter__()
                p, inner = self.providers["primary"], self.providers["primary"].receive
                p.receive = lambda path, header, raw: (seen.append(json.loads(raw)), inner(path, header, raw))[1]
                return self
        with Watch(case(LOOK, GOOD)) as kit, advisor(kit.settings(), kit.cert) as a:
            self.assertEqual("answer", a.call("/api/ask", {"question": QUESTION, "flight": "SND 214"})[1]["outcome"])
            self.assertEqual([], [e for e in kit.log() if "refused" in e])
        self.assertTrue(seen[0]["messages"][0]["content"].endswith("Selected flight: SND 214\n"))
        self.assertEqual((800, 0), (seen[0]["max_tokens"], seen[0]["temperature"]))
        self.assertLess(len(json.dumps(seen[-1])), 24000)

    def test_without_a_model(self):
        with advisor({}, None) as a:
            out = a.call("/api/ask", {"question": QUESTION})[1]
            self.assertEqual(("unavailable", ["not_configured"] * 2), (out["outcome"], [f["reason"] for f in out["failed"]]))
            self.assertEqual({"ready": False, "reason": "not_configured", "models": []}, a.call("/api/assistant")[1])
            self.assertEqual(200, a.call("/api/view")[0])
            for bad in ({}, {"question": ""}, {"question": 1}, {"question": "x" * 501}, {"question": "a\u0000b"}, {"question": "x", "other": 1}, {"question": "x", "flight": "SND 999"}, {"question": "x", "flight": None}, []):
                self.assertEqual(400, a.call("/api/ask", bad)[0], bad)

    def test_a_recorded_answer(self):
        good = {"question": QUESTION, "scenario_version": check.sample_day()["scenario_version"], "replay_time": "2015-04-01T20:00:00+03:00", "rule_version": "2.0", "model": "Label", "model_in_reply": "fake-granite",
                "calls": [{"tool": "flight_risk_score", "arguments": {"flight": "SND 214"}}], "text": GOOD["body"]["choices"][0]["message"]["content"]}
        others = [dict(good, **{k: v}) for k, v in (("question", QUESTION + " "), ("scenario_version", "0"), ("replay_time", "2015-04-01T20:15:00+03:00"), ("rule_version", "2.1"), ("text", "SND 214 is {{e5}}, with a score of 0.99."))]
        down = {"status": 503, "body": {}}
        with tempfile.TemporaryDirectory() as folder:
            for entries, outcome in (([good], "recorded"), (others[:4], "unavailable"), (others[4:], "unavailable")):
                path = os.path.join(folder, "recorded.json")
                pathlib.Path(path).write_text(json.dumps({"answers": entries}))
                _, out, asked, log, _ = self.play(case(down, fallback=[down]), ADVISOR_RECORDED_FILE=path)
                self.assertEqual((outcome, ["primary", "fallback"], ["server_error"] * 2), (out["outcome"], asked, [f["reason"] for f in out["failed"]]))
                self.assertEqual(outcome, self.traces(log)[0]["outcome"])
                if outcome == "recorded":
                    self.assertEqual(("Recorded answer", "Label", "fake-granite"), (out["message"], out["model"], out["model_in_reply"]))
                    self.assertEqual("SND 214 is red, with a score of 0.99.", "".join(p["text"] for p in out["text"]))
                    self.assertEqual([], check.check_calls(out["calls"]))
                else:
                    self.assertEqual((["The assistant is unavailable.", []]), [out["message"], out["calls"]])
                    self.assertNotIn("text", out)
            # a selected flight changes what "this flight" means, so the question must name the one that was looked at
            for question, flight, outcome in ((QUESTION, "SND 214", "recorded"), ("Why is this flight red?", "SND 214", "unavailable"), ("Why is this flight red?", None, "recorded")):
                pathlib.Path(path).write_text(json.dumps({"answers": [dict(good, question=question)]}))
                ask = {"question": question, **({"flight": flight} if flight else {})}
                _, out, _, _, _ = self.play({**case(down, fallback=[down]), "question": question}, ask=ask, ADVISOR_RECORDED_FILE=path)
                self.assertEqual(outcome, out["outcome"], ask)
            pathlib.Path(path).write_text(json.dumps({"answers": [good]}))
            _, out, _, _, _ = self.play(case(GOOD_WITHOUT_TOOLS, GOOD_WITHOUT_TOOLS), ADVISOR_RECORDED_FILE=path)
            self.assertEqual("withheld", out["outcome"], "a recording is only for when no model answers")

    @staticmethod
    def traces(log):
        return [json.loads(line[line.index("{"):]) for line in log.splitlines() if "[dust.trace]" in line]

    def test_the_trace(self):
        look = reply(calls=[("flight_risk_score", {"flight": "SND 214"}), ("search_ops_manual", {"query": "delay dust arrival"})])
        _, out, _, log, _ = self.play(case({"status": 503, "body": {}}, fallback=[look, OWN_NUMBER, GOOD]), ask={"question": QUESTION, "flight": "SND 214"})
        t, = self.traces(log)
        self.assertEqual((out["snapshot"], out["snapshot"]["request_id"], "answer", out["model"], 4, 2, "SND 214"),
                         tuple(t[k] for k in ("snapshot", "request_id", "outcome", "model", "rounds", "tool_calls", "selected_flight")))
        self.assertEqual([("attempt", "server_error"), ("model", "ok"), ("tool", "ok"), ("tool", "ok"), ("model", "ok"), ("check", "own_number"), ("model", "ok"), ("check", "accepted"), ("attempt", "ok")],
                         [(s["kind"], s["result"]) for s in t["steps"]])
        self.assertEqual([["SND 214"]], [s["about"] for s in t["steps"] if "about" in s])
        tools_said = [[e["evidence_id"] for e in c["result"]["evidence"]] for c in out["calls"]]
        self.assertEqual(tools_said + [[p["evidence_id"] for p in out["text"] if "evidence_id" in p]], [s["evidence"] for s in t["steps"] if "evidence" in s])
        self.assertTrue(all(0 <= s["start_ms"] <= s["end_ms"] <= t["took_ms"] for s in t["steps"]))
        for word in (QUESTION, "delay dust arrival", "with a score"):
            self.assertNotIn(word, log)
        _, _, _, log, _ = self.play(case(reply(calls=[("made_up_tool", {})]), reply("OUTSIDE")))
        t, = self.traces(log)
        self.assertEqual(("outside", "invalid_tool_call"), (t["outcome"], t["steps"][1]["result"]))
        self.assertNotIn("made_up_tool", log)

    def test_words_of_a_person_or_a_model_never_reach_the_log(self):
        """A marker in the question that the model repeats in every field it writes, also in an answer that passes the check."""
        mark, question = "zqmarker", "I am zqmarker. Why is SND 214 red?"

        def said(text=None, calls=(), **more):
            out = reply(text, calls, name="model-" + mark, id=mark, **more)
            out["body"].update(id=mark, system_fingerprint=mark, usage={mark: mark})
            for i, c in enumerate(out["body"]["choices"][0]["message"].get("tool_calls", [])):
                c["id"] = mark + str(i)
            return out
        good = said("Hello zqmarker. SND 214 is {{e5}}, with a score of {{e4}}.")
        for exchanges, outcome in (([said(mark, [("flight_risk_score", {"flight": "SND 214"}), ("search_ops_manual", {"query": mark}), ("flight_risk_score", {"flight": "SND 999"}), ("dust_forecast", {"airports": ["RUH"], "time": "12:34"})]), said(mark + " 7"), good], "answer"),
                                   ([said(mark, [(mark, {mark: mark})]), said(calls=[("flight_risk_score", {"flight": mark})])], "unavailable"), ([said(mark, [("flight_risk_score", {mark: mark})]), said(mark), said(mark)], "withheld"),
                                   ([{"status": 500, "body": {"error": mark}}], "unavailable"), ([said(mark, finish_reason=mark), said(mark + " SND 999")], "withheld")):
            left = list(exchanges)   # not the kit: it answers only calls that it has an example for

            def how(c, n, stop, body):
                e = left.pop(0)
                data = json.dumps(e["body"]).encode()
                c.sendall(b"HTTP/1.1 %d X\r\nContent-Length: %d\r\n\r\n" % (e["status"], len(data)) + data)
            url, cert, _ = Line.listen(self, how)
            with advisor({"ADVISOR_" + k: v for k, v in (("ENDPOINT", url), ("KEY", "any"), ("MODEL", "model-1"))}, cert) as a:
                status, out = a.call("/api/ask", {"question": question, "flight": "SND 214"})
                log = a.log()
            self.assertEqual((200, outcome, []), (status, out.get("outcome"), left), out)
            self.assertEqual([outcome], [t["outcome"] for t in self.traces(log)])
            for word in (mark, "SND 999", "12:34"):
                self.assertNotIn(word, log)
            if outcome == "answer":
                self.assertIn(mark, json.dumps(out["text"]))
                self.assertEqual([["SND 214"], ["RUH"]], [s["about"] for s in self.traces(log)[0]["steps"] if "about" in s])

    def test_a_second_question_while_the_first_one_runs(self):
        with fake_endpoint.Kit(case(dict(LOOK, wait_seconds=1.5), GOOD)) as kit, advisor(kit.settings(), kit.cert) as a, ThreadPoolExecutor(1) as pool:
            first = pool.submit(a.call, "/api/ask", {"question": QUESTION})
            time.sleep(0.7)
            status, out = a.call("/api/ask", {"question": QUESTION})
            self.assertEqual((429, "one_at_a_time"), (status, out["error"]))
            self.assertEqual("answer", first.result()[1]["outcome"])
            self.assertEqual(2, len(kit.log()), "the second question never reached the model")
            self.assertEqual(200, a.call("/api/ask", {"question": QUESTION})[0], "and then there is a place again")

    def test_the_check_of_the_key(self):
        """What scripts/model-key.sh asks before it revokes an old key, with its own command."""
        text = (ROOT / "scripts/model-key.sh").read_text()
        command = re.search(r"timeout 25 bash -c \\\n\s+'([^']+)'", text)[1]
        ok, slow = reply("OK."), dict(reply("OK."), wait_seconds=4)

        def settings(url, p, n):
            return {p + "ENDPOINT": url, p + "KEY": "made-up-%d" % n, p + "MODEL": "model-%d" % n}
        for first, second, want in ((ok, ok, "first: ok\nsecond: ok\n"), ({"status": 401, "body": {"error": "made-up-1"}}, ok, "first: key_refused\nsecond: ok\n"),
                                    (slow, {"status": 503, "body": {}}, "first: timeout\nsecond: server_error\n"), (reply(" "), None, "first: malformed_reply\nsecond: not_configured\n"), (None, None, "first: not_configured\nsecond: not_configured\n")):
            asked = []

            def how(c, n, stop, body):
                asked.append(body)
                r = first if body["model"] == "model-1" else second
                stop.wait(r.get("wait_seconds", 0))
                data = json.dumps(r["body"]).encode()
                c.sendall(b"HTTP/1.1 %d X\r\nContent-Length: %d\r\n\r\n" % (r["status"], len(data)) + data)
            url, cert, _ = Line.listen(self, how)
            env = {**(settings(url, "ADVISOR_", 1) if first else {}), **(settings(url, "ADVISOR_FALLBACK_", 2) if second else {})}
            with advisor(env, cert) as a:
                start = time.time()
                r = subprocess.run(["bash", "-c", command.replace("8082", str(a.inside))], stdout=subprocess.PIPE, universal_newlines=True, timeout=30)
                self.assertLess(time.time() - start, 5.1, "both at the same time, and not longer than the second model gets")
                self.assertRegex(r.stdout, r"^HTTP/1\.[01] 200")
                self.assertEqual(want, r.stdout.replace("\r", "").split("\n\n", 1)[1])
                self.assertNotIn("made-up", r.stdout + a.log())
                self.assertEqual([], self.traces(a.log()), "it is not a question")
            self.assertTrue(all(len(b["messages"]) == 1 and b["max_tokens"] == 20 and "tools" not in b for b in asked))
            self.assertEqual(bool(first) + bool(second), len(asked))

    def test_a_certificate_that_is_not_trusted(self):
        with fake_endpoint.Kit(case(GOOD)) as kit, fake_endpoint.Kit(case(GOOD)) as other:
            for cert in (None, other.cert):
                with advisor(kit.settings(), cert) as a:
                    self.assertEqual("certificate", a.call("/api/ask", {"question": QUESTION})[1]["failed"][0]["reason"])
                    self.assertFalse(a.call("/api/assistant")[1]["ready"])
            plain = dict(kit.settings(), ADVISOR_ENDPOINT=kit.settings()["ADVISOR_ENDPOINT"].replace("https", "http"))
            with advisor(plain, kit.cert) as a:
                self.assertEqual("not_https", a.call("/api/ask", {"question": QUESTION})[1]["failed"][0]["reason"])
            self.assertEqual([], kit.log(), "no request without a trusted certificate")

    def test_the_replay_is_reset_or_the_tools_stop(self):
        with fake_endpoint.Kit(case(dict(LOOK, wait_seconds=1.5), GOOD)) as kit, advisor(kit.settings(), kit.cert) as a, ThreadPoolExecutor(1) as pool:
            epoch = a.call("/api/session")[1]["snapshot"]["session_epoch"]
            answer = pool.submit(a.call, "/api/ask", {"question": QUESTION})
            time.sleep(0.7)
            self.assertEqual(200, a.call("/api/reset", {"session_epoch": epoch})[0])
            status, out = answer.result()
            self.assertEqual((409, "stale_session"), (status, out["error"]))
        with Service("tools") as mine, fake_endpoint.Kit(case(LOOK, fallback=[LOOK])) as kit, advisor(kit.settings(), kit.cert, DUST_TOOLS_URL=mine.url) as a:
            mine.process.kill()
            mine.process.wait()
            status, out = a.call("/api/ask", {"question": QUESTION})
            self.assertEqual((503, "tools_unavailable", 1), (status, out["error"], len(kit.log())), "another model cannot help")
            self.assertEqual("tools_unavailable", self.traces(a.log())[0]["outcome"])


class Line(unittest.TestCase):
    """What Java's own HTTP client does on a bad line. The server counts the requests that arrive."""

    def serve(self, how):
        url, cert, count = self.listen(lambda c, n, stop, body: how(c, n, stop))
        return {p + n: v for p, name in (("ADVISOR_", "one"), ("ADVISOR_FALLBACK_", "two")) for n, v in (("ENDPOINT", url), ("KEY", "any"), ("MODEL", name))}, cert, count

    def listen(self, how):
        """An address that how answers for. Also for the tests of the other class."""
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        cert, key = fake_endpoint.make_certificate(folder.name)
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(str(cert), str(key))
        listener, count, stop = socket.create_server(("127.0.0.1", 0)), [], threading.Event()
        self.addCleanup(stop.set)
        self.addCleanup(listener.close)

        def one(plain):
            try:
                with context.wrap_socket(plain, server_side=True) as c:
                    while True:
                        got = b""
                        while b"\r\n\r\n" not in got:
                            part = c.recv(65536)
                            if not part:
                                return
                            got += part
                        head, body = got.split(b"\r\n\r\n", 1)
                        size = int(re.search(rb"(?i)content-length: (\d+)", head)[1])
                        while len(body) < size:
                            body += c.recv(65536)
                        count.append(json.loads(body)["model"])
                        if how(c, len(count), stop, json.loads(body)) == "close":
                            return
            except OSError:
                pass

        def run():
            while True:
                try:
                    plain, _ = listener.accept()
                except OSError:
                    return
                threading.Thread(target=one, args=(plain,), daemon=True).start()
        threading.Thread(target=run, daemon=True).start()
        return "https://127.0.0.1:%d/v1" % listener.getsockname()[1], str(cert), count

    @staticmethod
    def send(c, d, cut=0):
        data = json.dumps(d["body"]).encode()
        c.sendall(b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: %d\r\n\r\n" % len(data) + (data[:-cut] if cut else data))

    def test_a_line_that_drops_is_not_tried_again(self):
        """Closed before any reply, on a new connection and on one that was used before."""
        for before in (0, 1):
            def how(c, n, stop):
                if n <= before:
                    return self.send(c, LOOK)
                return "close"
            settings, cert, count = self.serve(how)
            with advisor(settings, cert) as a:
                out = a.call("/api/ask", {"question": QUESTION})[1]
            self.assertEqual(["unreachable"] * 2, [f["reason"] for f in out["failed"]])
            self.assertEqual(["one"] * (before + 1) + ["two"], count)

    def test_a_reply_that_stops_in_the_middle(self):
        def how(c, n, stop):
            self.send(c, GOOD, cut=20)
            stop.wait(30)
            return "close"
        settings, cert, count = self.serve(how)
        with advisor(settings, cert) as a:
            start = time.time()
            out = a.call("/api/ask", {"question": QUESTION})[1]
            took = time.time() - start
        self.assertEqual((["timeout"] * 2, ["one", "two"]), ([f["reason"] for f in out["failed"]], count))
        self.assertTrue(9.4 < took < 11, took)


def each(suite):
    for t in suite:
        yield from each(t) if isinstance(t, unittest.TestSuite) else (t,)


def main():
    """Every test starts its own advisor, so three run at a time. Arguments: names of tests, or none for all."""
    def one(test):
        result = unittest.TestResult()
        test.run(result)
        return test, result.failures + result.errors
    load, module = unittest.defaultTestLoader, sys.modules["__main__"]
    tests = list(each(load.loadTestsFromNames(sys.argv[1:], module) if sys.argv[1:] else load.loadTestsFromModule(module)))
    module.setUpModule()
    try:
        with ThreadPoolExecutor(3) as pool:
            done = list(pool.map(one, tests))
    finally:
        module.tearDownModule()
    for test, problems in done:
        print("%s ... %s" % (test.id(), "FAIL" if problems else "ok"))
        for _, text in problems:
            print(text)
    print("Ran %d tests: %s" % (len(done), "FAILED" if any(p for _, p in done) else "OK"))
    sys.exit(not done or any(p for _, p in done))


if __name__ == "__main__":
    main()
