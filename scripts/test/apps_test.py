"""The two built services, over HTTP. Every tool result goes through contracts/check.py and the expected scores.

Run it with scripts/test/apps-test.sh, which builds first. No model and no network are needed.
"""
import concurrent.futures
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from http import server as http_server
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "contracts"), str(ROOT / "contracts/calculator")]
import check  # noqa: E402

HTTP = urllib.request.build_opener(urllib.request.ProxyHandler({}))       # never through a proxy
STEPS = ["%02d:%02d" % (m // 60, m % 60) for m in (n % (24 * 60) for n in range(15 * 60, 30 * 60 + 1, 15))]
FIXTURES = ROOT / "contracts/fixtures"
servers, urls, inside, logs = {}, {}, {}, tempfile.TemporaryDirectory()


def http(service, path, body=None, kind="application/json"):
    """Status and JSON of a call. A body makes it a POST."""
    data = body if isinstance(body, (bytes, type(None))) else json.dumps(body).encode()
    q = urllib.request.Request(urls[service] + path, data, {"Content-Type": kind} if data is not None else {})
    try:
        with HTTP.open(q, timeout=20) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        text = e.read()
        return e.code, json.loads(text) if text[:1] == b"{" else {}


def free():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def start(service, wait="/q/health/ready", **env):
    port = free()
    urls[service] = "http://127.0.0.1:%d" % port
    env = {"DUST_SIGN_IN": "off", "DUST_INSIDE_PORT": str(free()), **env}
    inside[service] = env["DUST_INSIDE_PORT"]
    clean = {k: v for k, v in os.environ.items() if not k.startswith(("QUARKUS_", "DUST_"))}
    log = Path(logs.name) / (service + ".log")
    with open(log, "ab") as out:
        servers[service] = subprocess.Popen(["java", "-jar", str(ROOT / "apps" / service / "target/quarkus-app/quarkus-run.jar")],
                                            stdout=out, stderr=out, env=dict(clean, QUARKUS_HTTP_PORT=str(port), **env))
    end = time.time() + 30
    while time.time() < end and servers[service].poll() is None:
        try:
            if http(service, wait)[0] == 200:
                return
        except OSError:
            time.sleep(0.1)
    raise RuntimeError(service + " did not start:\n" + log.read_text())


def stop(service):
    servers[service].terminate()
    servers[service].wait(15)


def setUpModule():
    try:
        start("tools")
        start("advisor", DUST_TOOLS_URL=urls["tools"])
    except BaseException:
        tearDownModule()
        raise


def tearDownModule():
    for s in servers.values():
        if s.poll() is None:
            s.kill()
        s.wait()
    logs.cleanup()


def move(epoch, to):
    return http("advisor", "/api/clock", {"session_epoch": epoch, "time": to})


def reset():
    status, s = http("advisor", "/api/reset", {"session_epoch": http("advisor", "/api/session")[1]["snapshot"]["session_epoch"]})
    assert status == 200, s
    return s["snapshot"]["session_epoch"]


def risk_table(view):
    """Status, score, level, parts and worst end per flight, in the form of expected-scores.json."""
    out = {}
    for c in view["calls"]:
        if c["request"]["tool"] != "flight_risk_score":
            continue
        e = {i["field"]: i for i in c["result"]["evidence"]}
        if e["score"]["value"] is None:
            why = e["score"]["missing_reason"]
            r = {"status": "landed"} if why == "landed" else {"status": "not_scored", "reason": why}
        else:
            r = {"status": "scored", "score": e["score"]["value"], "level": e["level"]["value"], "worst_end": e["worst_end"]["value"],
                 "parts": {k: e["contribution_" + n]["value"] for k, n in (("visibility", "visibility"), ("gust", "gust"))}}
        out[c["request"]["arguments"]["flight"]] = r
    return out


class Tools(unittest.TestCase):
    def test_every_moment_keeps_the_contract(self):
        """All 61 replay times with both rules: 74 calls each, checked value by value."""
        def one(at_rule):
            status, v = http("advisor", "/api/view?at=%s&rule=%s" % at_rule)
            return at_rule, status, v
        with concurrent.futures.ThreadPoolExecutor(4) as pool:
            views = list(pool.map(one, [(t, r) for t in STEPS for r in ("2.0", "2.1")]))
        day = check.sample_day()
        self.assertEqual(122, len(views))
        for (at, rule), status, v in views:
            with self.subTest(at=at, rule=rule):
                self.assertEqual(200, status)
                self.assertEqual((at, rule), (v["snapshot"]["replay_time"][11:16], v["snapshot"]["rule_version"]))
                self.assertEqual(2 + 2 * len(day["airports"]) + len(day["aircraft"]) + 3 * len(day["flights"]), len(v["calls"]))
                self.assertEqual({"ok"}, {c["result"]["status"] for c in v["calls"]})
                self.assertEqual([], check.check_calls(v["calls"], day))

    def test_expected_scores(self):
        seen = set()
        for want in json.loads((FIXTURES / "expected-scores.json").read_text())["results"]:
            at, rule = want["replay_time"][11:16], want["rule_version"]
            v = http("advisor", "/api/view?at=%s&rule=%s" % (at, rule))[1]
            with self.subTest(at=at, rule=rule):
                self.assertEqual(want["forecast_issue"], v["snapshot"]["forecast_issue"])
                self.assertEqual(want["flights"], risk_table(v))
            seen.add((at, rule))
        for kind, tool, about in (("alerts", "gust_front_alert", "airports"), ("exposure", "aircraft_exposure", "aircraft")):
            for want in json.loads((FIXTURES / "expected-scores.json").read_text())[kind]:
                v = http("advisor", "/api/view?at=" + want["replay_time"][11:16])[1]
                got = {next(iter(c["request"]["arguments"].values())): {e["field"]: e["value"] for e in c["result"]["evidence"]} for c in v["calls"] if c["request"]["tool"] == tool}
                self.assertEqual(want[about].keys(), got.keys())
                self.assertEqual(want[about], {k: {f: got[k][f] for f in w} for k, w in want[about].items()}, (kind, want["replay_time"]))
        self.assertLessEqual({(t, r) for t in ("15:00", "19:00", "20:00", "21:00", "00:00", "03:00", "06:00") for r in ("2.0", "2.1")}, seen)

    def test_asked_times_and_the_manual(self):
        """Calls that the view does not make: a time that is asked for, also between two steps and after the forecast."""
        snap = http("advisor", "/api/view?at=20:00")[1]["snapshot"]
        calls, first = [], 1
        for tool, args in [("visibility_forecast", {"airports": ["RUH", "DMM"], "time": t}) for t in ("20:00", "22:15", "22:20", "00:00", "02:00", "17:00")] + \
                          [("dust_forecast", {"airports": ["RUH"], "time": t}) for t in ("21:31", "00:05")] + \
                          [("search_ops_manual", {"query": q}) for q in ("delay dust arrival", "hold or divert?", "x")]:
            q = {"snapshot": snap, "tool": tool, "first_evidence_id": first, "arguments": args}
            status, r = http("tools", "/call", q)
            self.assertEqual((200, "ok"), (status, r.get("status")), args)
            calls.append({"request": q, "result": r})
            first += len(r["evidence"])
        self.assertEqual([], check.check_calls(calls))

    def test_wrong_requests(self):
        good = json.loads((FIXTURES / "tools/risk-snd214.json").read_text())
        self.assertEqual((200, good["result"]), http("tools", "/call", good["request"]))
        for body in (b"", b"no json", b"[]", b"null", b'{"tool": "flight_risk_score", "tool": "flight_options"}', b"{} {}"):
            status, r = http("tools", "/call", body)
            self.assertEqual((400, "bad_request"), (status, r.get("error")), body)
        self.assertEqual(415, http("tools", "/call", json.dumps(good["request"]).encode(), "text/plain")[0])
        self.assertEqual(413, http("tools", "/call", b" " * 20000)[0])


class Session(unittest.TestCase):
    def setUp(self):
        self.epoch = reset()

    def test_the_replay(self):
        s = http("advisor", "/api/session")[1]
        self.assertEqual("As of 15:00, forecast issued 15:00, rule v2.0", s["as_of"])
        self.assertEqual(200, move(self.epoch, "20:00")[0])
        v = http("advisor", "/api/view")[1]
        self.assertEqual(("As of 20:00, forecast issued 18:00, rule v2.0", False), (v["as_of"], v["fixed"]))
        fixed = http("advisor", "/api/view?at=00:15&rule=2.1")[1]
        self.assertEqual(("As of 00:15, forecast issued 00:00, rule v2.1", True), (fixed["as_of"], fixed["fixed"]))
        self.assertEqual("As of 20:00, forecast issued 18:00, rule v2.0", http("advisor", "/api/session")[1]["as_of"])
        self.assertEqual((409, "earlier_time"), (lambda r: (r[0], r[1]["error"]))(move(self.epoch, "19:45")))
        self.assertEqual("2015-04-02T00:15:00+03:00", move(self.epoch, "00:15")[1]["snapshot"]["replay_time"], "past midnight is later")
        self.assertEqual(409, move(self.epoch, "20:00")[0])
        new = reset()
        self.assertGreater(new, self.epoch)
        self.assertEqual((409, "stale_session"), (lambda r: (r[0], r[1]["error"]))(move(self.epoch, "20:15")))
        self.assertEqual("15:00", http("advisor", "/api/session")[1]["snapshot"]["replay_time"][11:16])

    def test_wrong_calls_change_nothing(self):
        for path, body in (("/api/clock", {}), ("/api/clock", {"session_epoch": self.epoch}), ("/api/clock", {"session_epoch": str(self.epoch), "time": "16:00"}),
                           ("/api/clock", {"session_epoch": self.epoch, "time": "16:10"}), ("/api/clock", {"session_epoch": self.epoch, "time": "07:00"}),
                           ("/api/clock", {"session_epoch": self.epoch, "time": "16:00", "x": 1}), ("/api/clock", []), ("/api/reset", {}), ("/api/reset", b""), ("/api/clock", b"null"), ("/api/clock", b"{")):
            self.assertEqual(400, http("advisor", path, body)[0], (path, body))
        # a form on another web site can send these, but not JSON
        for kind in ("text/plain", "application/x-www-form-urlencoded"):
            self.assertEqual(415, http("advisor", "/api/reset", json.dumps({"session_epoch": self.epoch}).encode(), kind)[0])
        for query in ("at=20:07", "at=25:00", "at=noon", "rule=1.0", "at=14:45", "at=06:15"):
            self.assertEqual(400, http("advisor", "/api/view?" + query)[0], query)
        s = http("advisor", "/api/session")[1]["snapshot"]
        self.assertEqual((self.epoch, "15:00"), (s["session_epoch"], s["replay_time"][11:16]))

    def test_two_viewers_while_the_presenter_moves_and_resets(self):
        """Each view is one moment and keeps the contract. A view that a reset overtakes is refused."""
        done, problems, moments, stale, views = threading.Event(), [], set(), [], [0, 0]

        def viewer(n):
            try:
                watch(n)
            except Exception as e:                                       # else a thread ends quietly and the other one hides it
                problems.append("viewer %d stopped: %r" % (n, e))

        def watch(n):
            while not done.is_set():
                status, v = http("advisor", "/api/view")
                if status == 409 and v["error"] == "stale_session":
                    stale.append(1)
                elif status != 200:
                    problems.append((status, v))
                else:
                    problems.extend(check.check_calls(v["calls"], day))
                    problems.extend("two snapshots" for c in v["calls"] if c["request"]["snapshot"] != v["snapshot"])
                    views[n] += 1
                    moments.add((v["snapshot"]["session_epoch"], v["snapshot"]["replay_time"]))

        day = check.sample_day()
        threads = [threading.Thread(target=viewer, args=(n,)) for n in range(2)]
        for t in threads:
            t.start()
        end, epoch, rounds = time.time() + 40, self.epoch, 0
        while time.time() < end and (len(stale) < 3 or len(moments) < 20 or min(views) < 10):
            for at in STEPS[1:]:
                self.assertEqual(200, move(epoch, at)[0])
                time.sleep(0.004)
            epoch, rounds = reset(), rounds + 1
        done.set()
        for t in threads:
            t.join()
        self.assertEqual([], problems)
        self.assertGreaterEqual(min(views), 10, "each viewer got views")
        self.assertGreaterEqual(len(stale), 3, "a reset overtook a view")
        self.assertGreaterEqual(len(moments), 20, "the viewers saw the clock move")

    def answers(self):
        """The check of scripts/answers.sh, with an oc that runs the command here instead of in the pod."""
        script = 'oc() { shift 11; bash -c "${1/8082/%s}"; }; . scripts/answers.sh; answers' % inside["advisor"]
        return subprocess.run(["bash", "-c", script], cwd=ROOT, timeout=60).returncode

    def slow_tool_server(self):
        """Each call is answered just inside its own 5 seconds: a view and /data both end at 10 seconds, with no part of a view."""
        class Slow(http_server.BaseHTTPRequestHandler):
            def do_GET(self):
                self.pass_on(None, 0)

            def do_POST(self):
                self.pass_on(self.rfile.read(int(self.headers["Content-Length"])), 4.7)

            def pass_on(self, body, wait):
                time.sleep(wait)
                status, out = http("tools", self.path, body)
                out = json.dumps(out).encode()
                try:
                    self.send_response(status)
                    self.send_header("Content-Length", str(len(out)))
                    self.end_headers()
                    self.wfile.write(out)
                except OSError:
                    pass                                                 # the advisor has given up on this call

            def log_message(self, *_):
                pass

        def timed(what, *args):
            start = time.time()
            return what(*args), time.time() - start

        def data():
            with socket.create_connection(("127.0.0.1", int(inside["advisor"])), 20) as s:
                s.sendall(b"GET /data HTTP/1.0\r\n\r\n")
                return s.makefile("rb").read()

        slow = http_server.ThreadingHTTPServer(("127.0.0.1", 0), Slow)
        threading.Thread(target=slow.serve_forever, daemon=True).start()
        try:
            stop("advisor")
            start("advisor", wait="/q/health/live", DUST_TOOLS_URL="http://127.0.0.1:%d" % slow.server_port)
            self.assertEqual(200, http("advisor", "/api/session")[0])
            with concurrent.futures.ThreadPoolExecutor() as pool:
                view, inner = pool.submit(timed, http, "advisor", "/api/view"), pool.submit(timed, data)
                (status, v), took = view.result()
                said, inner_took = inner.result()
            self.assertEqual((503, {"error": "tools_unavailable", "message": "The tool server does not answer."}), (status, v))
            self.assertRegex(said.decode(), r"(?s)^HTTP/1\.[01] 503 .*\r\n\r\ntools_unavailable\n$")
            for t in (took, inner_took):
                self.assertTrue(9.5 < t < 12, "ended after %.1f s" % t)
        finally:
            slow.shutdown()
            slow.server_close()

    def test_without_the_tool_server_and_after_a_restart(self):
        port = urls["tools"]
        self.assertEqual((200, 0), (http("advisor", "/api/session")[0], self.answers()))
        stop("tools")
        self.assertEqual((200, 1), (http("advisor", "/api/session")[0], self.answers()), "the clock is still there, the data is not")
        status, v = http("advisor", "/api/view")
        self.assertEqual((503, "tools_unavailable"), (status, v["error"]))
        # a new advisor starts without the tool server, answers when it is there, and has a higher epoch
        stop("advisor")
        start("advisor", wait="/q/health/live", DUST_TOOLS_URL=port)
        self.assertEqual(503, http("advisor", "/api/session")[0])
        start("tools")
        stop("advisor")
        start("advisor", DUST_TOOLS_URL=urls["tools"], DUST_RULE_VERSION="2.1")
        s = http("advisor", "/api/session")[1]
        self.assertGreater(s["snapshot"]["session_epoch"], self.epoch)
        self.assertEqual("As of 15:00, forecast issued 15:00, rule v2.1", s["as_of"])
        self.slow_tool_server()
        stop("advisor")                                                  # as before, for the other tests
        start("advisor", DUST_TOOLS_URL=urls["tools"])


PAGE = ("index.html", "style.css", "map.js", "app.js")
OLD_LABELS = ("CAMS", "ttm-vis", "risk v1.4", "Granite Guardian", "Replaying a past", "t more fuel", "umpy", "Red Hat", "fonts.g", "urbulence", "nspection", "orescope", "ind shear alert", "irworth", "v1.1", "Dust on the route")   # parts: the whole words are in no file


def raw(path):
    with HTTP.open(urls["advisor"] + path, timeout=20) as r:
        return r.status, dict(r.headers), r.read().decode()


class Page(unittest.TestCase):
    """The dispatcher's page: served by the advisor, it asks only its own origin, and its numbers are those of the tools."""

    def test_only_its_own_origin(self):
        policy = None
        texts = {}
        for name in PAGE:
            status, headers, text = raw("/" + name if name != "index.html" else "/")
            self.assertEqual(200, status, name)
            policy = policy or headers.get("Content-Security-Policy")
            self.assertEqual(policy, headers.get("Content-Security-Policy"), name)
            self.assertEqual("nosniff", headers.get("X-Content-Type-Options"))
            texts[name] = text
        rules = dict(r.strip().split(" ", 1) for r in policy.split(";"))
        for kind in ("default-src", "script-src", "style-src", "connect-src", "font-src"):
            self.assertEqual("'self'", rules[kind], kind)
        self.assertEqual("'none'", rules["frame-ancestors"])
        for name, text in texts.items():
            outside = [u for u in re.findall(r"(?:https?:)?//[A-Za-z0-9.-]+", text) if u != "http://www.w3.org" and not u.startswith("//")]
            self.assertEqual([], outside, name + " names another origin")
            for old in OLD_LABELS:
                self.assertNotIn(old, text, name)
            self.assertNotIn("@import", text)
            self.assertNotIn("url(", text.replace("url(#dg)", "").replace("url(#dg2)", ""))
        self.assertEqual(["style.css", "map.js", "app.js"], re.findall(r'(?:href|src)="([^"#/][^"]*)"', texts["index.html"]))
        self.assertEqual(["/oauth/sign_in"], re.findall(r'href="(/[^"]*)"', texts["index.html"]), "the way to sign in again")
        self.assertEqual({"/api/session", "/api/view", "/api/clock", "/api/reset", "/api/ask", "/api/assistant"}, set(re.findall(r"'(/api/[a-z]+)", texts["app.js"])))
        for label in ("Sample scenario", "Risk rule v", "Numbers matched to tool results", "Recorded answer", "SAMPLE"):
            self.assertIn(label, texts["app.js"] + texts["index.html"])
        self.assertNotIn(' style="', texts["index.html"] + texts["app.js"], "the policy allows no inline style")

    def test_the_numbers_are_those_of_the_tools(self):
        """app.js reads a view as the page does (node), at four moments and on both rules."""
        node = shutil.which("node")
        self.assertIsNotNone(node, "this test needs node")
        scenario = http("advisor", "/api/session")[1]["scenario"]
        cases = []
        for at, rule in (("15:00", None), ("19:00", None), ("20:00", None), ("00:15", None), ("21:00", "2.1")):
            status, view = http("advisor", "/api/view?at=%s%s" % (at, "&rule=" + rule if rule else ""))
            self.assertEqual(200, status)
            cases.append(view)
        script = "globalThis.window = globalThis; require(process.argv[1]); const d = JSON.parse(require('fs').readFileSync(0));" \
                 "process.stdout.write(JSON.stringify(d.views.map((v, i) => [Dust.read(v, d.scenario), i ? Dust.changes(Dust.read(d.views[i - 1], d.scenario), Dust.read(v, d.scenario)) : []])));"
        got = json.loads(subprocess.run([node, "-e", script, str(ROOT / "apps/advisor/src/main/resources/META-INF/resources/app.js")], input=json.dumps({"views": cases, "scenario": scenario}),
                                        stdout=subprocess.PIPE, universal_newlines=True, check=True, timeout=30).stdout)
        for view, (m, alerts) in zip(cases, got):
            values = {}
            for c in view["calls"]:
                for e in c["result"].get("evidence", []):
                    values.setdefault((e["subject"]["id"], e["field"]), []).append(e["value"])
            table = risk_table(view)
            self.assertEqual(view["snapshot"]["replay_time"][11:16], m["clock"])
            self.assertEqual(view["as_of"], m["asOf"])
            self.assertEqual(sum(1 for r in table.values() if r.get("level") == "red"), m["kpis"][0][0])
            self.assertEqual(sum(1 for (k, f), v in values.items() if f == "goes_below_sample_minimum" and v == [True]), m["kpis"][1][0])
            for f in m["flights"]:
                r = table[f["flight"]]
                self.assertEqual((r.get("score"), r.get("level")), (f["score"], f["level"]), f["flight"])
                self.assertEqual(r.get("reason") or (r["status"] if r["status"] == "landed" else None), f["missing"])
            for a in m["airports"]:
                self.assertEqual(values[(a["code"], "visibility")], [a["visibility"]])
                self.assertEqual(values[(a["code"], "lowest_visibility")], [a["lowest"]])
                self.assertEqual(sorted(values[(a["code"], "dust_index")]), sorted([a["dust"], a["forecastDust"]]))
            lowest = min(a["lowest"] for a in m["airports"])
            self.assertEqual("%.1f km" % lowest, m["kpis"][4][0])
            self.assertEqual(sum(1 for (k, f), v in values.items() if f == "alert" and v == [True]), m["kpis"][2][0])
            self.assertEqual(sum(1 for (k, f), v in values.items() if f == "over_sample_limit" and v == [True]), m["kpis"][3][0])
            for a in m["aircraft"]:
                self.assertEqual([[a[k]] for k in ("dose", "limit", "over")], [values[(a["name"], f)] for f in ("dust_dose", "sample_limit", "over_sample_limit")])
            ranks = [f["score"] for f in m["flights"] if f["score"] is not None]
            self.assertEqual(sorted(ranks, reverse=True), ranks, "highest risk first")
            for kind, clock, text in alerts:
                self.assertEqual(m["clock"], clock)
                self.assertRegex(text, r"^(SND \d+ now (high|medium) risk, score \d\.\d\d|\w+ (visibility down to|no longer below|forecast below) .*|Gust front alert \(sample rule\) for \w+: gusts to \d+ knots expected at \d\d:\d\d|Aircraft \d\d passed the sample dust limit)$")
        self.assertTrue(any("SND 214 now high risk" in t for _, (m, a) in zip(cases, got) for _, _, t in a), "the alert of the story")
        self.assertTrue(any("Aircraft 05 passed the sample dust limit" in t for _, (m, a) in zip(cases, got) for _, _, t in a), "the fleet beat")
        self.assertEqual(cases[0]["snapshot"]["scenario_version"], "2")
        self.assertTrue(scenario["label"].startswith("Sample storm modelled on Riyadh, 1 April 2015."))


if __name__ == "__main__":
    unittest.main(verbosity=2)
