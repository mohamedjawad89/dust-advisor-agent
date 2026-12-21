"""Tests of the fake model provider. Run: scripts/test/model-kit-test.sh"""
import concurrent.futures, http.client, json, os, pathlib, signal, ssl, subprocess, sys, time, unittest
from urllib.parse import urlsplit

sys.path.insert(0, str(pathlib.Path(__file__).parent))
import fake_endpoint, run_case

TOOLS = [{"type": "function", "function": {"name": "x", "parameters": {"type": "object"}}}]
ASK = {"model": "m", "messages": [{"role": "user", "content": "q"}], "tools": TOOLS}
CASES = {"normal", "timeout", "rate-limited", "bad-key", "redirect", "invalid-tool-call", "invalid-tool-call-twice", "both-down"}


def send(kit, body, key="primary", url=None):
    u = urlsplit(url or kit.providers["primary"].url + "/chat/completions")
    c = http.client.HTTPSConnection(u.hostname, u.port, timeout=5, context=ssl.create_default_context(cafile=kit.cert))
    c.request("POST", u.path, body if isinstance(body, str) else json.dumps(body), {"Authorization": "Bearer " + fake_endpoint.KEYS.get(key, key)})
    r = c.getresponse()
    out = r.status, r.headers, json.loads(r.read())
    c.close()
    return out


class Cases(unittest.TestCase):
    def test_every_case(self):
        self.assertEqual(set(fake_endpoint.cases()), CASES)
        with concurrent.futures.ThreadPoolExecutor(4) as pool:
            for name, (problems, _, _) in zip(sorted(CASES), pool.map(run_case.run, sorted(CASES))):
                self.assertEqual(problems, [], name)

    def test_files_say_they_are_not_recordings(self):
        for n in CASES:
            self.assertIn("not a recording", fake_endpoint.load(n)["origin"], n)


class Endpoint(unittest.TestCase):
    def test_unexpected_requests_are_refused(self):
        with fake_endpoint.Kit("normal") as kit:
            asked = {"role": "assistant", "tool_calls": [{"id": "call_1"}]}
            for body in (dict(ASK, stream=True), dict(ASK, tools=[]), dict(ASK, messages=[]), {"messages": ASK["messages"], "tools": TOOLS}, "not json", "[]",
                         dict(ASK, messages=[{"role": "user", "content": json.dumps({"session_epoch": 1})}]), dict(ASK, tools=[{"function": {"parameters": {"properties": {"forecast_issue": {}}}}}]),
                         dict(ASK, messages=ASK["messages"] + [asked]), dict(ASK, messages=ASK["messages"] + [asked, {"role": "tool", "tool_call_id": "other"}])):
                self.assertEqual(send(kit, body)[0], 400, str(body)[:60])
            self.assertEqual(send(kit, ASK)[0], 200)                 # the refused ones did not use up the exchange
            self.assertEqual(send(kit, ASK)[0], 400)                 # the second exchange wants the tool results

    def test_keys(self):
        with fake_endpoint.Kit("normal") as kit:
            self.assertEqual([send(kit, ASK, k)[0] for k in ("fallback", "something-else")], [401, 401])
            self.assertEqual([e["key"] for e in kit.log()], ["fallback", "unknown"])
        with fake_endpoint.Kit("bad-key") as kit:                    # this provider repeats the key; run() proves the client does not
            self.assertIn(fake_endpoint.KEYS["primary"], json.dumps(send(kit, ASK)[2]))

    def test_certificate_is_checked(self):
        with fake_endpoint.Kit("normal") as kit, self.assertRaisesRegex(run_case.Failed, "certificate"):
            run_case.post(kit.settings()["ADVISOR_ENDPOINT"], fake_endpoint.KEYS["primary"], ASK, None, time.monotonic() + 5)
        self.assertEqual(kit.log(), [])
        with self.assertRaisesRegex(run_case.Failed, "not_https"):
            run_case.post("http://127.0.0.1:1/v1", "k", ASK, None, time.monotonic() + 5)

    def test_the_kit_notices_a_careless_client(self):
        """A client that follows the redirect with its key, repeats a request, or passes provider text on."""
        good = run_case.post

        def follows(endpoint, key, body, cert, until):
            try:
                return good(endpoint, key, body, cert, until)
            except run_case.Failed as e:
                if str(e) == "redirect":
                    send(kit_of["now"], body, "primary", kit_of["now"].other.url + "/chat/completions")
                raise

        def repeats(endpoint, key, body, cert, until):
            try:
                return good(endpoint, key, body, cert, until)
            except run_case.Failed as e:
                if str(e) == "rate_limited":
                    try:
                        good(endpoint, key, body, cert, until)
                    except run_case.Failed:
                        pass
                raise

        def leaks(endpoint, key, body, cert, until):
            try:
                return good(endpoint, key, body, cert, until)
            except run_case.Failed as e:
                raise run_case.Failed("%s for %s" % (e, key)) from None

        kit_of, enter = {}, fake_endpoint.Kit.__enter__

        def remember(kit):
            kit_of["now"] = kit
            return enter(kit)

        try:
            fake_endpoint.Kit.__enter__ = remember
            for case, client, text in (("redirect", follows, "a key went to a host"), ("rate-limited", repeats, "requests were"), ("bad-key", leaks, "a key is in the result")):
                run_case.post = client
                self.assertTrue(any(text in p for p in run_case.run(case)[0]), case)
        finally:
            run_case.post, fake_endpoint.Kit.__enter__ = good, enter

    def test_serve_mode(self):
        p = subprocess.Popen([sys.executable, str(pathlib.Path(__file__).parent / "fake_endpoint.py"), "normal"], stdout=subprocess.PIPE, text=True)
        try:
            lines = [p.stdout.readline().strip() for _ in range(10)]
            self.assertIn("The case plays once", lines[-1])
            settings = dict(x.split("=", 1) for x in lines if x.startswith("ADVISOR_"))
            self.assertEqual(len(settings), 6)
            cert = next(x for x in lines if x.startswith("Certificate")).split(": ", 1)[1]
            got = run_case.answer(settings, "Why is SND 214 red?", cert, 0.5)
            self.assertEqual((got["outcome"], got["model"]), ("answer", "fake-granite-primary"))
        finally:
            p.send_signal(signal.SIGINT)
            try:
                rest = p.communicate(timeout=10)[0]
            finally:
                p.kill()
        self.assertEqual(rest.count('"status": 200'), 2)
        self.assertNotIn(fake_endpoint.KEYS["primary"], rest)
        self.assertFalse(os.path.exists(cert))


if __name__ == "__main__":
    unittest.main()
