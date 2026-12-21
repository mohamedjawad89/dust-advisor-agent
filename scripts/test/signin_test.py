"""Who gets into the advisor, over HTTP on 127.0.0.1, with a small server that gives the two groups like the cluster.

Run it with scripts/test/apps-test.sh, which builds first. The sign-in proxy itself is not here: the tests send what it sends.
"""
import http.server, json, os, pathlib, socket, ssl, subprocess, sys, tempfile, threading, time, unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
from assistant_test import ROOT, Service, fake_endpoint, free  # noqa: E402

PASS = "pass-of-the-pod-1"
AT = "@" + "cluster.local"                                              # what the proxy adds to a name without an @
READS = ["/api/session", "/api/view", "/api/assistant", "/", "/nothing", "/q/health/live", "/q/health"]


class Cluster:
    """Answers for the two groups like the cluster's own API. status is what it says instead, seen what was asked."""

    def __init__(self, folder):
        self.viewers, self.presenters, self.status, self.seen = ["ann", "bob@example.com"], ["pat"], None, []
        self.cert, key = map(str, fake_endpoint.make_certificate(folder))
        self.file = os.path.join(folder, "pass")
        pathlib.Path(self.file).write_text(PASS + "\n")
        outer = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                name = self.path.rsplit("/", 1)[1]
                outer.seen.append(self.path)
                body = {"kind": "Group", "metadata": {"name": name}, "users": {"dust-viewers": outer.viewers, "dust-presenters": outer.presenters}.get(name)}
                status = outer.status or (200 if self.headers["Authorization"] == "Bearer " + PASS else 401)
                if body["users"] is None:
                    status = 404
                data = json.dumps(body if status == 200 else {"kind": "Status"}).encode()
                self.send_response(status)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def log_message(self, *a):
                pass
        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(self.cert, key)
        self.server.socket = context.wrap_socket(self.server.socket, server_side=True)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def settings(self):
        return {"DUST_SIGN_IN": "on", "DUST_CLUSTER_URL": "https://127.0.0.1:%d" % self.server.server_address[1], "DUST_CLUSTER_CA_FILE": self.cert, "DUST_CLUSTER_TOKEN_FILE": self.file}


class SignIn(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tools = Service("tools")
        cls.addClassCleanup(cls.tools.__exit__)

    def start(self, **env):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.cluster = Cluster(folder.name)
        self.addCleanup(self.cluster.server.server_close)
        self.addCleanup(self.cluster.server.shutdown)
        self.a = Service("advisor", **{"DUST_TOOLS_URL": self.tools.url, **self.cluster.settings(), **env})
        self.addCleanup(self.a.__exit__)

    def ask(self, who=None, path="/api/session", body=None, method=None, origin=True, headers=(), port=None):
        """A raw request, because a client library would tidy up what is wrong here. Status and the fixed word."""
        port = port or int(self.a.url.rsplit(":", 1)[1])
        data = b"" if body is None else json.dumps(body).encode()
        lines = ["%s %s HTTP/1.1" % (method or ("GET" if body is None else "POST"), path), "Host: dust.example.com", "Connection: close"]
        lines += ["Content-Type: application/json", "Content-Length: %d" % len(data)] if body is not None else []
        lines += ["X-Forwarded-Email: " + who] if who is not None else []
        lines += ["Origin: https://dust.example.com" if origin is True else "Origin: " + origin] if origin else []
        with socket.create_connection(("127.0.0.1", port), timeout=30) as s:
            s.sendall("\r\n".join(lines + list(headers) + ["", ""]).encode() + data)
            got = b""
            while True:
                part = s.recv(65536)
                if not part:
                    break
                got += part
        head, _, text = got.partition(b"\r\n\r\n")
        word = json.loads(text).get("error") if b"application/json" in head.split(b"\r\n\r\n")[0] and text[:1] == b"{" else None
        self.text = text.decode(errors="replace")
        return int(head.split()[1]), word

    def epoch(self):
        self.assertEqual(200, self.ask("pat" + AT)[0])
        return json.loads(self.text)["snapshot"]["session_epoch"]

    def test_who_gets_in(self):
        self.start()
        posts = [("/api/ask", {"question": "x"}), ("/api/clock", {"session_epoch": 1, "time": "07:00"}), ("/api/reset", {"session_epoch": 1})]
        for path, body in [(p, None) for p in READS] + posts:
            for who, want in ((None, (401, "not_signed_in")), ("", (401, "not_signed_in")), ("eve" + AT, (403, "not_in_group")), ("ann", (403, "not_in_group")),
                              ("ann@example.com", (403, "not_in_group")), ("ANN" + AT, (403, "not_in_group")), ("bob" + AT, (403, "not_in_group")), ("bob@example.com" + AT, (403, "not_in_group"))):
                self.assertEqual(want, self.ask(who, path, body), (path, who))
        for who, presenter in (("ann" + AT, False), ("bob@example.com", False), ("pat" + AT, True)):
            self.assertEqual((200, None), self.ask(who))
            self.assertIs(presenter, json.loads(self.text)["presenter"])
            self.assertEqual([200, 200], [self.ask(who, p)[0] for p in ("/api/view", "/api/assistant")])
        log = self.a.log()
        for word in (PASS, "ann", "bob", "pat@"):
            self.assertNotIn(word, log)

    def test_forged_headers_of_a_browser(self):
        """The proxy overwrites the one header that counts. The others say nothing here, and two of the one are refused."""
        self.start()
        others = ["X-Forwarded-User: pat", "X-Forwarded-Groups: dust-presenters", "X-Forwarded-Preferred-Username: pat", "Authorization: Bearer " + PASS, "X_Forwarded_Email: pat" + AT]
        self.assertEqual((401, "not_signed_in"), self.ask(None, headers=others))
        self.assertEqual((403, "presenters_only"), self.ask("ann" + AT, "/api/reset", {"session_epoch": 1}, headers=others))
        for second in ("X-Forwarded-Email: pat" + AT, "x-forwarded-email: pat" + AT):
            self.assertEqual((401, "not_signed_in"), self.ask("ann" + AT, headers=[second]))

    def test_a_viewer_cannot_move_the_clock(self):
        self.start()
        epoch, viewer, presenter = self.epoch(), "ann" + AT, "pat" + AT
        for path in ("/api/reset", "/api/reset/", "/api//reset", "/api/./reset", "/api/ask/../reset", "/api/%72eset", "/api/reset;x=/api/ask", "/API/reset", "/api/reset?x=/api/ask", "/nothing"):
            self.assertEqual((403, "presenters_only"), self.ask(viewer, path, {"session_epoch": epoch}), path)
        self.assertEqual((403, "presenters_only"), self.ask(viewer, "/api/clock", {"session_epoch": epoch, "time": "07:00"}))
        for method in ("PUT", "DELETE", "PATCH", "OPTIONS", "PURGE"):
            for path in ("/api/reset", "/api/ask"):
                self.assertEqual((403, "presenters_only"), self.ask(viewer, path, method=method), method)
        self.assertEqual(epoch, self.epoch(), "nothing has changed")
        self.assertEqual((200, None), self.ask(viewer, "/api/ask", {"question": "Why is SND 214 red?"}))
        self.assertEqual((200, None), self.ask(presenter, "/api/clock", {"session_epoch": epoch, "time": "07:00"}))
        self.assertEqual((200, None), self.ask(presenter, "/api/reset", {"session_epoch": epoch}))
        self.assertGreater(self.epoch(), epoch)

    def test_the_limit_is_for_each_person(self):
        self.start()
        for i in range(5):
            self.assertEqual((200, None), self.ask("ann" + AT, "/api/ask", {"question": "Why?"}))
        self.assertEqual((400, "bad_request"), self.ask("ann" + AT, "/api/ask", {}))
        self.assertEqual((429, "too_fast"), self.ask("ann" + AT, "/api/ask", {"question": "Why?"}))
        self.assertEqual((200, None), self.ask("pat" + AT, "/api/ask", {"question": "Why?"}))
        self.assertNotIn("ann", self.a.log())

    def test_requests_from_other_sites(self):
        self.start()
        epoch, who = self.epoch(), "pat" + AT
        for origin in (None, "null", "https://evil.example.com", "https://guide.dust.example.com", "http://dust.example.com", "https://dust.example.com:444", "https://dust.example.com.evil.net", "https://dust.example.com@evil.example.net", "%%%"):
            for path, body in (("/api/reset", {"session_epoch": epoch}), ("/api/clock", {"session_epoch": epoch, "time": "07:00"}), ("/api/ask", {"question": "x"})):
                self.assertEqual((403, "other_site"), self.ask(who, path, body, origin=origin), origin)
        self.assertEqual((403, "other_site"), self.ask(who, "/api/reset", {"session_epoch": epoch}, headers=["Origin: https://evil.example.com"]))
        self.assertEqual(epoch, self.epoch())
        self.assertEqual((200, None), self.ask(who, "/api/view", origin="https://evil.example.com"))
        self.assertEqual((200, None), self.ask(who, "/api/reset", {"session_epoch": epoch}))

    def test_a_change_of_the_groups(self):
        self.start()
        self.assertEqual(200, self.ask("ann" + AT)[0])
        for _ in range(5):
            self.ask("bob@example.com")
        self.assertEqual(2, len(self.cluster.seen), "read once for a few seconds")
        self.cluster.viewers = None                                     # the group is gone
        time.sleep(10.5)
        self.assertEqual((403, "not_in_group"), self.ask("ann" + AT))
        self.assertEqual(200, self.ask("pat" + AT)[0])
        self.cluster.status = 500
        time.sleep(10.5)
        self.assertEqual(200, self.ask("pat" + AT)[0], "a short fault of the cluster stops nobody")

    def test_a_cluster_that_does_not_answer(self):
        self.start()
        self.cluster.status = 403
        self.assertEqual((503, "groups_unavailable"), self.ask("pat" + AT))
        seen = len(self.cluster.seen)
        self.ask("pat" + AT)
        self.assertEqual(seen, len(self.cluster.seen), "not asked again at once")
        self.assertIn("the groups cannot be read: status 403", self.a.log())
        self.assertNotIn(PASS, self.a.log())
        self.cluster.status = None
        time.sleep(2.1)
        self.assertEqual(200, self.ask("pat" + AT)[0])

    def test_a_wrong_certificate_of_the_cluster(self):
        with tempfile.TemporaryDirectory() as folder:
            self.start(DUST_CLUSTER_CA_FILE=str(fake_endpoint.make_certificate(folder)[0]))
            self.assertEqual((503, "groups_unavailable"), self.ask("pat" + AT))
            self.assertEqual([], self.cluster.seen)

    def test_the_port_for_the_scripts(self):
        self.start()
        for path, want in (("/data", 200), ("/data/x", 404), ("/", 404), ("/api/reset", 404)):
            self.assertEqual(want, self.ask(path=path, port=self.a.inside)[0], path)
        self.ask(path="/data", port=self.a.inside)
        self.assertEqual("ok\n", self.text)
        self.assertEqual(404, self.ask(path="/data", body={}, port=self.a.inside)[0])
        self.assertEqual((404, None), self.ask("pat" + AT, "/data"), "not on the port of the proxy")

    def test_the_sign_in_cannot_be_forgotten(self):
        """On without any setting, and off does not start in a cluster."""
        self.assertIn("\ndust.sign-in=on\n", (ROOT / "apps/advisor/src/main/resources/application.properties").read_text())
        for setting in ("", "Off", "false", "no"):
            self.start(DUST_SIGN_IN=setting) if setting else self.start()
            self.assertEqual((401, "not_signed_in"), self.ask())
        clean = {k: v for k, v in os.environ.items() if not k.startswith(("QUARKUS_", "DUST_", "ADVISOR_"))}
        r = subprocess.run(["java", "-jar", str(ROOT / "apps/advisor/target/quarkus-app/quarkus-run.jar")], timeout=60, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                           env=dict(clean, DUST_SIGN_IN="off", KUBERNETES_SERVICE_HOST="api.example.com", QUARKUS_HTTP_PORT=str(free()), DUST_INSIDE_PORT=str(free())))
        self.assertNotEqual(0, r.returncode)
        self.assertIn(b"not allowed in a cluster", r.stdout)


if __name__ == "__main__":
    unittest.main(verbosity=2)
