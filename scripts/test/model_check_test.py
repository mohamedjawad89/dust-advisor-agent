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
TOOL = "flight_risk_score"
ANSWER = "SND 214 is {{e5}}, with a score of {{e4}}."
MARK = "reply-text-that-must-not-show"
# In one place: a traceback shows the lines of a test, and model-check-test.sh withholds all output that holds a key.
FROM_ENVIRONMENT, OTHER_KEY = (fake_endpoint.KEY_START + n for n in ("from-the-environment", "x"))


# The kit answers chat requests only. The check also asks for the model list: serve it here, with the same key rules.
# It also plays the requests that look closer after a missing call, which the kit does not know: spec["search"] holds the replies, in order,
# from the first request with a tool_choice or without tools.
def listing(provider_receive, gateway_receive):
    def provider(self, path, header, raw):
        body = json.loads(raw) if raw else {}
        if path == "/v1/chat/completions" and self.spec.get("search") and self.key_seen(header) in (self.own, "shared") and (
                "tool_choice" in body or "tools" not in body or 0 < len(self.spec.get("sent", [])) < len(self.spec["search"])):
            sent = self.spec.setdefault("sent", [])
            sent.append(body)
            self.arrived.append({"provider": self.name, "route": "search", "key": self.key_seen(header), "status": 200})
            return self.spec["search"][len(sent) - 1]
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
        self.assertIn("second model (name not shown: not in the model list)\n  offered: no (model list: HTTP 200)", out)
        self.assertEqual(1, out.count("result: fail"))

    def test_a_refused_key_shows_the_status_only(self):
        rc, out, _ = self.run_check(case([], good(MODELS["fallback"]), shared=False, primary_extra={"refuses_key": True}))
        self.assertEqual(1, rc)
        self.assertIn("offered: unknown (model list: HTTP 401)", out)
        self.assertIn("tool call: no, arguments as the contract: no, usage: no, HTTP 401", out)
        self.assertEqual(1, out.count("result: pass"), "the second model is still checked")

    def test_no_tool_call(self):
        """Over HTTPS, from the shell: what was seen, in fixed words, and nothing of the reply."""
        tagged = MARK + ' <tool_call>\n{"name": "flight_risk_score", "arguments": {"flight": "SND 214"}}\n</tool_call>'
        rc, out, log = self.run_check(case([answer(MODELS["primary"], tagged)], primary_extra={"search": [answer(MODELS["primary"], MARK), call(MODELS["primary"]), answer(MODELS["primary"])]}))
        self.assertEqual(1, rc)
        self.assertIn("tool call: no", out)
        self.assertIn("  no call: finish_reason stop, text: yes, other tool called: no\n"
                      "  tool-like text: in tags, arguments as the contract: yes, tool-like content in another field: no, prompt tokens: 900\n"
                      "  tool_choice required: call no, arguments as the contract: no, tool-like text: no, HTTP 200, ", out)
        self.assertIn("  tool_choice by name: call yes, arguments as the contract: yes, tool-like text: no, HTTP 200, ", out)
        self.assertIn("  after the call by name, answer with references only: yes, usage: yes, HTTP 200, ", out)
        self.assertIn("result: fail", out)
        self.assertEqual(5, len(log), "at most six requests")

    def test_arguments_the_contract_does_not_allow(self):
        m = MODELS["primary"]
        rc, out, log = self.run_check(case([call(m, '{"flight": 214}'), call(m, id_="call_2"), answer(m)], primary_extra={"search": [call(m)]}))
        self.assertEqual(1, rc)
        self.assertIn("tool call: yes, arguments as the contract: no", out)
        self.assertIn("  wrong call: flight_risk_score: wrong type in field flight, flight number in it: yes\n"
                      "  after the error went back: call yes, arguments as the contract: yes, tool-like text: no, HTTP 200, ", out)
        self.assertIn("  tool_choice by name: call yes, arguments as the contract: yes,", out)
        self.assertIn("  after the corrected call, answer with references only: yes,", out)
        self.assertIn("result: fail", out)
        self.assertEqual(5, len(log))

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
        self.assertEqual(4, len(log), "at most four requests when the model does it by itself")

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
                                                          **provider("PROVIDER_FALLBACK_", endpoint="https://other.example.test/v1", model="n")))
        self.assertEqual((2, []), (rc, log))
        self.assertIn("belong together", out)

    def test_the_example_file_is_not_filled_in(self):
        example = (ROOT / "install.env.example").read_text()
        settings = dict(l.split("=", 1) for l in example.splitlines() if l and not l.startswith("#"))
        rc, out, log = self.run_check(case([]), settings=settings)
        self.assertEqual((2, []), (rc, log))
        self.assertIn("PROVIDER_ENDPOINT and PROVIDER_KEY are not filled in", out)
        self.assertEqual(("qwen38-27b", "qwen3-14b"), (settings["PROVIDER_MODEL"], settings["PROVIDER_FALLBACK_MODEL"]))
        for alone in ("PROVIDER_", "PROVIDER_FALLBACK_"):
            rc, out, log = self.run_check(case([]), settings=dict(settings, **dict(provider(endpoint="https://real.example.test/v1", key="k0") if "FALL" in alone else {}, **provider(alone, key="the-key"))))
            self.assertEqual((2, []), (rc, log), "a key alone goes nowhere: the example has no address")
            self.assertIn(alone + "KEY and", out)
        real = "https://real.example.test/v1"
        settings.update(provider(endpoint=real, key="the-key"))
        self.assertEqual(["first"], [x[0] for x in module().models(settings)], "a copy with only the first key has one model")
        for half in (provider(endpoint=real), dict(provider(endpoint=real, key="the-key"), **provider("PROVIDER_FALLBACK_", endpoint=real))):
            m = module()
            with self.assertRaisesRegex(m.Stop, "belong together"):
                m.models(dict(provider(model="m"), **dict(provider("PROVIDER_FALLBACK_", model="n"), **half)))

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
                    rc, out, _ = self.run_check(case([{"status": status, "body": body}], good(MODELS["fallback"]), shared=False,
                                                     primary_extra={"search": [{"status": status, "body": body}] * 2} if status == 500 else {}))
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
            self.assertTrue(m.one("first", "https://model.example.test/v1", "k", "m", m.fixtures(), {"model.example.test"})[0])
        self.assertEqual(3, len(sent))
        for body in sent[1:]:
            system, user = body["messages"][:2]
            self.assertEqual(("system", "user", QUESTION), (system["role"], user["role"], user["content"]))
            for words in ("write only its reference in double braces, such as {{e12}}", "Never write a number, a time or a unit yourself", "call the tool flight_risk_score"):
                self.assertIn(words, system["content"])

    def search(self, *replies):
        """The printed lines and the request bodies for these replies to the questions. The model list always holds the model."""
        m, sent, left = module(), [], list(replies)

        def request(method, url, key, body=None):
            if body is None:
                return 200, {"data": [{"id": "m"}]}, 0.1
            sent.append(json.loads(json.dumps(body)))
            r = left.pop(0) if left else {"status": 503}                    # nothing more was planned: the service is gone
            return r["status"], r.get("body"), 0.1
        with mock.patch.object(m, "request", request):
            passed, lines = m.one("first", "https://model.example.test/v1", "k", "m", m.fixtures(), {"model.example.test"})
        self.assertFalse(passed)
        self.assertEqual([], left)
        self.assertLessEqual(len(sent), 5, "with the model list at most six requests")
        out = "\n".join(lines)
        self.assertNotIn(MARK, out)
        return out, sent

    def test_a_call_in_the_text(self):
        good_call = '{"name": "flight_risk_score", "arguments": {"flight": "SND 214"}}'
        for text, word, usable in (
                ("<|tool_call|>[%s]" % good_call, "in tags", "yes"), ("<tool_call>%s</tool_call>" % good_call, "in tags", "yes"), ("<tool_call>" + MARK, "in tags", "no"),
                ("[%s]" % good_call, "as JSON", "yes"), ("```json\n%s\n```" % good_call, "as JSON", "yes"), ("{ " + MARK + " " + good_call, "as JSON", "yes"),
                ('{"type": "function", "function": {"name": "flight_risk_score", "arguments": "{\\"flight\\": \\"SND 214\\"}"}}', "as JSON", "yes"),
                ('{"name": "flight_risk_score", "parameters": {"flight": "SND 214"}}', "as JSON", "yes"), ('{"name": "flight_risk_score", "arguments": {"flight": 214}}', "as JSON", "no"),
                ('{"name": "flight_risk_score"}', "as JSON", "no"), ('flight_risk_score(flight="SND 214")', "as code", "no"), ("I would use flight_risk_score. " + MARK, "tool name only", "no"),
                ('{"name": "%s", "arguments": {}}' % MARK, "no", "no"), (MARK, "no", "no"), ("[" * 30000, "no", "no"), ("", "no", "no"), (None, "no", "no")):
            with self.subTest(text=(text or "")[:80]):
                out, _ = self.search(answer("m", text), call("m"))
                self.assertIn("  tool-like text: %s, arguments as the contract: %s, tool-like content in another field: no," % (word, usable), out)
                self.assertIn("text: %s," % ("yes" if text else "no"), out)

    def test_the_other_words_about_a_reply_without_a_call(self):
        def first(message=None, prompt=960, **choice):
            r = reply("m", dict({"content": MARK}, **(message or {})))
            r["body"]["choices"][0].update(choice)
            r["body"]["usage"] = {"prompt_tokens": prompt, "total_tokens": 1000}
            return r
        for r, words in ((first(finish_reason="length"), "finish_reason length"), (first(finish_reason=MARK), "finish_reason other"), (first(finish_reason=[MARK]), "finish_reason other"),
                         (first(finish_reason=None), "finish_reason none"), (first({"function_call": {"name": MARK}}), "another field: function_call"),
                         (first({"reasoning_content": '<tool_call>' + MARK}), "another field: reasoning"), (first({"reasoning_content": MARK}), "another field: no"),
                         (first(prompt=230), "prompt tokens: 230\n"), (first(prompt=1300), "prompt tokens: 1300\n"),
                         (first(prompt=0), "prompt tokens: not given\n"), (first(prompt=True), "prompt tokens: not given\n"), (first(prompt=MARK), "prompt tokens: not given\n")):
            with self.subTest(words):
                out = self.search(r, call("m"))[0]
                self.assertIn(words, out)
                self.no_cause(out)

    def no_cause(self, out):
        """The lines say what was seen. None of them names a cause as a fact."""
        self.assertIn("  these are observations; the cause is not confirmed\n", out)
        for verdict in ("parser", "vLLM", "refused", "in the prompt", "never reached", "because"):
            self.assertNotIn(verdict, out)

    def test_a_quoted_example_is_not_called_a_tool_call(self):
        quote = 'A call would look like this: "<tool_call>{"name": "flight_risk_score", "arguments": {"flight": "SND 214"}}</tool_call>". I did not make one.'
        out, _ = self.search(answer("m", quote), call("m"))
        self.assertIn("  tool call: no,", out)
        self.assertIn("  tool-like text: in tags, arguments as the contract: yes,", out)
        self.no_cause(out)

    def test_a_passing_failure_is_not_blamed_on_the_tools(self):
        out, _ = self.search({"status": 500}, answer("m", MARK), call("m"))
        self.assertIn("  retry without the tools: answered: yes, HTTP 200, ", out)
        self.assertIn("  tool_choice required: call yes, arguments as the contract: yes, tool-like text: no, HTTP 200, ", out)
        self.no_cause(out)

    def test_what_is_wrong_in_a_call(self):
        name = "flight_risk_score: "
        for given, tool, words in (
                ('{"flight": "SND214"}', None, "value outside the contract in field flight, flight number in it: yes"), ('{"flight": "%s"}' % MARK, None, "value outside the contract in field flight, flight number in it: no"),
                ('{"flight": 214}', None, "wrong type in field flight, flight number in it: yes"), ('{"flight": {"flight": "SND 214"}}', None, "wrong type in field flight, flight number in it: yes"),
                ('{"flight": null}', None, "wrong type in field flight, flight number in it: no"), ('{"flight": "SND 1214"}', None, "value outside the contract in field flight, flight number in it: no"), ('{"flight": 2140}', None, "wrong type in field flight, flight number in it: no"), ("{}", None, "missing field flight"), ('{"flight": "SND 214", "%s": 1}' % MARK, None, "unknown field"),
                (MARK, None, "arguments are not JSON"), ("", None, "arguments are not JSON"), ('"SND 214"', None, "arguments are not an object"), ("[" * 30000, None, "arguments are not JSON"),
                ('{"airport": "%s"}' % MARK, "get_airport_report", "value outside the contract in field airport"), ('{"airport": 7}', "get_airport_report", "wrong type in field airport"),
                ('{"airports": ["RUH", "RUH"]}', "visibility_forecast", "value outside the contract in field airports"), ('{"airports": "RUH"}', "visibility_forecast", "wrong type in field airports")):
            with self.subTest(given=given[:60]):
                out, _ = self.search(call("m", given, tool or TOOL), answer("m", MARK), answer("m", MARK))
                self.assertIn("  wrong call: %s: %s\n" % (tool or TOOL, words), out)
                self.no_cause(out)
        out, _ = self.search(call("m", '{"%s": 1}' % MARK), answer("m", MARK), answer("m", MARK))
        self.assertIn(name + "missing field flight\n  wrong call: " + name + "unknown field\n", out)

    def test_wrong_arguments_go_back_once_and_the_tool_is_named(self):
        bad, named = call("m", '{"flight": "SND214"}'), {"type": "function", "function": {"name": TOOL}}
        out, sent = self.search(bad, call("m", id_="call_2"), call("m", id_="call_3"), answer("m"))
        self.assertEqual([None, None, named, None], [b.get("tool_choice") for b in sent])
        back = sent[1]["messages"]
        self.assertEqual(["system", "user", "assistant", "tool"], [x["role"] for x in back])
        self.assertEqual("the argument flight has a value that is not allowed. See the description of the tool", json.loads(back[3]["content"])["error"])
        self.assertEqual(sent[0]["messages"], sent[2]["messages"], "by name: the first question again")
        self.assertEqual(["system", "user", "assistant", "tool", "assistant", "tool"], [x["role"] for x in sent[3]["messages"]], "the answer goes on from the corrected call")
        self.assertIn("evidence", json.loads(sent[3]["messages"][-1]["content"]))
        self.assertIn("  after the corrected call, answer with references only: yes,", out)
        self.no_cause(out)
        # the correction does not help, the name does
        out, sent = self.search(bad, bad, call("m"), answer("m", MARK + " 0.71"))
        self.assertEqual(["system", "user", "assistant", "tool"], [x["role"] for x in sent[3]["messages"]])
        self.assertIn("  after the error went back: call yes, arguments as the contract: no,", out)
        self.assertIn("  after the call by name, answer with references only: no,", out)
        self.assertIn("  answer fails on: no reference\n", out)
        # nothing helps: no answer is asked for
        out, sent = self.search(bad, bad, bad)
        self.assertEqual(3, len(sent))
        self.assertNotIn("answer with references", out)
        # the longest way: six requests with the model list
        more = call("m", '{"flight": "SND 214"}', "connection_check", "call_9")
        out, sent = self.search(bad, bad, call("m"), more, answer("m"))
        self.assertEqual(5, len(sent))
        self.assertIn("  after the call by name, answer with references only: yes,", out)

    def test_a_good_call_beside_a_wrong_one(self):
        both = call("m")
        both["body"]["choices"][0]["message"]["tool_calls"] += call("m", "{}", "connection_check", "call_2")["body"]["choices"][0]["message"]["tool_calls"]
        out, sent = self.search(both, call("m", id_="call_3"), call("m"), answer("m"))
        self.assertIn("  tool call: yes, arguments as the contract: yes,", out)
        self.assertIn("  wrong call: connection_check: missing field flight\n", out)
        self.assertEqual(["not run, because another call was wrong", "the argument flight is missing"], [json.loads(x["content"])["error"] for x in sent[1]["messages"][3:]])

    def test_the_words_sent_back_are_those_of_the_advisor(self):
        java = (ROOT / "apps/advisor/src/main/java/dust/advisor/ToolCall.java").read_text()
        for words in ("there is no such tool", "the arguments are not valid JSON", "the arguments must be a JSON object", "this tool takes no other arguments than: ", '"the argument "', " is missing",
                      " has a value that is not allowed. See the description of the tool"):
            self.assertIn(words, java)
        m = module()
        told = [m.told(x) for x in ("a tool that is not in the contract", TOOL + ": arguments are not JSON", TOOL + ": arguments are not an object", TOOL + ": unknown field", TOOL + ": missing field flight",
                                    TOOL + ": wrong type in field flight, flight number in it: yes")]
        self.assertEqual(["there is no such tool", "the arguments are not valid JSON", "the arguments must be a JSON object", "this tool takes no other arguments than: flight", "the argument flight is missing",
                          "the argument flight has a value that is not allowed. See the description of the tool"], told)

    def test_why_an_answer_is_not_accepted(self):
        m = module()
        for text, why in ((None, "no text"), (" ", "no text"), ("SND 214 is red.", "no reference"), ("It is {{e9}}.", "a reference that is not there"), ("It is {{e1}}, 0.71.", "a number of its own"), ("SND 214 is {{e1}}.", None)):
            self.assertEqual(why, m.not_accepted(text, {"e1": 1}))

    def test_the_models_on_offer(self):
        m = module()
        two = dict(provider(endpoint="https://model.example.test/v1", key="the-key", model="m"), **provider("PROVIDER_FALLBACK_", endpoint="https://second.example.test/v1", key="Other-Word", model="n"))
        hidden_ones = m.secrets(two)
        self.assertEqual({"the-key", "other-word", "model.example.test", "second.example.test"}, hidden_ones)
        show = lambda ids: m.on_offer({"data": [{"id": i} for i in ids]}, hidden_ones)
        self.assertEqual("a-model, org/b:1", show(["org/b:1", "a-model"]))
        hidden = [MARK + " with words", "x-the-key-x", "x-Other-Word", "second.example.test/v1",  "Model.Example.Test/a", "http://a", "a" * 101, "a\n", 7, None, [MARK]]
        self.assertEqual("a (and %d not shown)" % len(hidden), show(["a"] + hidden))
        self.assertEqual("none", show([]))
        self.assertTrue(show(["m%03d" % i for i in range(80)]).endswith("m059 (and 20 not shown)"))
        for odd in (None, [], {}, {"data": 7}, {"data": [MARK]}):
            self.assertEqual("unknown", m.on_offer(odd, {"k"}))

    def test_neither_key_nor_address_is_shown_as_a_model(self):
        keys, hosts = ("first-secret", "second-secret"), ("one.example.test", "two.example.test")
        both = lambda a, b: dict(provider(endpoint="https://%s/v1" % hosts[0], key=keys[0], model=a), **provider("PROVIDER_FALLBACK_", endpoint="https://%s/v1" % hosts[1], key=keys[1], model=b))

        def run(s, listed):
            m, asked, printed = module(), [], []

            def request(method, url, key, body=None):
                asked.append(url)
                return (200, {"data": [{"id": i} for i in listed]}, 0.1) if method == "GET" else (503, None, 0.1)
            with mock.patch.multiple(m, settings=lambda: s, request=request), mock.patch("builtins.print", lambda *a, **k: printed.append(" ".join(map(str, a)))):
                rc = m.main()
            out = "\n".join(printed)
            for x in keys + hosts:
                self.assertNotIn(x, out.lower())
            return rc, out, asked
        rc, out, asked = run(both("a", "b"), ["a", "b", *keys, *(h + "/x" for h in hosts), keys[1].upper()])   # in the lists of both services
        self.assertEqual((1, 2, 4), (rc, out.count("models on offer: a, b (and 5 not shown)"), len(asked)))
        for bad in (*keys, *hosts, "x/" + keys[1].upper(), "https://elsewhere.example.test/v1"):                 # copied into a model setting
            for s in (both(bad, "b"), both("a", bad)):
                rc, out, asked = run(s, [bad])
                self.assertEqual((2, []), (rc, asked))
                self.assertNotIn(bad, out)
        s = both("a", "b")
        s.update(provider(key="a", model=keys[0]))                                                       # in each other's place
        self.assertIn("first model (name not shown: not in the model list)", run(s, ["x"])[1])

    def test_a_call_to_another_tool_with_wrong_arguments(self):
        for wrong in (call("m", "{}", "connection_check"), call("m", "{}", MARK)):
            out, sent = self.search(wrong, call("m"))
            self.assertIn("other tool called: yes", out)
            self.assertEqual([None, "required", None], [b.get("tool_choice") for b in sent])
            self.assertIn("  wrong call: connection_check: missing field flight\n" if "connection_check" in json.dumps(wrong) else "  wrong call: a tool that is not in the contract\n", out)

    def test_what_is_asked_to_find_the_reason(self):
        named = {"type": "function", "function": {"name": "flight_risk_score"}}
        no = {"status": 400, "body": {"error": {"message": MARK}}}
        out, sent = self.search(answer("m", MARK), call("m"))
        self.assertEqual([None, "required", None], [b.get("tool_choice") for b in sent])
        self.assertIn("tool_choice required: call yes", out)
        out, sent = self.search(answer("m", MARK), no, no)
        self.assertEqual([None, "required", named], [b.get("tool_choice") for b in sent])
        self.assertEqual(2, out.count("call no, arguments as the contract: no, tool-like text: no, HTTP 400"))
        self.assertTrue(all(b["messages"] == sent[0]["messages"] and b["tools"] == sent[0]["tools"] for b in sent), "the same question")
        for without, word in ((answer("m", MARK), "yes"), (no, "no"), ({"status": 503}, "no"), ({"status": 200, "body": []}, "no")):
            for forced, call_word in ((call("m"), "yes"), (no, "no")):
                out, sent = self.search(no, without, forced)
                self.assertIn("  retry without the tools: answered: %s, HTTP %d, " % (word, without["status"]), out)
                self.assertIn("tool_choice required: call %s" % call_word, out)
                self.assertEqual([True, False, True], ["tools" in b for b in sent[:3]])
                self.assertEqual([None, None, "required"], [b.get("tool_choice") for b in sent[:3]])
                self.assertEqual(4 if call_word == "yes" else 3, len(sent))
        for status in (401, 403, 404, 429, 503, "timeout"):
            self.assertEqual(1, len(self.search({"status": status})[1]), "no search when the reason is another one")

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
