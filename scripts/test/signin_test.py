"""Who gets into the advisor, over HTTP on 127.0.0.1, with a small server that knows the tokens and the two groups like the cluster.

Run it with scripts/test/apps-test.sh, which builds first. The sign-in proxy itself is not here: the tests send what it sends.
"""
import http.server, json, os, pathlib, socket, ssl, subprocess, sys, tempfile, threading, time, unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
from assistant_test import ROOT, Service, fake_endpoint, free, main  # noqa: E402

PASS = "pass-of-the-pod-1"
MADE_UP = "made-up-"                                                    # a token here, with the name of the account behind it
WHO = "X-Forwarded-Access-" + "Token: "                                 # the header of the proxy that counts
AT = "@" + "cluster.local"                                              # what the proxy adds to a name without an @
READS = ["/api/session", "/api/view", "/api/assistant", "/", "/nothing", "/q/health/live", "/q/health"]


class Cluster:
    """Says whose token it is and who is in the two groups, like the cluster's own API. status is what it says instead, seen what was asked, ended the accounts whose token does not count any more."""

    def __init__(self, folder):
        self.viewers, self.presenters, self.status, self.seen = ["ann", "bob@example.com"], ["pat"], None, []
        self.ended, self.drops = set(), 0
        self.cert, key = map(str, fake_endpoint.make_certificate(folder))
        self.file = os.path.join(folder, "pass")
        pathlib.Path(self.file).write_text(PASS + "\n")
        outer = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_POST(self):
                asked = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                outer.seen.append(self.path)
                given = asked["spec"]["token"]
                name = given[len(MADE_UP):] if given.startswith(MADE_UP) else None
                good = name and name not in outer.ended
                right = self.path == "/apis/authentication.k8s.io/v1/tokenreviews" and (asked["apiVersion"], asked["kind"]) == ("authentication.k8s.io/v1", "TokenReview")
                self.answer({**asked, "status": {"authenticated": True, "user": {"username": name, "groups": ["dust-presenters"]}} if good else {"user": {}, "error": "nobody has " + given}}, 201 if right else 400)

            def do_GET(self):
                name = self.path.rsplit("/", 1)[1]
                outer.seen.append(self.path)
                body = {"kind": "Group", "metadata": {"name": name}, "users": {"dust-viewers": outer.viewers, "dust-presenters": outer.presenters}.get(name)}
                self.answer(body, 404 if body["users"] is None else 200)

            def answer(self, body, good):
                if outer.drops:                                          # as when a connection that was kept open has just been closed
                    outer.drops -= 1
                    self.close_connection = True
                    return
                status = outer.status or (good if self.headers["Authorization"] == "Bearer " + PASS else 401)
                data = json.dumps(body if status < 300 else {"kind": "Status"}).encode()
                self.send_response(status)
                self.send_header("Content-Length", str(len(data)))
                self.send_header("Connection", "close")                  # or Java would use the connection again, although it is HTTP/1.0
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


def setUpModule():
    global tools
    tools = Service("tools")


def tearDownModule():
    tools.__exit__()


class SignIn(unittest.TestCase):
    tls = None

    def start(self, **env):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.cluster = Cluster(folder.name)
        self.addCleanup(self.cluster.server.server_close)
        self.addCleanup(self.cluster.server.shutdown)
        self.a = Service("advisor", **{"DUST_TOOLS_URL": tools.url, **self.cluster.settings(), **env})
        self.addCleanup(self.a.__exit__)

    def ask(self, who=None, path="/api/session", body=None, method=None, origin=True, headers=(), port=None):
        """A raw request, because a client library would tidy up what is wrong here. Status and the fixed word."""
        port = port or self.a.port
        data = b"" if body is None else json.dumps(body).encode()
        lines = ["%s %s HTTP/1.1" % (method or ("GET" if body is None else "POST"), path), "Host: dust.example.com", "Connection: close"]
        lines += ["Content-Type: application/json", "Content-Length: %d" % len(data)] if body is not None else []
        lines += [WHO + (MADE_UP + who if who else "")] if who is not None else []
        lines += ["Origin: https://dust.example.com" if origin is True else "Origin: " + origin] if origin else []
        with socket.create_connection(("127.0.0.1", port), timeout=30) as plain, (self.tls.wrap_socket(plain, server_hostname="127.0.0.1") if self.tls else plain) as s:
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
        self.assertEqual(200, self.ask("pat")[0])
        return json.loads(self.text)["snapshot"]["session_epoch"]

    def test_who_gets_in(self):
        self.start()
        posts = [("/api/ask", {"question": "x"}), ("/api/clock", {"session_epoch": 1, "time": "07:00"}), ("/api/reset", {"session_epoch": 1})]
        for path, body in [(p, None) for p in READS] + posts:
            for who, want in ((None, (401, "not_signed_in")), ("", (401, "not_signed_in")), ("eve", (403, "not_in_group")), ("ann" + AT, (403, "not_in_group")),
                              ("ann@example.com", (403, "not_in_group")), ("ANN", (403, "not_in_group")), ("bob", (403, "not_in_group")), ("system:serviceaccount:dust-app:tools", (403, "not_in_group"))):
                self.assertEqual(want, self.ask(who, path, body), (path, who))
        for who, presenter in (("ann", False), ("bob@example.com", False), ("pat", True)):
            self.assertEqual((200, None), self.ask(who))
            self.assertIs(presenter, json.loads(self.text)["presenter"])
            self.assertEqual([200, 200], [self.ask(who, p)[0] for p in ("/api/view", "/api/assistant")])
        log = self.a.log()
        for word in (PASS, MADE_UP, "ann", "bob", "eve"):
            self.assertNotIn(word, log)

    def test_forged_headers_of_a_browser(self):
        """The proxy overwrites the one header that counts. Names say nothing here, and two tokens are refused."""
        self.start()
        others = ["X-Forwarded-User: pat", "X-Forwarded-Email: pat", "X-Forwarded-Groups: dust-presenters", "X-Forwarded-Preferred-Username: pat", "Authorization: Bearer " + PASS, WHO.replace("-", "_") + MADE_UP + "pat", "Cookie: _oauth_proxy=pat"]
        self.assertEqual((401, "not_signed_in"), self.ask(None, headers=others))
        self.assertEqual((403, "presenters_only"), self.ask("ann", "/api/reset", {"session_epoch": 1}, headers=others))
        for second in (WHO + MADE_UP + "pat", WHO.lower() + MADE_UP + "pat", WHO.upper() + MADE_UP + "ann", WHO):
            self.assertEqual((401, "not_signed_in"), self.ask("ann", headers=[second]))
        self.assertNotIn(MADE_UP, self.a.log())

    def test_accounts_that_look_alike(self):
        """The proxy sends the same name for both. Only the account pat is in a group."""
        self.start()
        alike = ["X-Forwarded-User: pat", "X-Forwarded-Email: pat" + AT]
        self.assertEqual((200, None), self.ask("pat", headers=alike))
        self.assertEqual((403, "not_in_group"), self.ask("pat" + AT, headers=alike))
        self.assertEqual((403, "not_in_group"), self.ask("pat" + AT, "/api/reset", {"session_epoch": 1}, headers=alike))

    def test_with_tls_as_in_the_cluster(self):
        """The settings of gitops/apps/demo.yaml: one port with TLS, no plain one, and HTTP/1.1 also for a caller that would take HTTP/2."""
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        cert, key = map(str, fake_endpoint.make_certificate(folder.name))
        port = free()
        self.tls = ssl.create_default_context(cafile=cert)
        self.tls.set_alpn_protocols(["h2", "http/1.1"])

        def up():
            with socket.create_connection(("127.0.0.1", port), timeout=5) as c, self.tls.wrap_socket(c, server_hostname="127.0.0.1") as s:
                self.assertIn(s.selected_alpn_protocol(), (None, "http/1.1"))
                return True
        self.start(up=up, KUBERNETES_SERVICE_HOST="api.example.com", QUARKUS_HTTP_HOST="0.0.0.0", QUARKUS_HTTP_INSECURE_REQUESTS="disabled", QUARKUS_HTTP_SSL_PORT=str(port), QUARKUS_HTTP_SSL_CERTIFICATE_FILES=cert,
                   QUARKUS_HTTP_SSL_CERTIFICATE_KEY_FILES=key, QUARKUS_HTTP_SSL_CERTIFICATE_RELOAD_PERIOD="1H")
        self.assertEqual((200, None), self.ask("pat", port=port))
        epoch = json.loads(self.text)["snapshot"]["session_epoch"]
        self.assertEqual((200, None), self.ask("pat", "/api/reset", {"session_epoch": epoch}, port=port))
        self.assertEqual((401, "not_signed_in"), self.ask(port=port))
        self.tls = None
        with self.assertRaises(OSError):
            self.ask("pat")
        self.assertEqual(200, self.ask(path="/data", port=self.a.inside)[0], "for the scripts, on the own machine only")
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            try:
                s.connect(("192.0.2.1", 9))                             # sends nothing: it only shows this machine's address in a network, if it has one
            except OSError:
                return
            address = s.getsockname()[0]
        socket.create_connection((address, port), timeout=3).close()
        with self.assertRaises(OSError):
            socket.create_connection((address, self.a.inside), timeout=3).close()

    def test_a_viewer_cannot_move_the_clock(self):
        self.start()
        epoch, viewer, presenter = self.epoch(), "ann", "pat"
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
            self.assertEqual((200, None), self.ask("ann", "/api/ask", {"question": "Why?"}))
        self.assertEqual((400, "bad_request"), self.ask("ann", "/api/ask", {}))
        self.assertEqual((429, "too_fast"), self.ask("ann", "/api/ask", {"question": "Why?"}))
        self.assertEqual((200, None), self.ask("pat", "/api/ask", {"question": "Why?"}))
        self.assertNotIn("ann", self.a.log())

    def test_requests_from_other_sites(self):
        self.start()
        epoch, who = self.epoch(), "pat"
        for origin in (None, "null", "https://evil.example.com", "https://guide.dust.example.com", "http://dust.example.com", "https://dust.example.com:444", "https://dust.example.com.evil.net", "https://dust.example.com@evil.example.net", "https://dust.example.com/", "https://dust.example.com/x", "https://dust.example.com?x", "https://dust.example.com#x", "%%%"):
            for path, body in (("/api/reset", {"session_epoch": epoch}), ("/api/clock", {"session_epoch": epoch, "time": "07:00"}), ("/api/ask", {"question": "x"})):
                self.assertEqual((403, "other_site"), self.ask(who, path, body, origin=origin), origin)
        self.assertEqual((403, "other_site"), self.ask(who, "/api/reset", {"session_epoch": epoch}, headers=["Origin: https://evil.example.com"]))
        self.assertEqual(epoch, self.epoch())
        self.assertEqual((200, None), self.ask(who, "/api/view", origin="https://evil.example.com"))
        self.assertEqual((200, None), self.ask(who, "/api/reset", {"session_epoch": epoch}))

    def test_a_change_of_the_groups(self):
        self.start()
        self.assertEqual(200, self.ask("ann")[0])
        for _ in range(5):
            self.ask("bob@example.com")
        self.assertEqual(4, len(self.cluster.seen), "two people and two groups, asked once for a few seconds")
        self.cluster.viewers = None                                     # the group is gone
        time.sleep(10.5)
        self.assertEqual((403, "not_in_group"), self.ask("ann"))
        self.assertEqual(200, self.ask("pat")[0])
        self.cluster.ended.add("bob@example.com")
        self.cluster.viewers = ["bob@example.com"]
        self.assertEqual((401, "not_signed_in"), self.ask("bob@example.com"), "signed out, or the token has ended")
        self.cluster.status = 500
        time.sleep(10.5)
        self.assertEqual(200, self.ask("pat")[0], "a short fault of the cluster stops nobody")

    def test_a_connection_that_breaks(self):
        """One is asked again at once. After two nothing is asked for two seconds."""
        self.start()
        self.cluster.drops = 1
        self.assertEqual((200, None), self.ask("pat"))
        self.assertEqual(4, len(self.cluster.seen))
        self.cluster.drops = 2
        self.assertEqual((503, "groups_unavailable"), self.ask("ann"))
        self.assertEqual(6, len(self.cluster.seen))

    def test_a_cluster_that_does_not_answer(self):
        self.start()
        self.cluster.status = 403
        self.assertEqual((503, "groups_unavailable"), self.ask("pat"))
        seen = len(self.cluster.seen)
        self.ask("pat")
        self.assertEqual(seen, len(self.cluster.seen), "not asked again at once")
        self.assertIn("the cluster cannot be asked who may use this: status 403", self.a.log())
        self.assertNotIn(PASS, self.a.log())
        self.cluster.status = None
        time.sleep(2.1)
        self.assertEqual(200, self.ask("pat")[0])

    def test_a_wrong_certificate_of_the_cluster(self):
        with tempfile.TemporaryDirectory() as folder:
            self.start(DUST_CLUSTER_CA_FILE=str(fake_endpoint.make_certificate(folder)[0]))
            self.assertEqual((503, "groups_unavailable"), self.ask("pat"))
            self.assertEqual([], self.cluster.seen)

    def test_the_port_for_the_scripts(self):
        self.start()
        for path, want in (("/data", 200), ("/data/x", 404), ("/", 404), ("/api/reset", 404)):
            self.assertEqual(want, self.ask(path=path, port=self.a.inside)[0], path)
        self.ask(path="/data", port=self.a.inside)
        self.assertEqual("ok\n", self.text)
        self.assertEqual(404, self.ask(path="/data", body={}, port=self.a.inside)[0])
        self.assertEqual((404, None), self.ask("pat", "/data"), "not on the port of the proxy")

    def test_the_sign_in_cannot_be_forgotten(self):
        """On without any setting, and off does not start in a cluster."""
        self.assertIn("\ndust.sign-in=on\n", (ROOT / "apps/advisor/src/main/resources/application.properties").read_text())
        for setting in ("", "Off", "false", "no"):
            self.start(DUST_SIGN_IN=setting) if setting else self.start()
            self.assertEqual((401, "not_signed_in"), self.ask())
        clean = {k: v for k, v in os.environ.items() if not k.startswith(("QUARKUS_", "DUST_", "ADVISOR_"))}
        for setting, word in (("off", b"not allowed in a cluster"), ("on", b"only TLS is allowed")):
            r = subprocess.run(["java", "-jar", str(ROOT / "apps/advisor/target/quarkus-app/quarkus-run.jar")], timeout=60, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                               env=dict(clean, DUST_SIGN_IN=setting, KUBERNETES_SERVICE_HOST="api.example.com", QUARKUS_HTTP_PORT=str(free()), DUST_INSIDE_PORT=str(free())))
            self.assertNotEqual(0, r.returncode)
            self.assertIn(word, r.stdout)


if __name__ == "__main__":
    main()
