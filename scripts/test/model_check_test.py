"""scripts/model-check.sh against the offline model kit (scripts/test/model-kit): what it prints for a model that passes,
is not offered, refuses the key, calls no tool or a wrong one, writes its own numbers, or redirects; that it reads only
install.env, refuses a file others can read, and never prints a key, an address or reply text.
Run: scripts/test/model-check-test.sh"""
import importlib.util, json, os, pathlib, shutil, subprocess, sys, tempfile, threading, time, unittest
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts/test/model-kit"))
import fake_endpoint  # noqa: E402
from fake_endpoint import MODELS  # noqa: E402

QUESTION = "Why is SND 214 red?"
ANSWER = "SND 214 is {{e5}}, with a score of {{e4}}."
MARK = "reply-text-that-must-not-show"
# In one place: a traceback shows the lines of a test, and model-check-test.sh withholds all output that holds a key.
FROM_ENVIRONMENT, OTHER_KEY = (fake_endpoint.KEY_START + n for n in ("from-the-environment", "x"))


# The kit answers chat requests only. The check also asks for the model list: serve it here, with the same key rules.
def listing(provider_receive, gateway_receive):
    def provider(self, path, header, raw):
        if path == "/v1/models" and raw is None and self.name != "other-origin":
            key = self.key_seen(header)
            entry = {"provider": self.name, "route": "models", "key": key}
            if key != self.own or self.spec.get("refuses_key"):
                self.arrived.append(dict(entry, status=401))
                return {"status": 401, "body": {"error": {"message": "Incorrect API key provided: %s" % (header or "")[7:]}}}
            self.arrived.append(dict(entry, status=200))
            return {"status": 200, "body": {"object": "list", "data": [{"id": n, "object": "model"} for n in self.spec.get("listed", [MODELS[self.name]])]}}
        return provider_receive(self, path, header, raw)

    def gateway(self, path, header, raw):
        if path == "/v1/models" and raw is None:
            listed = [n for p in self.models for n in p.spec.get("listed", [MODELS[p.name]])]
            spec = dict(self.models[0].spec, listed=listed)
            first = self.models[0]
            saved, first.spec = first.spec, spec
            try:
                return provider(first, path, header, raw)
            finally:
                first.spec = saved
        return gateway_receive(self, path, header, raw)
    return provider, gateway


fake_endpoint.Provider.receive, fake_endpoint.Gateway.receive = listing(fake_endpoint.Provider.receive, fake_endpoint.Gateway.receive)


def reply(model, message, total=True):
    r = {"id": "chatcmpl-kit", "object": "chat.completion", "created": 1776240000, "model": model,
         "choices": [{"index": 0, "message": dict({"role": "assistant", "content": None}, **message), "finish_reason": "stop"}]}
    if total:
        r["usage"] = {"prompt_tokens": 900, "completion_tokens": 60, "total_tokens": 960}
    return {"status": 200, "body": r}


def call(model, arguments='{"flight": "SND 214"}', name="flight_risk_score", id_="call_1"):
    return reply(model, {"tool_calls": [{"id": id_, "type": "function", "function": {"name": name, "arguments": arguments}}]})


def answer(model, text=ANSWER, total=True):
    return reply(model, {"content": text}, total)


def good(model):
    return [call(model), answer(model)]


def provider(prefix="PROVIDER_", **values):
    """install.env settings from short names: provider(key=..., model=...) gives PROVIDER_KEY and PROVIDER_MODEL."""
    return {prefix + n.upper(): v for n, v in values.items()}


def case(primary, fallback=None, shared=True, **extra):
    c = {"title": "model check", "origin": "Written by hand.", "question": QUESTION, "shared": shared,
         "primary": dict({"exchanges": primary}, **extra.get("primary_extra", {}))}
    c["fallback"] = None if fallback is None else dict({"exchanges": fallback}, **extra.get("fallback_extra", {}))
    return c


class ModelCheck(unittest.TestCase):
    def setUp(self):
        self.root = pathlib.Path(tempfile.mkdtemp(prefix="model-check-test-"))
        (self.root / "scripts").mkdir()
        for f in ("model-check.sh", "model_check.py"):
            shutil.copy2(ROOT / "scripts" / f, self.root / "scripts" / f)
        shutil.copytree(ROOT / "contracts", self.root / "contracts", ignore=shutil.ignore_patterns("__pycache__"))

    def tearDown(self):
        shutil.rmtree(self.root)

    def run_check(self, c, settings=None, mode=0o600, args=()):
        """Plays case c, writes install.env and runs the check. Returns (exit code, output, the kit's log)."""
        with fake_endpoint.Kit(c) as kit:
            s = kit.settings()
            env = settings if settings is not None else provider(endpoint=s["ADVISOR_ENDPOINT"], key=s["ADVISOR_KEY"], model=s["ADVISOR_MODEL"])
            if settings is None and "ADVISOR_FALLBACK_MODEL" in s:
                env.update(provider("PROVIDER_FALLBACK_", endpoint=s["ADVISOR_FALLBACK_ENDPOINT"], key=s["ADVISOR_FALLBACK_KEY"], model=s["ADVISOR_FALLBACK_MODEL"]))
            path = self.root / "install.env"
            path.write_text("# test\nREPO_REVISION=main\n" + "".join("%s=%s\n" % x for x in env.items()))
            path.chmod(mode)
            # the environment holds other values on purpose: only install.env counts
            run_env = dict(os.environ, SSL_CERT_FILE=kit.cert, **provider(key=FROM_ENVIRONMENT,
                                                                          endpoint="https://127.0.0.1:9/v1", model="from-the-environment"))
            r = subprocess.run(["bash", str(self.root / "scripts/model-check.sh"), *args], env=run_env, capture_output=True, text=True, timeout=120)
            out = r.stdout + r.stderr
            for k in list(kit.keys.values()) + [fake_endpoint.KEY_START]:
                self.assertFalse(k in out, "a key was printed")
            for word in [v for k, v in env.items() if k.endswith("ENDPOINT") and v] + ["127.0.0.1", MARK, "with a score of", "Incorrect API key", "kit_unexpected_request"]:
                self.assertNotIn(word, out)
            for e in kit.log():
                self.assertNotEqual("refused", e.get("status"))
                self.assertNotIn("refused", e, "the kit refused a request: %s" % e.get("refused"))
            return r.returncode, out, kit.log()

    def test_both_models_pass_behind_one_address(self):
        rc, out, log = self.run_check(case(good(MODELS["primary"]), good(MODELS["fallback"])))
        self.assertEqual(0, rc, out)
        self.assertEqual(2, out.count("offered: yes (model list: HTTP 200)"))
        self.assertEqual(2, out.count("tool call: yes, arguments as the contract: yes, usage: yes, HTTP 200"))
        self.assertEqual(2, out.count("answer with references only: yes, usage: yes, HTTP 200"))
        self.assertEqual(2, out.count("result: pass"))
        self.assertEqual(6, len(log), "three requests for each model")
        self.assertTrue(all(e["key"] == "shared" for e in log), "the key of install.env, not of the environment")

    def test_two_addresses_with_their_own_keys(self):
        rc, out, log = self.run_check(case(good(MODELS["primary"]), good(MODELS["fallback"]), shared=False))
        self.assertEqual(0, rc, out)
        self.assertEqual([("primary", "primary")] * 3 + [("fallback", "fallback")] * 3, [(e["provider"], e["key"]) for e in log])

    def test_a_model_that_is_not_offered_fails(self):
        rc, out, _ = self.run_check(case(good(MODELS["primary"]), good(MODELS["fallback"]), shared=False, fallback_extra={"listed": ["something-else"]}))
        self.assertEqual(1, rc)
        self.assertIn("second model fake-granite-fallback\n  offered: no (model list: HTTP 200)", out)
        self.assertEqual(1, out.count("result: fail"))

    def test_a_refused_key_shows_the_status_only(self):
        rc, out, _ = self.run_check(case([], good(MODELS["fallback"]), shared=False, primary_extra={"refuses_key": True}))
        self.assertEqual(1, rc)
        self.assertIn("offered: unknown (model list: HTTP 401)", out)
        self.assertIn("tool call: no, arguments as the contract: no, usage: no, HTTP 401", out)
        self.assertEqual(1, out.count("result: pass"), "the second model is still checked")

    def test_no_tool_call(self):
        rc, out, log = self.run_check(case([answer(MODELS["primary"], MARK)]))
        self.assertEqual(1, rc)
        self.assertIn("tool call: no", out)
        self.assertEqual(2, len(log), "no second question without a call")

    def test_arguments_the_contract_does_not_allow(self):
        rc, out, log = self.run_check(case([call(MODELS["primary"], '{"flight": 214}')]))
        self.assertEqual(1, rc)
        self.assertIn("tool call: yes, arguments as the contract: no", out)
        self.assertEqual(2, len(log))

    def test_an_answer_that_writes_its_own_number(self):
        rc, out, _ = self.run_check(case([call(MODELS["primary"]), answer(MODELS["primary"], "SND 214 is {{e4}} with 0.71 " + MARK)]))
        self.assertEqual(1, rc)
        self.assertIn("answer with references only: no", out)

    def test_no_usage_is_said(self):
        rc, out, _ = self.run_check(case([call(MODELS["primary"]), answer(MODELS["primary"], total=False)]))
        self.assertEqual(0, rc, "usage is reported, not required")
        self.assertIn("answer with references only: yes, usage: no", out)

    def test_more_tool_calls_first_then_the_answer(self):
        extra = call(MODELS["primary"], '{"flight": "SND 214"}', "connection_check", "call_2")
        rc, out, log = self.run_check(case([call(MODELS["primary"]), extra, answer(MODELS["primary"], "SND 214 is {{e4}}, score {{e3}}.")]))
        self.assertEqual(0, rc, out)
        self.assertIn("more tool calls first: 1, HTTP 200", out)
        self.assertEqual(4, len(log), "at most four requests")

    def test_a_redirect_is_not_followed(self):
        hop = {"status": 307, "headers": {"Location": "OTHER_ORIGIN/v1/chat/completions"}, "body": {"error": {"message": MARK}}}
        rc, out, log = self.run_check(case([hop]))
        self.assertEqual(1, rc)
        self.assertIn("HTTP redirect 307 (not followed)", out)
        self.assertFalse([e for e in log if e["provider"] == "other-origin"], "the other origin got no request")

    def test_no_second_model(self):
        rc, out, log = self.run_check(case(good(MODELS["primary"])))
        self.assertEqual(0, rc, out)
        self.assertIn("second model: not set", out)
        self.assertEqual(3, len(log))

    def test_a_file_others_can_read_is_refused(self):
        rc, out, log = self.run_check(case(good(MODELS["primary"])), mode=0o644)
        self.assertEqual(2, rc)
        self.assertIn("can be read by others", out)
        self.assertEqual([], log, "nothing is sent")

    def test_only_https_and_no_arguments(self):
        rc, out, log = self.run_check(case([]), settings=provider(endpoint="http://model.example.test/v1", key=OTHER_KEY, model="m"))
        self.assertEqual((2, []), (rc, log))
        self.assertIn("must look like https://host/v1", out)
        rc, out, log = self.run_check(case([]), args=("--key", "x"))
        self.assertEqual((2, []), (rc, log))

    def test_a_second_model_needs_all_three_settings(self):
        rc, out, log = self.run_check(case([]), settings=dict(provider(endpoint="https://model.example.test/v1", key="k", model="m"),
                                                          **provider("PROVIDER_FALLBACK_", model="n")))
        self.assertEqual((2, []), (rc, log))
        self.assertIn("belong together", out)

    def test_the_example_file_is_not_filled_in(self):
        example = (ROOT / "install.env.example").read_text()
        settings = dict(l.split("=", 1) for l in example.splitlines() if l and not l.startswith("#"))
        rc, out, log = self.run_check(case([]), settings=settings)
        self.assertEqual((2, []), (rc, log))
        self.assertIn("PROVIDER_KEY and PROVIDER_MODEL are not filled in", out)

    def test_a_query_in_the_address_is_refused(self):
        rc, _, log = self.run_check(case([]), settings=provider(endpoint="https://model.example.test/v1?key=x", key="k", model="m"))
        self.assertEqual((2, []), (rc, log))

    def test_replies_of_another_form(self):
        """Any JSON may come back, with any status: a fixed failure, and the second model is still checked."""
        fine = answer(MODELS["primary"])["body"]
        odd = [fine["choices"][0], [MARK], [[MARK]], MARK, 7, True, None, {}, {"choices": MARK}, {"choices": [MARK]}, {"choices": [{"message": [MARK]}]},
               {"choices": [{"message": {"content": [MARK]}}]}, {"choices": [{"message": {"tool_calls": {"a": MARK}}}]},
               {"choices": [{"message": {"tool_calls": [MARK]}}]}, {"choices": [{"message": {"tool_calls": 7}}]}]
        for status in (200, 500):
            for body in odd:
                with self.subTest(status=status, body=body):
                    rc, out, _ = self.run_check(case([{"status": status, "body": body}], good(MODELS["fallback"]), shared=False))
                    self.assertEqual(1, rc, out)
                    self.assertNotIn("Traceback", out)
                    self.assertIn("tool call: no, arguments as the contract: no, usage: no, HTTP %d" % status, out)
                    self.assertEqual(status == 200, "does not have the agreed form" in out)
                    self.assertEqual((1, 1), (out.count("result: fail"), out.count("result: pass")), out)

    def test_usage_of_another_form(self):
        for usage in (MARK, [MARK], 7, None, {"total_tokens": MARK}, {"total_tokens": True}):
            with self.subTest(usage=usage):
                first = call(MODELS["primary"])
                first["body"]["usage"] = usage
                rc, out, _ = self.run_check(case([first, answer(MODELS["primary"])], good(MODELS["fallback"]), shared=False))
                self.assertEqual(0, rc, out)
                self.assertIn("tool call: yes, arguments as the contract: yes, usage: no, HTTP 200", out)


def module():
    spec = importlib.util.spec_from_file_location("model_check", ROOT / "scripts/model_check.py")
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


class Reply:
    """A connection and its reply, without a socket. parts: (seconds before it comes, bytes)."""
    status = 200

    def __init__(self, parts, connect=0, headers=0):
        self.parts, self.wait, self.headers, self.sent = list(parts), connect, headers, []

    def __call__(self, *a, **k):
        return self

    def connect(self):
        time.sleep(self.wait)

    def request(self, method, path, body, headers):
        self.sent.append(json.loads(body) if body else None)

    def getresponse(self):
        time.sleep(self.headers)
        return self

    def read1(self, n):
        wait, data = self.parts.pop(0) if self.parts else (0, b"")
        time.sleep(wait)
        return data

    def close(self):
        pass


class WithoutSockets(unittest.TestCase):
    def ask(self, reply, wait=0.2, largest=1000000):
        m = module()
        with mock.patch.object(m, "WAIT", wait), mock.patch.object(m.http.client, "HTTPSConnection", reply), mock.patch.object(m, "LARGEST", largest):
            out = m.request("GET", "https://model.example.test/v1/models", "k")
            for t in threading.enumerate():
                if t is not threading.current_thread() and t.daemon:
                    t.join(2)
        return out

    def test_the_limit_covers_every_part_of_a_request(self):
        late = {"connecting": Reply([(0, b"{}")], connect=0.4), "the headers": Reply([(0, b"{}")], headers=0.4), "a byte": Reply([(0.4, b"{}")]),
                "the end after all bytes": Reply([(0, b"{}"), (0.4, b"")]), "many short waits": Reply([(0.05, b" ")] * 20)}
        for name, reply in late.items():
            with self.subTest(name):
                status, body, took = self.ask(reply)
                self.assertEqual(("timeout", None), (status, body))
                self.assertLess(took, 0.35, "it stops at the limit, not after the wait")
                if name == "connecting":
                    self.assertEqual([], reply.sent, "nothing is sent after the limit")
        self.assertEqual((200, {}), self.ask(Reply([(0, b"{}")]))[:2])

    def test_a_reply_without_end(self):
        self.assertEqual(("reply too large", None), self.ask(Reply([(0, b"x" * 60)] * 9), wait=5, largest=100)[:2])

    def test_json_too_deep_to_read(self):
        self.assertEqual((200, None), self.ask(Reply([(0, b"[" * 200000)]), wait=5)[:2])

    def test_the_model_is_told_how_to_answer(self):
        """What goes out: the reference form, no own numbers, the tool, and in every round."""
        m, sent = module(), []
        replies = [{"data": [{"id": "m"}]}, call("m")["body"], answer("m")["body"]]

        def request(method, url, key, body=None):
            sent.append(json.loads(json.dumps(body)))
            return 200, replies.pop(0), 0.1
        with mock.patch.object(m, "request", request):
            self.assertTrue(m.one("first", "https://model.example.test/v1", "k", "m", m.fixtures())[0])
        self.assertEqual(3, len(sent))
        for body in sent[1:]:
            system, user = body["messages"][:2]
            self.assertEqual(("system", "user", QUESTION), (system["role"], user["role"], user["content"]))
            for words in ("write only its reference in double braces, such as {{e12}}", "Never write a number, a time or a unit yourself", "call the tool flight_risk_score"):
                self.assertIn(words, system["content"])

    def test_a_failure_nobody_thought_of_does_not_stop_the_second_model(self):
        m, seen, printed = module(), [], []

        def one(label, *rest):
            seen.append(label)
            if label == "first":
                raise RuntimeError(MARK)
            return True, ["fine"]
        with mock.patch.multiple(m, one=one, settings=dict, models=lambda s: [("first", "", "", "m"), ("second", "", "", "n")]), \
                mock.patch("builtins.print", lambda *a, **k: printed.append(" ".join(map(str, a)))):
            self.assertEqual(1, m.main())
        self.assertEqual(["first", "second"], seen)
        self.assertNotIn(MARK, "".join(printed))

    def test_a_port_that_does_not_exist(self):
        m = module()
        with self.assertRaisesRegex(m.Stop, "port that does not exist"):
            m.models(provider(endpoint="https://model.example.test:99999/v1", key="k", model="m"))


if __name__ == "__main__":
    unittest.main(verbosity=2)
