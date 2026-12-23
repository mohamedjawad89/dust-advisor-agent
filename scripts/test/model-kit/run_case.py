#!/usr/bin/env python3
"""Runs the cases of the fake model provider from start to end, with a small client that follows the failure rules.

The client is a test tool, not the application: it shows that a case behaves as its file says. Its tools answer from
contracts/fixtures/tools. It prints labels only, never a key, an address or text from a provider.

  run_case.py                       every case, with the time limits shortened ten times
  run_case.py --in-memory           the same providers and client without a port, on a simulated clock at the real limits
  run_case.py timeout --full-time   the real limits
  run_case.py --shared              both models at one address with one key, told apart by the model name
"""
import argparse, http.client, json, queue, re, ssl, sys, threading, time
from urllib.parse import urlsplit

import fake_endpoint
from fake_endpoint import check, example, tool_problem

TOTAL, FIRST, SECOND = 50, 30, 18                                    # seconds: the whole answer, then each provider within it
ROUNDS, CALLS = 4, 8                                                 # for one question, both providers together
WORDS = {"timeout", "unreachable", "certificate", "not_https", "redirect", "key_refused", "rate_limited", "server_error", "rejected", "unknown_model",
         "malformed_reply", "invalid_tool_call", "too_many_rounds", "too_many_tool_calls", "tool_failed", "not_configured"}
SETTING_WRONG = {"redirect", "key_refused", "unknown_model"}         # a retry cannot fix these: the provider is not ready


class Failed(Exception):
    """A provider failed. The text is one word of ours, never text from the provider."""

    def __init__(self, word, status=None):
        super().__init__(word if word in WORDS else "other")
        self.status = status


def target(url):
    u = urlsplit(url)
    return u.path + ("?" + u.query if u.query else "")


class Https:
    """Requests over a socket."""
    now = staticmethod(time.monotonic)

    def __init__(self, cert):
        self.cert = cert

    def send(self, url, headers, data, until):
        """Status and body. The wait covers everything from connecting to the last byte, however slowly it arrives."""
        done = queue.Queue()

        def work():
            u = urlsplit(url)
            c = http.client.HTTPSConnection(u.hostname, u.port, timeout=max(0.01, until - self.now()), context=ssl.create_default_context(cafile=self.cert))
            try:
                c.request("POST", target(url), data, headers)
                r = c.getresponse()                                  # http.client never follows a redirect
                parts = []
                while self.now() < until:
                    part = r.read1(65536)
                    if not part:
                        return done.put((r.status, b"".join(parts)))
                    parts.append(part)
                done.put(Failed("timeout"))
            except ssl.SSLCertVerificationError:
                done.put(Failed("certificate"))
            except (OSError, http.client.HTTPException, ValueError) as e:
                done.put(Failed("timeout" if isinstance(e, TimeoutError) or "timed out" in str(e) else "unreachable"))
            finally:
                c.close()

        threading.Thread(target=work, daemon=True).start()
        try:
            out = done.get(timeout=max(0.01, until - self.now()))
        except queue.Empty:
            raise Failed("timeout") from None
        if isinstance(out, Failed):
            raise out from None
        return out


class Memory:
    """The same requests handed straight to the providers, on a simulated clock."""

    def __init__(self, kit):
        self.kit, self.time = kit, 0.0

    def now(self):
        return self.time

    def send(self, url, headers, data, until):
        p = next((p for p in self.kit.endpoints + [self.kit.other] if url.startswith(p.url + "/")), None)
        if p is None or p.closed:
            raise Failed("unreachable")
        reply = p.receive(target(url), headers.get("Authorization"), data)
        ready = float("inf") if reply.get("hold") else self.time + reply.get("wait_seconds", 0) + reply.get("body_seconds", 0)
        self.time = min(ready, until)
        if ready > until:
            raise Failed("timeout")
        return reply["status"], json.dumps(reply["body"]).encode()


def unknown_model(status, data):
    """Whether an error reply says that the provider does not offer the model. Only this answer leaves here, not the text."""
    if status != 400:
        return status == 404
    try:
        d = json.loads(data)
        e = d.get("error", d)
        text = "%s %s" % (e.get("code"), e.get("message"))
    except (ValueError, AttributeError):
        return False
    return bool(re.search(r"model_not_found|\b(unknown|invalid) model\b|\bmodel\b.*\b(not exist|not found|unknown|not available)\b", text, re.I))


def post(link, endpoint, key, body, until):
    """One request. Returns the reply, or raises Failed."""
    if link.now() >= until:
        raise Failed("timeout")
    if urlsplit(endpoint).scheme != "https":
        raise Failed("not_https")
    status, data = link.send(endpoint + "/chat/completions", {"Authorization": "Bearer " + key, "Content-Type": "application/json"}, json.dumps(body).encode(), until)
    if link.now() > until:
        raise Failed("timeout")
    if unknown_model(status, data):
        raise Failed("unknown_model", status)
    if status != 200:
        raise Failed({401: "key_refused", 403: "key_refused", 429: "rate_limited"}.get(status, {3: "redirect", 5: "server_error"}.get(status // 100, "rejected")), status)
    try:
        return json.loads(data)
    except ValueError:
        raise Failed("malformed_reply") from None


def read(reply):
    """The message and its tool calls, or Failed when the reply does not have the agreed form."""
    try:
        m, model = reply["choices"][0]["message"], reply["model"]
        calls = m.get("tool_calls") or []
        good = isinstance(model, str) and all(isinstance(x, str) for c in calls for x in (c["id"], c["function"]["name"], c["function"]["arguments"])) and \
            all(c["function"]["name"].strip() for c in calls)         # no name, no call to correct
        if good and len({c["id"] for c in calls}) == len(calls) and (calls or isinstance(m["content"], str)):
            return model, m, calls
    except (LookupError, TypeError, AttributeError):
        pass
    raise Failed("malformed_reply")


def ask(link, settings, prefix, question, until, used):
    """One provider, from a fresh conversation. Returns the model name in the reply, the text, the evidence and the tool calls.
    The text is None when the check rejected the answer and there was no second try, or it was rejected too.
    used counts the rounds and tool calls of the whole question, and notes the retry after a rejected answer."""
    tools = [{"type": "function", "function": {"name": t["name"], "description": t["description"], "parameters": t["arguments"]}} for t in check.TOOLS.values()]
    messages, evidence, made, corrected = [{"role": "user", "content": question}], {}, [], False
    while True:
        if used["rounds"] >= ROUNDS:
            raise Failed("too_many_rounds")
        used["rounds"] += 1
        model, m, calls = read(post(link, settings[prefix + "ENDPOINT"], settings[prefix + "KEY"], {"model": settings[prefix + "MODEL"], "messages": messages, "tools": tools, "max_tokens": 800}, until))
        if not calls:
            problem = text_problem(m["content"], evidence)
            if not problem or used.get("retried") or used["rounds"] >= ROUNDS or link.now() >= until:
                return model, None if problem else m["content"], evidence, made
            used["retried"] = True                                   # once for the question, whichever provider answers
            messages += [{"role": "assistant", "content": m["content"]}, {"role": "user", "content": "This answer was not accepted: %s. Write it again." % problem}]
            continue
        problems = [tool_problem(c) for c in calls]
        if any(problems):
            if corrected:
                raise Failed("invalid_tool_call")
            corrected = True
        elif used["calls"] + len(calls) > CALLS:                     # before any of them runs
            raise Failed("too_many_tool_calls")
        messages.append(m)
        for c, problem in zip(calls, problems):
            if any(problems):
                content = {"error": problem or "not run, another call was invalid"}
            else:
                used["calls"] += 1
                try:
                    one = json.loads(json.dumps(example(c)))
                except KeyError:
                    raise Failed("tool_failed") from None
                one["request"]["first_evidence_id"] = len(evidence) + 1
                new = {}
                for e in one["result"]["evidence"]:
                    new[e["evidence_id"]] = "e%d" % (len(evidence) + 1)
                    e["evidence_id"] = new[e["evidence_id"]]
                    evidence[e["evidence_id"]] = e
                for o in one["result"].get("options", []):           # the options cite the same values
                    o["evidence_ids"] = [new[i] for i in o["evidence_ids"]]
                made.append(one)
                content = {"evidence": one["result"]["evidence"]}
            messages.append({"role": "tool", "tool_call_id": c["id"], "content": json.dumps(content)})


def text_problem(text, evidence):
    """Why the check rejects an answer, or None. A small part of the real check, enough for these cases."""
    named = re.findall(r"\{\{(e\d+)\}\}", text)
    if not named or not set(named) <= set(evidence) or re.search(r"\d", re.sub(r"\{\{e\d+\}\}|SND \d+", "", text)):
        return "it names unknown evidence, names none, or writes a number itself instead of a reference such as {{e1}}"
    return None


def answer(link, settings, question, scale=1):
    """The failure rules: one deadline and one budget for the question, no repeat on the first provider, then a fresh start on the second."""
    end, used = link.now() + TOTAL * scale, {"rounds": 0, "calls": 0}
    out = {"primary_ready": True, "used": used, "log": []}
    for name, prefix, seconds in (("primary", "ADVISOR_", FIRST), ("fallback", "ADVISOR_FALLBACK_", SECOND)):
        if prefix + "ENDPOINT" not in settings:                      # no second model: the same as when both fail
            out[name + "_failed"] = "not_configured"
            continue
        try:
            reply_model, text, evidence, made = ask(link, settings, prefix, question, min(end, link.now() + seconds * scale), used)
        except Failed as e:
            out[name + "_failed"] = str(e)
            if e.status:
                out[name + "_status"] = e.status
            out["log"].append("%s provider: %s%s" % (name, e, ", status %d" % e.status if e.status else ""))
            if str(e) in SETTING_WRONG:
                out[name + "_ready"] = False
            continue
        problems = ["the tool results break the contract: " + code for code, _ in check.check_calls(made)]
        if text is not None and link.now() > end:                    # the check is inside the deadline too
            out["log"].append("the answer was too late")
            break
        return dict(out, outcome="withheld" if text is None else "answer", model=settings[prefix + "MODEL"], reply_model=reply_model, text=text, evidence=evidence, calls=made, problems=problems)
    return dict(out, outcome="unavailable")


def shown(value):
    """A value as it may be printed: our own words and numbers only."""
    known = WORDS | {"other", "answer", "withheld", "unavailable"} | set(fake_endpoint.MODELS.values())
    return str(value) if value is None or isinstance(value, (bool, int)) or value in known else "something unexpected"


def run(case, scale=0.1, memory=False, shared=False):
    """Problems found in one case, the client's result and the log. The problems are safe to print, the result is not."""
    with fake_endpoint.Kit(case, memory, shared) as kit:
        want, link = kit.case["expected"], Memory(kit) if memory else Https(kit.cert)
        start = link.now()
        got = answer(link, kit.settings(), kit.case["question"], 1 if memory else scale)
        got["seconds"], log = link.now() - start, kit.log()
        private = list(kit.keys.values()) + [kit.other.url[:-3]]
    problems = ["%s is %s, not %s" % (k, shown(got.get(k)), want.get(k)) for k in ("outcome", "model", "primary_failed", "fallback_failed") if got.get(k) != want.get(k)]
    problems += ["the %s provider's readiness is wrong" % p for p in ("primary", "fallback") if got.get(p + "_ready", True) != want.get(p + "_ready", True)]
    if "primary_status" in want and not any("status %d" % want["primary_status"] in x for x in got["log"]):
        problems.append("the client's log does not name the status")
    seen = {p: sum(e["provider"] == p for e in log) for p in ("primary", "fallback")}
    if seen != want["requests"]:
        problems.append("requests were %s, not %s" % (seen, want["requests"]))
    asked = [e["provider"] for e in log if e["provider"] in seen]
    if asked != sorted(asked, key=["primary", "fallback"].index):
        problems.append("the second model was asked before the first one was done")
    problems += ["the %s provider refused a request: %s" % (e["provider"], e["refused"]) for e in log if "refused" in e]
    if any(e["route"] != "chat" for e in log):
        problems.append("a request went to a wrong path")
    if any(e["key"] != kit.own(e["provider"]) for e in log):
        problems.append("a key went to a host it does not belong to")
    if any(k in json.dumps([got, log]) for k in private):
        problems.append("a key or the redirect address is in the result or the log")
    return problems + got.get("problems", []), got, log


def main(argv=None):
    p = argparse.ArgumentParser(description="Run cases of the fake model provider.")
    p.add_argument("case", nargs="*", help="case names; all when empty")
    how = p.add_mutually_exclusive_group()
    how.add_argument("--full-time", action="store_true", help="use the real limits of 50, 30 and 18 seconds")
    how.add_argument("--in-memory", action="store_true", help="no port, a simulated clock and the real limits")
    p.add_argument("--shared", action="store_true", help="one address and one key for both models, as behind a gateway")
    a = p.parse_args(argv)
    names = a.case or fake_endpoint.cases(a.shared)
    if set(names) - set(fake_endpoint.cases(a.shared)):
        p.error("no such case, or it needs two addresses; see fake_endpoint.py --list")
    failed = 0
    for name in names:
        problems, got, _ = run(name, 1 if a.full_time else 0.1, a.in_memory, a.shared)
        failed += bool(problems)
        path = ", ".join("%s: %s" % (n, shown(got[n + "_failed"])) for n in ("primary", "fallback") if n + "_failed" in got)
        print("%s %-24s %s%s  (%.1f s%s)" % ("FAIL" if problems else "ok  ", name, shown(got.get("model") or got["outcome"]), " after " + path if path else "", got["seconds"], " simulated" if a.in_memory else ""))
        for x in problems:
            print("     " + x)
    print("%d of %d cases as expected" % (len(names) - failed, len(names)))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
