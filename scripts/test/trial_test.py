"""Offline tests of the made-up model service of the gateway's trial, over real TLS on 127.0.0.1."""
import contextlib, http.client, io, json, os, socket, ssl, subprocess, sys, tempfile, time, unittest
from unittest import mock

import yaml

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "trial"))
import gateway_check as g  # noqa: E402
import model_service as m  # noqa: E402

KEYS = {"first": "trial-key-SECRET-1", "second": "trial-key-SECRET-2"}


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
                return 404, "", b"{}"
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
        if status != 200 and fault == "hides errors":
            status, answer = 200, json.dumps(m.answer({"content": "OK."})).encode()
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

    def trial(self, plan, gateway, **more):
        said, before = [], len(self.lines)
        plans = {**g.PLANS, "calls": [(a, "slow-0" if b == "slow-20" else b) for a, b in g.PLANS["calls"]]}
        with mock.patch.dict(g.PLANS, plans):
            g.call(plan, said.append, gateway, 0)
            time.sleep(0.3)
            out = g.judge(plan, said, list(self.lines), **more)
        self.said, self.now = said, list(self.lines)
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
        self.assertEqual(["gateway key: it went out to the model service"], self.verdicts(self.trial("key", Gateway(self, "key in the body")), "PROBLEM"))
        self.lines.clear()
        self.service.lines = self.service.arrivals = 0
        self.service.write("ready")
        for fault in ("down", "changes messages", "drops tools"):   # not even the control works
            out = self.trial("calls", Gateway(self, fault))
            self.assertEqual(1, len(out), out)
            self.assertIn("unknown: control: the first call must work", out[0])
        for fault, text in (("own key", "gateway key: it went out"), ("both keys", "gateway key: it went out"), ("changes one", "arrivals: 1 fit no call"), ("one key for both", "key of dust-second: call 2 came with the key first"),
                            ("retries", "status-503: it arrived 2 times"), ("retries 429", "status-429: it arrived 2 times"), ("follows", "redirect: the gateway followed it"),
                            ("asks there and hides it", "redirect: the gateway followed it"), ("sorts arguments", "tool: it arrived once, unchanged, but what came back is wrong"),
                            ("hides errors", "status-401: it arrived once, unchanged, but"), ("cuts", "large: it arrived 0 times"), ("any model", "unknown model: it was answered"),
                            ("down later", "dust-second, ok: it arrived 0 times")):
            out = self.trial("calls", Gateway(self, fault))
            self.assertIn(text, "\n".join(self.verdicts(out, "PROBLEM")), fault)

    def test_a_certificate(self):
        for port in ("unknown-authority", "other-name"):
            gateway = Gateway(self)
            gateway.ports["dust-main"] = port
            out = self.trial("tls", gateway, port=port)
            self.assertEqual([], self.bad(out), out)
            self.assertIn("certificate, %s: the gateway refused it, and no request arrived" % port, self.verdicts(out, "ok"))
            other = "other-name" if port == "unknown-authority" else "unknown-authority"
            self.assertIn("? certificate, %s: no request arrived, but" % other, "".join(self.bad(g.judge("tls", self.said, self.now, port=other))))
            self.assertIn("? certificate: port=", "".join(self.bad(g.judge("tls", self.said, self.now))))
            cut = [x for x in self.now if "ALERT" not in x.get("reason", "")]   # the refusal is not in the log
            self.assertIn("proves nothing", "".join(self.bad(g.judge("tls", self.said, [{**x, "n": i} for i, x in enumerate(cut)], port=port))))
        last = [*self.said[:3], {**self.said[3], "status": 503, "says": "nothing"}, self.said[4]]
        self.assertIn("? control: the last call must work too. Status 503", self.bad(g.judge("tls", last, self.now, port=port)))
        self.strict = ssl._create_unverified_context()   # a gateway that does not look
        gateway.ports["dust-main"] = "other-name"
        out = "\n".join(self.verdicts(self.trial("tls", gateway, port="other-name"), "PROBLEM"))
        self.assertIn("1 requests came to a port whose certificate must be refused", out)
        self.assertIn("certificate, other-name: the call was answered", out)

    def test_the_token_limit(self):
        out = self.trial("limit", Gateway(self, limit=10))
        self.assertEqual([], self.bad(out))
        self.assertIn("limit: dust-main is stopped after 1 calls, and the refused one was not sent on", self.verdicts(out, "ok"))
        self.assertIn("an answer without a token count: it is not counted", self.verdicts(out, "seen"))
        self.assertIn("an answer without a token count: it counts, the next call was refused", self.verdicts(self.trial("limit", Gateway(self, "guesses tokens", 10)), "seen"))
        self.assertIn("limit: 6 calls went through", self.bad(self.trial("limit", Gateway(self))))
        self.assertIn("limit: the refused call was sent on all the same", self.bad(self.trial("limit", Gateway(self, "sends refused calls", 10))))
        both = Gateway(self, limit=10)
        both.used["dust-second"] = 10
        self.assertIn("limit: dust-second does not work any more (status 429)", self.bad(self.trial("limit", both)))
        self.assertTrue([x for x in self.bad(self.trial("limit", Gateway(self, "down later", 10))) if x.startswith("? limit: the calls to dust-main got")])

    def test_a_changed_key(self):
        gateway = Gateway(self)
        self.assertEqual([], self.bad(self.trial("key", gateway)))
        self.assertIn("key of dust-main: call 1 came with the key first, not with second", self.bad(self.trial("key", gateway, keys={"dust-main": "second"})))
        self.assertIn("redirect: the gateway followed it", self.bad(g.judge("key", [*self.said[:2], {**self.said[2], "says": "landed"}, self.said[3]], self.now)))
        gateway.keys["dust-main"] = "second"
        self.assertEqual([], self.bad(self.trial("key", gateway, keys={"dust-main": "second"})))
        self.assertIn("changed key: the second call got status 503", self.bad(self.trial("key", Gateway(self, "down later"))))

    def test_what_is_not_complete_proves_nothing(self):
        self.trial("key", Gateway(self))
        said, lines = self.said, self.now
        self.assertEqual([], self.bad(g.judge("key", said, lines)))
        for calls in ([], said[:-1], said[1:], said[:2] + said[3:], said[:1] + said[2:], [{**said[0], "plan": "tls"}] + said[1:], said[:2] + [{**said[2], "case": "slow-1"}] + said[3:], said[:-1] + [{"what": "end", "calls": 3}]):
            self.assertIn("unknown: calls: ", g.judge("key", calls, lines)[0])
        self.assertIn("unknown: calls: ", g.judge("tls", said, lines)[0])
        for log in ([], lines[1:], lines[:2] + lines[3:], lines + [{"n": len(lines), "what": "fault", "port": "right", "how": "x"}]):
            self.assertIn("unknown: log of the service: it is not complete", g.judge("key", said, log)[0])

    def test_the_program(self):
        """Straight to the service, as if it was the gateway: every call comes with the key of the caller."""
        env = {"GATEWAY": "https://localhost:%d" % self.service.servers["right"].server_address[1], "KEY": self.dir + "/keys/first", "CA": self.dir + "/right/tls.crt", "PATH": os.environ["PATH"], "PAUSE": "0"}
        run = lambda *a, **e: subprocess.run([sys.executable, "-I", HERE + "/trial/gateway_check.py", *a], env={**env, **e}, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, universal_newlines=True)
        done = run("call", "key")
        self.assertEqual(0, done.returncode, done.stdout)
        time.sleep(0.3)
        for name, text in (("calls", done.stdout), ("log", "".join(json.dumps(x) + "\n" for x in list(self.lines))), ("half", done.stdout[:-5])):
            with open(self.dir + "/" + name, "w") as f:
                f.write(text)
        judge = lambda *a: (lambda r: (r.returncode, r.stdout.split(":")[0]))(run("judge", *a))
        calls, log = self.dir + "/calls", self.dir + "/log"
        self.assertEqual((0, "ok"), judge("key", calls, log))
        self.assertEqual((1, "PROBLEM"), judge("key", calls, log, "dust-main=second"))
        self.assertEqual((2, "unknown"), judge("tls", calls, log, "port=other-name"))
        self.assertEqual((2, "unknown"), judge("key", self.dir + "/half", log))
        self.assertEqual((2, "unknown"), judge("key", calls, self.dir + "/missing"))
        for wrong in ((), ("call",), ("call", "x"), ("judge", "key", calls), ("judge", "key", calls, log, "port=right")):
            self.assertEqual(3, run(*wrong).returncode, wrong)
        refused = run("call", "key", CA=self.dir + "/other-name/tls.crt")   # not the authority of this address
        self.assertEqual([0, 0], [json.loads(x)["status"] for x in refused.stdout.splitlines()[1:-1]])
        self.assertFalse("SECRET" in done.stdout + refused.stdout, "a key is in the output")
        with contextlib.suppress(OSError), mock.patch.dict(os.environ, {**env, "GATEWAY": "http://localhost:1"}):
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
