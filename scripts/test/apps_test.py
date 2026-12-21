"""The two built services, over HTTP. Every tool result goes through contracts/check.py and the expected scores.

Run it with scripts/test/apps-test.sh, which builds first. No model and no network are needed.
"""
import concurrent.futures
import json
import os
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "contracts"), str(ROOT / "contracts/calculator")]
import check  # noqa: E402

HTTP = urllib.request.build_opener(urllib.request.ProxyHandler({}))       # never through a proxy
STEPS = ["%02d:%02d" % (m // 60, m % 60) for m in range(6 * 60, 18 * 60 + 1, 15)]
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
                 "parts": {k: e["contribution_" + n]["value"] for k, n in (("visibility", "visibility"), ("gust", "gust"), ("route", "route_dust"))}}
        out[c["request"]["arguments"]["flight"]] = r
    return out


class Tools(unittest.TestCase):
    def test_every_moment_keeps_the_contract(self):
        """All 49 replay times with both rules: 36 calls each, checked value by value."""
        def one(at_rule):
            status, v = http("advisor", "/api/view?at=%s&rule=%s" % at_rule)
            return at_rule, status, v
        with concurrent.futures.ThreadPoolExecutor(4) as pool:
            views = list(pool.map(one, [(t, r) for t in STEPS for r in ("1.0", "1.1")]))
        day = check.sample_day()
        self.assertEqual(98, len(views))
        for (at, rule), status, v in views:
            with self.subTest(at=at, rule=rule):
                self.assertEqual(200, status)
                self.assertEqual((at, rule), (v["snapshot"]["replay_time"][11:16], v["snapshot"]["rule_version"]))
                self.assertEqual(10 + 3 * len(day["flights"]), len(v["calls"]))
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
        self.assertLessEqual({(t, r) for t in ("06:00", "09:00", "11:00", "14:15") for r in ("1.0", "1.1")}, seen)

    def test_asked_times_and_the_manual(self):
        """Calls that the view does not make: a time that is asked for, also between two steps and after the forecast."""
        snap = http("advisor", "/api/view?at=11:00")[1]["snapshot"]
        calls, first = [], 1
        for tool, args in [("visibility_forecast", {"airports": ["RUH", "DMM"], "time": t}) for t in ("11:00", "13:15", "13:20", "15:00", "17:00", "08:00")] + \
                          [("dust_forecast", {"airports": ["RUH"], "time": t}) for t in ("12:31", "15:05")] + \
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
        self.assertEqual("As of 06:00, forecast issued 06:00, rule v1.0", s["as_of"])
        self.assertEqual(200, move(self.epoch, "11:00")[0])
        v = http("advisor", "/api/view")[1]
        self.assertEqual(("As of 11:00, forecast issued 09:00, rule v1.0", False), (v["as_of"], v["fixed"]))
        fixed = http("advisor", "/api/view?at=14:15&rule=1.1")[1]
        self.assertEqual(("As of 14:15, forecast issued 12:00, rule v1.1", True), (fixed["as_of"], fixed["fixed"]))
        self.assertEqual("As of 11:00, forecast issued 09:00, rule v1.0", http("advisor", "/api/session")[1]["as_of"])
        self.assertEqual((409, "earlier_time"), (lambda r: (r[0], r[1]["error"]))(move(self.epoch, "10:45")))
        new = reset()
        self.assertGreater(new, self.epoch)
        self.assertEqual((409, "stale_session"), (lambda r: (r[0], r[1]["error"]))(move(self.epoch, "11:15")))
        self.assertEqual("06:00", http("advisor", "/api/session")[1]["snapshot"]["replay_time"][11:16])

    def test_wrong_calls_change_nothing(self):
        for path, body in (("/api/clock", {}), ("/api/clock", {"session_epoch": self.epoch}), ("/api/clock", {"session_epoch": str(self.epoch), "time": "07:00"}),
                           ("/api/clock", {"session_epoch": self.epoch, "time": "07:10"}), ("/api/clock", {"session_epoch": self.epoch, "time": "19:00"}),
                           ("/api/clock", {"session_epoch": self.epoch, "time": "07:00", "x": 1}), ("/api/clock", []), ("/api/reset", {}), ("/api/reset", b""), ("/api/clock", b"null"), ("/api/clock", b"{")):
            self.assertEqual(400, http("advisor", path, body)[0], (path, body))
        # a form on another web site can send these, but not JSON
        for kind in ("text/plain", "application/x-www-form-urlencoded"):
            self.assertEqual(415, http("advisor", "/api/reset", json.dumps({"session_epoch": self.epoch}).encode(), kind)[0])
        for query in ("at=11:07", "at=25:00", "at=noon", "rule=2.0", "at=05:45"):
            self.assertEqual(400, http("advisor", "/api/view?" + query)[0], query)
        s = http("advisor", "/api/session")[1]["snapshot"]
        self.assertEqual((self.epoch, "06:00"), (s["session_epoch"], s["replay_time"][11:16]))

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
        start("advisor", DUST_TOOLS_URL=urls["tools"], DUST_RULE_VERSION="1.1")
        s = http("advisor", "/api/session")[1]
        self.assertGreater(s["snapshot"]["session_epoch"], self.epoch)
        self.assertEqual("As of 06:00, forecast issued 06:00, rule v1.1", s["as_of"])
        stop("advisor")                                                  # as before, for the other tests
        start("advisor", DUST_TOOLS_URL=urls["tools"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
