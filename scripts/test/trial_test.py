"""Offline tests of the made-up model service of the gateway's trial, over real TLS on 127.0.0.1."""
import http.client, json, os, ssl, subprocess, sys, tempfile, unittest

import yaml

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "trial"))
import model_service as m  # noqa: E402

KEYS = {"first": "trial-key-SECRET-1", "second": "trial-key-SECRET-2"}


class ModelService(unittest.TestCase):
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
        self.service = m.Service(certs, self.dir + "/keys", self.lines.append, dict.fromkeys(m.PORTS, 0), "127.0.0.1")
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

    def test_answers(self):
        status, d = self.call("ok")
        self.assertEqual((200, "OK.", 30), (status, d["choices"][0]["message"]["content"], d["usage"]["total_tokens"]))
        self.assertEqual([{"n": 1, "port": "right", "path": "/v1/chat/completions", "key": "first", "bytes": len(json.dumps(self.sent)), "case": "ok", "checksum": m.checksum(self.sent), "stream": False}], self.lines)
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
        self.assertEqual("other", self.lines[-1]["path"])
        self.assertEqual(404, self.call("ok", method="GET")[0])

    def test_a_redirect_is_counted_where_it_leads(self):
        self.assertEqual(307, self.call("redirect")[0])
        self.assertEqual([m.LANDED], [self.location] + [x["path"] for x in self.lines if x["path"] == m.LANDED])
        self.assertEqual((200, "landed"), (lambda s, d: (s, d["choices"][0]["message"]["content"]))(*self.call("ok", path=self.location)))
        self.assertEqual(m.LANDED, self.lines[-1]["path"])

    def test_keys(self):
        for key, name in (("", "none"), ("wrong", "unknown"), ("second", "unknown")):
            self.assertEqual((401, name), (self.call("ok", key)[0], self.lines[-1]["key"]))
        self.key("second")   # a changed Secret, without a restart
        self.assertEqual((200, "second"), (self.call("ok", "second")[0], self.lines[-1]["key"]))
        self.assertNotIn("gateway_key", self.lines[-1])
        self.call("ok", headers={"X-Other": "sk-oai-SECRET"})
        self.assertTrue(self.lines[-1]["gateway_key"])
        self.call("ok", "sk-oai-SECRET")
        self.assertEqual((True, "unknown"), (self.lines[-1]["gateway_key"], self.lines[-1]["key"]))

    def test_a_change_on_the_way_changes_the_checksum(self):
        body = {"model": "a", "messages": [{"role": "user", "content": "trial: ok"}], "tools": [{"x": 1, "y": [1, 2]}]}
        self.assertEqual(m.checksum(body), m.checksum({"tools": [{"y": [1, 2], "x": 1}], "messages": body["messages"], "model": "b"}))
        for other in ({**body, "tools": [{"x": 1, "y": [2, 1]}]}, {**body, "tools": None}, {**body, "messages": body["messages"] * 2}):
            self.assertNotEqual(m.checksum(body), m.checksum(other))

    def test_a_certificate_that_is_refused_brings_no_request(self):
        for port in ("unknown-authority", "other-name"):
            with self.assertRaises(ssl.SSLCertVerificationError):
                self.call("ok", port=port)
        self.trust.check_hostname, self.trust.verify_mode = False, ssl.CERT_NONE   # a client that does not look
        for port in ("unknown-authority", "other-name"):
            self.assertEqual(200, self.call("ok", port=port)[0])
        with_path = [x["port"] for x in self.lines if "path" in x]
        self.assertEqual(["unknown-authority", "other-name"], with_path)
        self.assertFalse([x for x in self.lines if x.get("event", "").startswith("fault")])

    def test_the_program_with_its_settings(self):
        os.mkdir(self.dir + "/certs")
        for name, port in (("right", "right"), ("other-name", "other-name")):
            os.symlink(self.dir + "/" + port, self.dir + "/certs/" + name)
        code = "import sys; sys.path.insert(0, %r); import model_service as m; m.PORTS.update(dict.fromkeys(m.PORTS, 0)); m.threading.Event.wait = lambda *a: None; m.main()" % (HERE + "/trial")
        r = subprocess.run([sys.executable, "-c", code], env={"PATH": os.environ["PATH"], "TMPDIR": self.dir, "HOST": "localhost", "KEYS": self.dir + "/keys", "CERTS": self.dir + "/certs"}, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, universal_newlines=True, timeout=30)
        self.assertEqual((0, '{"n": 0, "event": "ready"}\n'), (r.returncode, r.stdout))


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
        self.assertIn(":%X " % m.PORTS["right"], pod["containers"][0]["readinessProbe"]["exec"]["command"][-1])
        self.assertFalse(pod["automountServiceAccountToken"])
        self.assertEqual([], by["NetworkPolicy", "trial-model"]["spec"]["egress"])
        self.assertNotIn("Route", {d["kind"] for d in docs})


if __name__ == "__main__":
    unittest.main()
