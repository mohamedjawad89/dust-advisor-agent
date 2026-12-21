"""scripts/registry-record.py against a small fake registry on 127.0.0.1: a first run makes the record, a second changes
nothing, a new host name replaces the old one, and no run prints the token or what the registry said.
Run: python3 scripts/test/registry_record_test.py"""
import http.server, json, os, pathlib, secrets, subprocess, sys, tempfile, threading, unittest

ROOT = pathlib.Path(__file__).resolve().parents[2]
SCRIPT = str(ROOT / "scripts/registry-record.py")
BASE = "/api/model_registry/v1alpha3"
MARK = secrets.token_hex(8)   # stands for the bearer, made up for each run
PRIVATE = secrets.token_hex(8)   # stands for something only the registry knows, made up for each run


class Registry(http.server.ThreadingHTTPServer):
    def __init__(self):
        super().__init__(("127.0.0.1", 0), Handler)
        self.models, self.versions, self.log, self.fail = {}, {}, [], None
        self.version_id, self.fail_method = None, None


class Handler(http.server.BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def answer(self, status, body=None):
        data = json.dumps(body if body is not None else {"message": "secret detail " + MARK}).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def handle_one(self, method):
        s = self.server
        length = int(self.headers.get("Content-Length") or 0)
        body = json.loads(self.rfile.read(length)) if length else None
        s.log.append((method, self.path, self.headers.get("Authorization"), body))
        if s.fail or s.fail_method == method:
            return self.answer(s.fail or 403)
        path, _, query = self.path.partition("?")
        q = dict(p.split("=", 1) for p in query.split("&") if p)
        if not path.startswith(BASE):
            return self.answer(404)
        path = path[len(BASE):]
        if method == "GET" and path == "/registered_model":
            m = s.models.get(q.get("name"))
            return self.answer(200, m) if m else self.answer(404)
        if method == "POST" and path == "/registered_models":
            m = {"id": str(len(s.models) + 1), "name": body["name"], "description": body["description"]}
            s.models[m["name"]] = m
            return self.answer(201, m)
        if method == "GET" and path == "/model_version":
            v = s.versions.get((q.get("parentResourceId"), q.get("name")))
            return self.answer(200, v) if v else self.answer(404)
        if method == "POST" and path == "/model_versions":
            v = {"id": s.version_id or str(100 + len(s.versions)), "name": body["name"], "registeredModelId": body["registeredModelId"], "customProperties": body["customProperties"]}
            s.versions[(v["registeredModelId"], v["name"])] = v
            return self.answer(201, v)
        if method == "PATCH" and path.startswith("/model_versions/"):
            for v in s.versions.values():
                if v["id"] == path.rsplit("/", 1)[1]:
                    v["customProperties"] = body["customProperties"]
                    return self.answer(200, v)
        return self.answer(404)

    def do_GET(self):
        self.handle_one("GET")

    def do_POST(self):
        self.handle_one("POST")

    def do_PATCH(self):
        self.handle_one("PATCH")


class Record(unittest.TestCase):
    def setUp(self):
        self.registry = Registry()
        threading.Thread(target=self.registry.serve_forever, daemon=True).start()
        self.url = "http://127.0.0.1:%d%s" % (self.registry.server_address[1], BASE)
        fd, self.bearer_file = tempfile.mkstemp()
        os.write(fd, (MARK + "\n").encode())
        os.close(fd)

    def tearDown(self):
        if self.registry:
            self.registry.shutdown()
            self.registry.server_close()
        os.unlink(self.bearer_file)

    def run_it(self, *args, url=None):
        r = subprocess.run([sys.executable, SCRIPT, url or self.url, self.bearer_file, *args], stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True, timeout=60)
        self.assertNotIn(MARK, r.stdout + r.stderr)
        self.assertNotIn(PRIVATE, r.stdout + r.stderr)
        self.assertNotIn("secret detail", r.stdout + r.stderr)
        return r

    def test_first_run_then_nothing_then_a_new_host(self):
        r = self.run_it("granite-4.1-8b", "1", "models.example.test")
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertIn("made", r.stdout)
        version = list(self.registry.versions.values())[0]
        self.assertEqual({"provider_host": {"metadataType": "MetadataStringValue", "string_value": "models.example.test"}}, version["customProperties"])
        self.assertTrue(all(a == "Bearer " + MARK for _, _, a, _ in self.registry.log))
        writes = len([x for x in self.registry.log if x[0] != "GET"])
        r = self.run_it("granite-4.1-8b", "1", "models.example.test")
        self.assertEqual(0, r.returncode)
        self.assertIn("nothing changed", r.stdout)
        self.assertEqual(writes, len([x for x in self.registry.log if x[0] != "GET"]), "a second run writes nothing")
        r = self.run_it("granite-4.1-8b", "1", "other.example.test")
        self.assertEqual(0, r.returncode)
        self.assertIn("provider host changed", r.stdout)
        self.assertEqual("other.example.test", version["customProperties"]["provider_host"]["string_value"])
        self.assertEqual(1, len(self.registry.models))
        self.assertEqual(1, len(self.registry.versions))

    def test_nothing_but_the_host_name(self):
        for host in ("https://models.example.test", "models.example.test/v1", "models.example.test:443", "", "a b"):
            r = self.run_it("granite-4.1-8b", "1", host)
            self.assertEqual(2, r.returncode, host)
        self.assertEqual([], self.registry.log, "nothing is sent")

    def test_only_https_or_this_computer(self):
        r = self.run_it("m", "1", "models.example.test", url="http://registry.example.test" + BASE)
        self.assertEqual(2, r.returncode)
        r = self.run_it("m", "1", "models.example.test", url=self.url.replace(BASE, "/api/other"))
        self.assertEqual(2, r.returncode)

    def test_a_refusal_stops_it_and_says_where(self):
        self.registry.fail = 403
        r = self.run_it("granite-4.1-8b", "1", "models.example.test")
        self.assertEqual(1, r.returncode)
        self.assertIn("answered 403 to GET /registered_model", r.stderr)

    def test_a_refused_update_says_nothing_the_registry_said(self):
        self.registry.version_id = PRIVATE
        self.assertEqual(0, self.run_it("granite-4.1-8b", "1", "models.example.test").returncode)
        self.registry.fail_method = "PATCH"
        r = self.run_it("granite-4.1-8b", "1", "other.example.test")
        self.assertEqual(1, r.returncode)
        self.assertIn("answered 403 to PATCH /model_versions", r.stderr)
        self.assertEqual("/model_versions/" + PRIVATE, self.registry.log[-1][1][len(BASE):])

    def test_an_id_that_is_not_an_id_goes_nowhere(self):
        for bad in ("../" + PRIVATE, PRIVATE + "?x=1", PRIVATE + "#", "a" * 65):
            self.registry.versions.clear()
            self.registry.version_id = bad
            self.assertEqual(0, self.run_it("granite-4.1-8b", "1", "models.example.test").returncode)
            sent = len(self.registry.log)
            r = self.run_it("granite-4.1-8b", "1", "other.example.test")
            self.assertEqual(1, r.returncode, bad)
            self.assertIn("unknown form", r.stderr)
            self.assertFalse([x for x in self.registry.log[sent:] if x[0] == "PATCH"], "no update is sent")

    def test_no_registry(self):
        self.registry.shutdown()
        self.registry.server_close()
        r = self.run_it("granite-4.1-8b", "1", "models.example.test")
        self.assertEqual(1, r.returncode)
        self.assertIn("cannot be reached", r.stderr)
        self.registry = None


if __name__ == "__main__":
    unittest.main(verbosity=1)
