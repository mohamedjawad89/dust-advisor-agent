"""Tests of the fake model provider. Run: scripts/test/model-kit-test.sh

The classes InMemory and Deadline need no port and no openssl: they use the same provider and client code on a simulated clock.
No assertion may show a request, a reply or a result, because they can hold a key: compare labels, or use absent()."""
import concurrent.futures, contextlib, copy, io, json, os, pathlib, signal, ssl, subprocess, sys, tempfile, time, unittest
from unittest import mock

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import fake_endpoint, run_case

CASES = {"normal", "alternate", "timeout", "slow-body", "rate-limited", "bad-key", "forbidden", "redirect", "malformed-reply", "invalid-tool-call", "invalid-tool-call-twice", "both-down", "rejected-answer", "unknown-model",
         "shared-key-refused", "model-key-refused", "no-second-model", "fails-in-last-round"}
FILES = {n: fake_endpoint.load(n) for n in CASES}


def case(name, **changes):
    return dict(copy.deepcopy(FILES[name]), **changes)


def dirty(change):
    """The normal client, with the body of every request changed on its way out. change(body, provider, step) edits the body in place."""
    good, steps = run_case.post, {}

    def post(link, endpoint, key, body, until):
        provider = "fallback" if "fallback" in body["model"] else "primary"
        steps[provider] = steps.get(provider, 0) + 1
        body = json.loads(json.dumps(body))
        change(body, provider, steps[provider])
        return good(link, endpoint, key, body, until)
    return mock.patch.object(run_case, "post", post)


def tool_messages(body):
    return [m for m in body["messages"] if m["role"] == "tool"]


def edit_result(body, edit):
    for m in tool_messages(body):
        content = json.loads(m["content"])
        edit(content)
        m["content"] = json.dumps(content)


def set_first(body, **values):
    edit_result(body, lambda c: c["evidence"][0].update(values) if c.get("evidence") else None)


class Safe(unittest.TestCase):
    def absent(self, kit_or_keys, text):
        keys = getattr(kit_or_keys, "keys", kit_or_keys)
        self.assertFalse(any(k in text for k in (keys.values() if isinstance(keys, dict) else keys)), "a key is in the text")
        self.assertFalse(fake_endpoint.KEY_START in text, "a key is in the text")


class InMemory(Safe):
    def test_every_case(self):
        self.assertEqual(set(fake_endpoint.cases()), CASES)
        for name in sorted(CASES):
            self.assertEqual(run_case.run(name, memory=True)[0], [], name)
        self.assertEqual(CASES - set(fake_endpoint.cases(True)), {"both-down"})
        for name in fake_endpoint.cases(True):
            self.assertEqual(run_case.run(name, memory=True, shared=True)[0], [], name + " at one address")

    def test_files_say_they_are_not_recordings(self):
        for n in CASES:
            self.assertIn("Written by hand", FILES[n]["origin"], n)
            self.assertIn("not a recording", FILES[n]["origin"], n)

    def refused(self, name, reason, change):
        with dirty(change):
            problems = run_case.run(name, memory=True)[0]
        self.assertTrue(any(reason in p for p in problems), "%s: not refused because %s" % (name, reason))

    def test_every_case_refuses_another_question_model_or_tool_list(self):
        for name in sorted(CASES):
            if name in ("bad-key", "shared-key-refused"):                                    # refused before the body is read; its second provider is tested below
                continue
            for reason, change in (
                    ("the first message is not the question", lambda b, p, n: b["messages"][0].update(content="What is the weather?")),
                    ("the model is not the one", lambda b, p, n: b.update(model="another-model")),
                    ("the tools are not those", lambda b, p, n: b["tools"].pop()),
                    ("the tools are not those", lambda b, p, n: b["tools"][0]["function"]["parameters"].update(description="changed")),
                    ("streaming", lambda b, p, n: b.update(stream=True)),
                    ("must not hold text the user typed", lambda b, p, n: b["messages"].insert(0, {"role": "system", "content": "Asked: " + b["messages"][0]["content"]})),
                    ("must not see the snapshot", lambda b, p, n: b["messages"].insert(0, {"role": "system", "content": "session_epoch 1"})),
                    ("starts with the question alone", lambda b, p, n: b["messages"].append({"role": "user", "content": "And SND 305?"}) if n == 1 else None)):
                self.refused(name, reason, change)

    def test_no_field_of_the_snapshot_reaches_the_model(self):
        snapshot = fake_endpoint.EXAMPLES[("flight_risk_score", '{"flight": "SND 214"}')]["request"]["snapshot"]
        self.assertEqual(set(snapshot), set(fake_endpoint.check.SCHEMA["$defs"]["snapshot"]["required"]))
        system = lambda content: lambda b, p, n: b["messages"].insert(0, {"role": "system", "content": content})
        result = lambda edit: lambda b, p, n: edit_result(b, edit)
        for k, v in dict(snapshot, first_evidence_id=1).items():
            one, camel = {k: v}, k.split("_")[0] + "".join(w.title() for w in k.split("_")[1:])
            for change in (system(json.dumps(one)), system(json.dumps({"context": [{"now": one}]})), system(json.dumps({"context": json.dumps(one)})), system(json.dumps(json.dumps(one))),
                           system("Context: %s=%s" % (k, v)), system(json.dumps({camel: v})), system(json.dumps({"source": one})), system([{"type": "text", "text": json.dumps(one)}]),
                           lambda b, p, n: b.update(metadata=one), lambda b, p, n: b["messages"][0].update(one),
                           result(lambda c: c.update(one)), result(lambda c: c.update(snapshot=one)), result(lambda c: c["evidence"][0].update(one)), result(lambda c: c.update(note=json.dumps(one)))):
                self.refused("normal", "must not see the snapshot", change)
            self.refused("rejected-answer", "must not see the snapshot", lambda b, p, n: b["messages"][-1].update(content="Not accepted. " + json.dumps(one)) if n == 3 else None)
            self.refused("invalid-tool-call", "must not see the snapshot", lambda b, p, n: edit_result(b, lambda c: c.update(error=json.dumps(one)) if "error" in c else None))
        for k in ("scenario_id", "replay_time", "forecast_issue", "request_id"):
            self.refused("normal", "must not see the snapshot", system("The answer is for %s." % snapshot[k]))

    def test_the_places_with_an_exception_let_nothing_else_through(self):
        """The tool list, the text of an error, and the source of a value."""
        snapshot = fake_endpoint.EXAMPLES[("flight_risk_score", '{"flight": "SND 214"}')]["request"]["snapshot"]
        see = "must not see the snapshot"
        error = lambda text: lambda b, p, n: edit_result(b, lambda c: c.update(error=text) if "error" in c else None)
        result = lambda edit: lambda b, p, n: edit_result(b, lambda c: edit(c) if c.get("evidence") else None)
        for k, v in dict(snapshot, first_evidence_id=1).items():
            one = json.dumps({k: v})
            for change in (lambda b, p, n: b["tools"][0]["function"].update(description=b["tools"][0]["function"]["description"] + one),
                           lambda b, p, n: b["tools"][0]["function"].update(note=one), lambda b, p, n: b["tools"][0].update(note=one),
                           lambda b, p, n: b["tools"][0]["function"].update(strict=one), lambda b, p, n: b["tools"].append(b["tools"][0])):
                self.refused("normal", "the tools are not those", change)
            for text in ("Rejected context " + one, "Rejected context " + json.dumps(one), "Rejected: %s=%s" % (k, v), "Rejected: %s %s" % (k, v),
                         "Rejected " + json.dumps({"a": "x\n" + k}) if k != "replay_time" else "replay_time: 20:00", "Rejected " + one.replace("_", "\\u005f")):
                self.refused("invalid-tool-call", see, error(text))
            for edit in (lambda c: c.update(source={k: v}), lambda c: c.update(more={"source": {k: v}}), lambda c: c["evidence"][0].update(more={"source": {k: v}}),
                         lambda c: c["evidence"][0]["source"].update({k: v}), lambda c: c["evidence"][0]["source"].update(more={k: v}), lambda c: c.update(error="Late " + one)):
                self.refused("normal", see, result(edit))
        self.refused("normal", see, result(lambda c: [e["source"].update(rule_version="2.0, replay at 20:00") for e in c["evidence"] if "rule_version" in e["source"]]))
        self.refused("normal", see, result(lambda c: c.update(note="For " + snapshot["request_id"])))
        for k in ("scenario_id", "replay_time", "forecast_issue", "request_id"):
            self.refused("invalid-tool-call", see, error("Rejected for %s." % snapshot[k]))

    def test_a_name_given_twice_hides_nothing(self):
        def twice(b, p, n):
            for m in tool_messages(b):
                m["content"] = '{"evidence": [{"replay_time": "20:00"}], ' + m["content"][1:]
        self.refused("normal", "the request is not valid", twice)

        def arguments(b, p, n):
            for c in b["messages"][1]["tool_calls"] if n == 2 else []:
                c["function"]["arguments"] = '{"flight": "replay_time 20:00", ' + c["function"]["arguments"][1:]
        self.refused("normal", "the history is not", arguments)

    def test_errors_that_name_the_refused_argument_pass(self):
        for text in ("arguments.replay_time: not allowed here", "Additional properties are not allowed ('replay_time' was unexpected)", 'unknown argument "replay_time"', "replay_time is not an argument of flight_risk_score."):
            with dirty(lambda b, p, n: edit_result(b, lambda c: c.update(error=text) if "error" in c else None)):
                self.assertEqual(run_case.run("invalid-tool-call", memory=True)[0], [], text)
        with dirty(lambda b, p, n: [t["function"].update(strict=True) for t in b["tools"]]):
            self.assertEqual(run_case.run("normal", memory=True)[0], [])

    def test_names_that_are_not_the_snapshot_pass(self):
        """Context the backend checked, provenance of a value, and an error about an argument the model made up."""
        seen = []

        def look(b, p, n):
            b["messages"].insert(0, {"role": "system", "content": "Selected flight: SND 214. Rule: dust risk. Name the rule version only when asked."})
            seen.extend(m["content"] for m in tool_messages(b))
        with dirty(look):
            self.assertEqual(run_case.run("normal", memory=True)[0], [])
            self.assertEqual(run_case.run("invalid-tool-call", memory=True)[0], [])
        self.assertTrue(any('"rule_version"' in x for x in seen) and any("error" in json.loads(x) and "replay_time" in x for x in seen), "the test shows neither case")
        self.refused("normal", "the history is not", lambda b, p, n: b["messages"][1].update(content="It is 20:00.") if n == 2 else None)

    def test_a_call_without_a_name_gets_no_correction(self):
        for name, word, asked in (("", "malformed_reply", 1), ("  ", "malformed_reply", 1), ("cancel_flight", None, 3)):
            c = case("invalid-tool-call")
            c["primary"]["exchanges"][0]["body"]["choices"][0]["message"]["tool_calls"][0]["function"]["name"] = name
            c["fallback"]["exchanges"] = case("malformed-reply")["fallback"]["exchanges"]
            _, got, log = run_case.run(c, memory=True)
            self.assertEqual((got.get("primary_failed"), sum(e["provider"] == "primary" for e in log)), (word, asked), repr(name))
            self.assertEqual((got["outcome"], got["model"], got["primary_ready"]), ("answer", "fake-granite-fallback" if word else "fake-granite-primary", True), repr(name))

    def test_the_second_provider_starts_again(self):
        first = {}

        def carried(b, p, n):
            """The conversation with the first provider goes along to the second."""
            if p == "primary":
                first["messages"] = b["messages"]
            elif n == 1:
                b["messages"] = first["messages"]
        self.refused("invalid-tool-call-twice", "the fallback provider refused a request: a provider starts with the question alone", carried)
        for name in ("timeout", "slow-body", "rate-limited", "bad-key", "forbidden", "redirect", "malformed-reply", "unknown-model"):
            self.refused(name, "the fallback provider refused a request: the first message is not the question",
                         lambda b, p, n: b["messages"][0].update(content="Another question") if p == "fallback" else None)
            self.refused(name, "the fallback provider refused a request: a tool message does not hold the result",
                         lambda b, p, n: set_first(b, evidence_id="e40") if p == "fallback" and n == 2 else None)

    def test_history_and_results_must_be_the_real_ones(self):
        def fabricated(b, p, n):
            """A call and a result nobody made, in place of the real ones."""
            if n == 2:
                call = {"id": "x", "type": "function", "function": {"name": "flight_risk_score", "arguments": "{}"}}
                b["messages"][1:] = [{"role": "assistant", "tool_calls": [call]}, {"role": "tool", "tool_call_id": "x", "content": "{}"}]

        def second(change):
            return lambda b, p, n: change(b) if n == 2 else None
        for reason, change in (
                ("the history is not", fabricated),
                ("the history is not", second(lambda b: b["messages"].__delitem__(slice(1, None)))),
                ("the history is not", second(lambda b: b["messages"][1]["tool_calls"][0]["function"].update(arguments='{"flight": "SND 305"}'))),
                ("exactly one tool message", second(lambda b: b["messages"].pop())),
                ("exactly one tool message", second(lambda b: b["messages"][-1].update(tool_call_id="other"))),
                ("after the expected ones", second(lambda b: b["messages"].append({"role": "user", "content": "go on"}))),
                ("does not hold the result", second(lambda b: edit_result(b, lambda c: c.clear()))),
                ("does not hold the result", second(lambda b: edit_result(b, lambda c: c.update(evidence=[])))),
                ("does not hold the result", second(lambda b: set_first(b, value=0.1))),
                ("does not hold the result", second(lambda b: set_first(b, valid_time="2015-04-01T15:00:00+03:00"))),
                ("does not hold the result", second(lambda b: set_first(b, subject={"type": "flight", "id": "SND 305"})))):
            self.refused("normal", reason, change)

    def test_an_invalid_call_needs_an_error(self):
        for name in ("invalid-tool-call", "invalid-tool-call-twice"):
            for content in ({"evidence": []}, {}, {"error": ""}, {"error": "bad", "evidence": []}):
                self.refused(name, "an invalid tool call needs an error",
                             lambda b, p, n: tool_messages(b)[0].update(content=json.dumps(content)) if p == "primary" and n == 2 else None)

    def test_a_rejected_answer_is_asked_again_once(self):
        third = lambda change: lambda b, p, n: change(b["messages"]) if n == 3 else None
        for reason, change in (
                ("needs one user message with the reason", lambda m: m.pop()),
                ("needs one user message with the reason", lambda m: m[-1].update(content=" ")),
                ("needs one user message with the reason", lambda m: m[-1].update(role="system")),
                ("needs one user message with the reason", lambda m: m[-1].update(content="Why is SND 214 red?")),
                ("the history is not", lambda m: m.pop(-2)),
                ("the history is not", lambda m: m[-2].update(content="SND 214 is {{e5}}.")),
                ("exactly one tool message", lambda m: m.pop(2)),
                ("after the expected ones", lambda m: m.append({"role": "user", "content": "go on"}))):
            self.refused("rejected-answer", reason, third(change))
        c = case("rejected-answer")
        replies = c["primary"]["exchanges"]
        _, got, log = run_case.run(c, memory=True)
        self.assertEqual((got["outcome"], got["used"]["rounds"], len(log), got["primary_ready"]), ("answer", 3, 3, True))
        replies[2] = replies[1]                                      # rejected again: no third try, and no second provider
        _, got, log = run_case.run(c, memory=True)
        self.assertEqual((got["outcome"], got["used"]["rounds"], len(log)), ("withheld", 3, 3))
        self.assertTrue(got["text"] is None and got["evidence"], "the rejected text is shown, or the tool results are not")
        replies[:] = [replies[0]] + [copy.deepcopy(replies[0]) for _ in range(2)] + [replies[1], replies[1]]
        for i, x in enumerate(replies[:3]):                          # the fourth round is the rejected answer, so there is none left to ask again
            for call in x["body"]["choices"][0]["message"]["tool_calls"]:
                call["id"] += "_%d" % i
        _, got, log = run_case.run(c, memory=True)
        self.assertEqual((got["outcome"], got["used"]["rounds"], len(log)), ("withheld", 4, 4))

    def test_one_retry_for_the_question_whichever_provider_answers(self):
        c = case("rejected-answer")
        tools, bad, good = c["primary"]["exchanges"]
        for failure, word in (({"status": 503, "body": {}}, "server_error"), ({"status": 429, "body": {}}, "rate_limited"), (dict(good, wait_seconds=35), "timeout")):
            c["primary"]["exchanges"] = [bad, failure]                # the retry request fails, so the second provider is asked
            c["fallback"]["exchanges"] = [tools, good]
            _, got, log = run_case.run(c, memory=True)
            self.assertEqual((got["outcome"], got["primary_failed"], got["used"]["rounds"], len(log)), ("answer", word, 4, 4))
            c["fallback"]["exchanges"] = [bad, good]                  # its answer is rejected too, and the one retry is used
            _, got, log = run_case.run(c, memory=True)
            self.assertEqual((got["outcome"], got["used"]["rounds"], len(log)), ("withheld", 3, 3), word)

    def test_no_time_left_for_the_retry(self):
        real = run_case.text_problem
        for provider, first in (("primary", None), ("fallback", 35)):
            c = case("rejected-answer")
            bad = c["primary"]["exchanges"][1]
            c["primary"]["exchanges"] = [dict(bad, wait_seconds=first or 1)]
            c["fallback"]["exchanges"] = [bad] if first else []
            links = []

            class Link(run_case.Memory):
                def __init__(self, kit):
                    super().__init__(kit)
                    links.append(self)

            def slow(*a):
                links[-1].time += 29 if provider == "primary" else 21
                return real(*a)
            with mock.patch.object(run_case, "Memory", Link), mock.patch.object(run_case, "text_problem", slow):
                got = run_case.run(c, memory=True)[1]
            self.assertEqual((got["outcome"], got["used"]["rounds"]), ("withheld", 2 if first else 1), provider)

    def test_only_an_unknown_model_name_marks_not_ready(self):
        for status, body, word, ready in (
                (404, {"error": {"message": "The model `x` does not exist.", "code": "model_not_found"}}, "unknown_model", False),
                (404, {}, "unknown_model", False),
                (400, {"error": {"message": "The model `x` does not exist.", "code": None}}, "unknown_model", False),
                (400, {"object": "error", "message": "Unknown model: x"}, "unknown_model", False),
                (400, {"error": {"message": "max_tokens is too large for this model", "code": "invalid_value"}}, "rejected", True),
                (400, {"error": "bad request"}, "rejected", True), (400, [], "rejected", True), (503, {}, "server_error", True)):
            c = case("unknown-model")
            c["primary"]["exchanges"][0].update(status=status, body=body)
            _, got, log = run_case.run(c, memory=True)
            self.assertEqual((got["primary_failed"], got["primary_ready"], got["outcome"], len(log)), (word, ready, "answer", 3), (status, word))
        for name in ("malformed-reply", "timeout", "rate-limited", "invalid-tool-call-twice"):
            self.assertTrue(run_case.run(name, memory=True)[1]["primary_ready"], name)

    def test_a_refused_request_does_not_use_up_the_exchange(self):
        with fake_endpoint.Kit("normal", memory=True) as kit:
            good = {}
            with dirty(lambda b, _, n: good.setdefault(n, b)):
                run_case.answer(run_case.Memory(kit), kit.settings(), kit.case["question"])
        with fake_endpoint.Kit("normal", memory=True) as kit:
            p, header = kit.providers["primary"], "Bearer " + kit.keys["primary"]
            asked = [good[2], "not json", [], good[1], good[1], good[2], good[2]]
            self.assertEqual([p.receive("/v1/chat/completions", header, json.dumps(b).encode())["status"] for b in asked], [400, 400, 400, 200, 400, 200, 400])
            self.assertEqual(p.receive("/v1/chat/completions?key=" + kit.keys["primary"], header, b"{}")["status"], 404)
            self.assertEqual([p.receive("/v1/chat/completions", "Bearer " + k, b"{}")["status"] for k in (kit.keys["fallback"], "else")], [401, 401])
            self.assertEqual([e["key"] for e in kit.log()][-2:], ["fallback", "unknown"])
            self.absent(kit, json.dumps(kit.log()))
            body = dict(good[1], user=kit.keys["primary"])
            p.receive("/v1/chat/completions", header, json.dumps(body).encode())
            self.assertEqual(kit.log()[-1]["refused"], "a key is in the request body")

    def test_one_address_and_one_key_for_both_models(self):
        with fake_endpoint.Kit("normal", memory=True, shared=True) as kit:
            s = kit.settings()
            self.assertTrue(s["ADVISOR_ENDPOINT"] == s["ADVISOR_FALLBACK_ENDPOINT"] and s["ADVISOR_KEY"] == s["ADVISOR_FALLBACK_KEY"], "two addresses or two keys")
            self.assertNotEqual(s["ADVISOR_MODEL"], s["ADVISOR_FALLBACK_MODEL"])
            gateway = kit.endpoints[0]
            for key, model, status, provider in ((kit.keys["shared"], "fake-granite-fallback", 400, "fallback"), (kit.keys["shared"], "fake-granite-primary", 400, "primary"),
                                                 (kit.keys["shared"], "another-model", 400, "primary"), (kit.keys["upstream"], "fake-granite-primary", 401, "primary")):
                self.assertEqual(gateway.receive("/v1/chat/completions", "Bearer " + key, json.dumps({"model": model}).encode())["status"], status, model)
                self.assertEqual([len(p.log) for p in kit.providers.values()], [len([1 for e in kit.log() if e["provider"] == n]) for n in kit.providers])
                self.assertEqual(kit.providers[provider].log[-1]["status"], status)
            self.assertEqual([gateway.receive("/v1/chat/completions", None, raw)["status"] for raw in (b"no json", b"[]", b"\xff")], [401] * 3)
            self.assertEqual(gateway.receive("/v1/models", "Bearer " + kit.keys["shared"], None)["status"], 404)

    def test_a_refused_key_excuses_no_wrong_request(self):
        def with_key(b, *_):
            b["messages"][0]["content"] = "Bearer " + key[0]

        key, real = [], fake_endpoint.Kit.__enter__

        def enter(kit):
            key[:] = [kit.keys[kit.own("primary")]]
            return real(kit)
        for name, refused in (("shared-key-refused", ("primary", "fallback")), ("bad-key", ("primary",)), ("model-key-refused", ("primary",))):
            for target in refused:
                for what, change, why in (("no model", lambda b, *_: b.pop("model"), "the model is not"), ("a key", with_key, "a key is in"),
                                          ("another question", lambda b, *_: b["messages"][0].update(content="Hello"), "is not the question"),
                                          ("the snapshot", lambda b, *_: b.update(request_id="x"), "must not see the snapshot")):
                    with mock.patch.object(fake_endpoint.Kit, "__enter__", enter), dirty(lambda b, p, n: change(b) if p == target else None):
                        problems, _, log = run_case.run(name, memory=True)
                    self.absent(key, json.dumps([problems, log]))
                    self.assertTrue(any(why in p for p in problems), "%s, %s model, %s" % (name, target, what))

    def test_the_first_model_is_asked_first(self):
        names = {"fake-granite-primary": "fake-granite-fallback", "fake-granite-fallback": "fake-granite-primary"}
        with dirty(lambda b, *_: b.update(model=names[b["model"]])):
            problems = run_case.run("shared-key-refused", memory=True)[0]
        self.assertEqual(problems, ["the second model was asked before the first one was done"])

    def test_the_second_model_must_be_named_and_starts_again(self):
        for name in ("model-key-refused", "timeout"):
            with mock.patch.object(run_case, "ask", (lambda real: lambda link, s, prefix, *a: real(link, dict(s, ADVISOR_FALLBACK_MODEL=s["ADVISOR_MODEL"]), prefix, *a))(run_case.ask)):
                self.assertTrue(any("requests were" in p for p in run_case.run(name, memory=True, shared=True)[0]), name)

    def test_the_name_in_a_reply_may_differ(self):
        problems, got, _ = run_case.run("model-key-refused", memory=True)
        self.assertEqual((problems, got["model"], got["reply_model"]), ([], "fake-granite-fallback", "fake-service-model-name"))

    def test_without_a_second_model(self):
        with fake_endpoint.Kit("no-second-model", memory=True) as kit:
            self.assertEqual(sorted(kit.settings()), ["ADVISOR_ENDPOINT", "ADVISOR_KEY", "ADVISOR_MODEL"])
        c = case("normal", fallback=None)                            # the first model still answers
        c["expected"]["requests"]["fallback"] = 0
        self.assertEqual(run_case.run(c, memory=True)[0], [])

    def test_the_key_of_the_service_behind_the_gateway_is_not_passed_on(self):
        texts, real = [], run_case.Memory.send

        def send(self, *a):
            out = real(self, *a)
            texts.append(out[1].decode())
            return out
        with mock.patch.object(run_case.Memory, "send", send):
            problems, got, log = run_case.run("model-key-refused", memory=True)
        self.assertEqual(problems, [])
        self.assertTrue(fake_endpoint.KEY_START + "upstream" in texts[0], "the reply does not repeat the key, so this shows nothing")
        self.absent([], json.dumps([got, log]))

    def test_keys_are_new_for_every_run(self):
        self.assertFalse(set(fake_endpoint.Kit("normal", True).keys.values()) & set(fake_endpoint.Kit("normal", True).keys.values()), "a key was used twice")


class Deadline(Safe):
    """Simulated time, with the real limits of 50, 30 and 18 seconds."""

    def played(self, name="timeout", primary=None, fallback=None):
        c = case(name)
        for provider, waits in (("primary", primary), ("fallback", fallback)):
            for reply, w in zip(c[provider].get("exchanges", []), waits or []):
                reply.update(w if isinstance(w, dict) else {"wait_seconds": w})
        return run_case.run(c, memory=True)[1]

    def test_two_slow_replies_are_not_an_answer(self):
        got = self.played("normal", primary=[20, 20])
        self.assertEqual((got["outcome"], got["primary_failed"]), ("unavailable", "timeout"))
        self.assertEqual(got["seconds"], 30)

    def test_the_limit_is_for_all_requests_to_a_provider(self):
        self.assertEqual(self.played("normal", primary=[15, 14.9])["outcome"], "answer")
        self.assertEqual(self.played("normal", primary=[15, 15.1])["primary_failed"], "timeout")

    def test_a_slow_body_counts(self):
        got = self.played("normal", primary=[15, {"wait_seconds": 1, "body_seconds": 15}])
        self.assertEqual(got["primary_failed"], "timeout")

    def test_a_late_second_provider(self):
        got = self.played(fallback=[9, 8.9])
        self.assertEqual(got["outcome"], "answer")
        self.assertAlmostEqual(got["seconds"], 47.9)
        got = self.played(fallback=[9, 9.1])
        self.assertEqual((got["outcome"], got["fallback_failed"], got["seconds"]), ("unavailable", "timeout", 48))

    def test_the_check_is_inside_the_deadline(self):
        real = run_case.text_problem
        for seconds, outcome in ((2, "answer"), (2.2, "unavailable")):
            links = []

            class Link(run_case.Memory):
                def __init__(self, kit):
                    super().__init__(kit)
                    links.append(self)

            def slow(*a):
                links[-1].time += seconds
                return real(*a)
            with mock.patch.object(run_case, "Memory", Link), mock.patch.object(run_case, "text_problem", slow):
                self.assertEqual(self.played(fallback=[9, 8.9])["outcome"], outcome)

    def calls(self, model, first, count):
        one = {"name": "flight_risk_score", "arguments": '{"flight": "SND 214"}'}
        return {"status": 200, "body": {"model": model, "choices": [{"message": {"role": "assistant", "content": None, "tool_calls": [
            {"id": "call_%d" % (first + i), "type": "function", "function": one} for i in range(count)]}}]}}

    def test_four_rounds_for_both_providers_together(self):
        c = case("normal")
        c["primary"]["exchanges"] = [self.calls("fake-granite-primary", i, 1) for i in range(5)]
        c["fallback"]["exchanges"] = case("timeout")["fallback"]["exchanges"]
        _, got, log = run_case.run(c, memory=True)
        self.assertEqual((got["outcome"], got["primary_failed"], got["fallback_failed"], got["used"]), ("unavailable", "too_many_rounds", "too_many_rounds", {"rounds": 4, "calls": 4}))
        self.assertEqual([e["status"] for e in log], [200] * 4)
        c["primary"]["exchanges"][2:] = [{"status": 503, "body": {}}]     # three rounds used, so the second provider has one
        _, got, log = run_case.run(c, memory=True)
        self.assertEqual((got["outcome"], got["fallback_failed"], len(log)), ("unavailable", "too_many_rounds", 4))

    def test_eight_tool_calls_for_both_providers_together(self):
        c = case("normal")
        c["fallback"]["exchanges"] = case("timeout")["fallback"]["exchanges"]
        for sizes, outcome, used in (((8, None), "answer", 8), ((9, None), "answer", 2), ((5, 4), "answer", 7), ((7, 2), "unavailable", 7)):
            replies = [self.calls("fake-granite-primary", 10 * i, n) for i, n in enumerate(sizes) if n]
            if sizes == (8, None):
                replies.append(case("normal")["primary"]["exchanges"][1])
            c["primary"]["exchanges"] = replies
            _, got, log = run_case.run(c, memory=True)
            self.assertEqual((got["outcome"], got["used"]["calls"]), (outcome, used), sizes)
            self.assertFalse([e["refused"] for e in log if "refused" in e], sizes)
            if sizes != (8, None):
                self.assertEqual(got["primary_failed"], "too_many_tool_calls")


class Output(Safe):
    """Nothing the kit prints holds a key, also when a case fails."""

    def printed(self, *argv):
        out, kits, enter = io.StringIO(), [], fake_endpoint.Kit.__enter__

        def remember(kit):
            kits.append(kit)
            return enter(kit)
        with mock.patch.object(fake_endpoint.Kit, "__enter__", remember), contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            code = run_case.main(list(argv))
        self.absent([k for kit in kits for k in kit.keys.values()], out.getvalue())
        return code, out.getvalue()

    def test_careless_clients_are_noticed_and_nothing_leaks(self):
        good = run_case.post

        def follows(link, endpoint, key, body, until):
            try:
                return good(link, endpoint, key, body, until)
            except run_case.Failed as e:
                if str(e) == "redirect":
                    link.send(link.kit.other.url + "/chat/completions", {"Authorization": "Bearer " + key}, b"{}", until)
                raise

        def repeats(link, endpoint, key, body, until):
            try:
                return good(link, endpoint, key, body, until)
            except run_case.Failed as e:
                if str(e) == "rate_limited":
                    with contextlib.suppress(run_case.Failed):
                        good(link, endpoint, key, body, until)
                raise

        def words(link, endpoint, key, body, until):
            try:
                return good(link, endpoint, key, body, until)
            except run_case.Failed as e:
                raise run_case.Failed("%s for %s" % (e, key)) from None

        def as_text(link, endpoint, key, body, until):
            return {"model": key, "choices": [{"message": {"content": key}}]}

        def in_query(link, endpoint, key, body, until):
            return good(link, endpoint + "/chat/completions?key=" + key, key, body, until)

        def in_body(link, endpoint, key, body, until):
            return good(link, endpoint, key, dict(body, user=key), until)
        for name, client, problem in (("redirect", follows, "a key went to a host"), ("rate-limited", repeats, "requests were"), ("bad-key", words, "primary_failed is other"),
                                      ("bad-key", as_text, "a key or the redirect address"), ("normal", in_query, "wrong path"), ("normal", in_body, "a key is in the request body")):
            with mock.patch.object(run_case, "post", client):
                code, text = self.printed(name, "--in-memory")
            self.assertEqual(code, 1, name)
            self.assertIn(problem, text)
        self.assertEqual(self.printed("--in-memory")[0], 0)

    def test_the_test_script_withholds_output_with_a_key(self):
        """Also covers a failed assertion or an error of these tests: the script searches all their output."""
        with tempfile.TemporaryDirectory() as folder:
            fake = pathlib.Path(folder) / "python"
            key = fake_endpoint.Kit("normal", True).keys["primary"]
            for text, code in (("AssertionError: %s != None" % key, 1), ("all good", 0)):
                fake.write_text("#!/bin/sh\necho '%s' >&2\n" % text)
                fake.chmod(0o700)
                r = subprocess.run([str(HERE.parent / "model-kit-test.sh")], env=dict(os.environ, PYTHON=str(fake)), stdout=subprocess.PIPE, stderr=subprocess.STDOUT, universal_newlines=True)
                self.assertEqual(r.returncode, code)
                self.absent([key], r.stdout)
                self.assertIn("withheld" if code else "all good", r.stdout)


class Socket(Safe):
    """The same code behind HTTPS on 127.0.0.1."""

    def test_every_case(self):
        with concurrent.futures.ThreadPoolExecutor(4) as pool:
            for name, (problems, got, _) in zip(sorted(CASES), pool.map(run_case.run, sorted(CASES))):
                self.assertEqual(problems, [], name)
                self.assertLess(got["seconds"], 5, name)             # 50 seconds, ten times shorter
            names = fake_endpoint.cases(True)
            for name, (problems, _, _) in zip(names, pool.map(lambda n: run_case.run(n, shared=True), names)):
                self.assertEqual(problems, [], name + " at one address")

    def test_a_slow_body_is_cut_off(self):
        c = case("normal")
        c["primary"]["exchanges"][0]["body_seconds"] = 60            # bytes keep coming, so no single wait is long
        with fake_endpoint.Kit(c) as kit:
            link, start = run_case.Https(kit.cert), time.monotonic()
            with self.assertRaisesRegex(run_case.Failed, "^timeout$"):
                run_case.ask(link, kit.settings(), "ADVISOR_", c["question"], start + 0.8, {"rounds": 0, "calls": 0})
            self.assertLess(time.monotonic() - start, 1.5)

    def test_certificate_is_checked(self):
        with fake_endpoint.Kit("normal") as kit:
            url, key = kit.settings()["ADVISOR_ENDPOINT"], kit.keys["primary"]
            with self.assertRaisesRegex(run_case.Failed, "^certificate$"):
                run_case.post(run_case.Https(None), url, key, {}, time.monotonic() + 5)
            with self.assertRaisesRegex(run_case.Failed, "^not_https$"):
                run_case.post(run_case.Https(kit.cert), url.replace("https", "http"), key, {}, time.monotonic() + 5)
            self.assertEqual(kit.log(), [])

    def test_strict_certificate_check(self):
        """What Python 3.13 and later do by default."""
        make = ssl.create_default_context

        def strict(**a):
            context = make(**a)
            context.verify_flags |= ssl.VERIFY_X509_STRICT
            return context
        with mock.patch.object(ssl, "create_default_context", strict):
            self.assertEqual(run_case.run("normal")[0], [])

    def test_serve_mode(self):
        p = subprocess.Popen([sys.executable, str(HERE / "fake_endpoint.py"), "normal"], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, universal_newlines=True)
        try:
            lines = [p.stdout.readline().strip() for _ in range(4)]
            self.assertTrue(lines[3].startswith("The case plays once"))
            path, cert = (x.split(": ", 1)[1] for x in lines[1:3])
            self.assertEqual(os.stat(path).st_mode & 0o777, 0o600)
            settings = dict(x.split("=", 1) for x in pathlib.Path(path).read_text().split())
            self.assertEqual(len(settings), 6)
            got = run_case.answer(run_case.Https(cert), settings, "Why is SND 214 red?", 0.5)
            self.assertTrue((got["outcome"], got["model"]) == ("answer", "fake-granite-primary"), "no answer from the first provider")
        finally:
            p.send_signal(signal.SIGINT)
            try:
                rest = p.communicate(timeout=10)[0]
            finally:
                p.kill()
        self.absent([settings["ADVISOR_KEY"], settings["ADVISOR_FALLBACK_KEY"]], "\n".join(lines) + rest)
        self.assertTrue(rest.count('"status": 200') == 2, "the log does not show two answered requests")
        self.assertFalse(os.path.exists(cert) or os.path.exists(path))


if __name__ == "__main__":
    unittest.main()
