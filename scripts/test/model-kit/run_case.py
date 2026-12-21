#!/usr/bin/env python3
"""Runs the cases of the fake model provider from start to end, with a small client that follows the failure rules.

The client is a test tool, not the application: it shows that a case behaves as its file says. Its tools answer from
contracts/fixtures/tools.

  run_case.py                    every case, with the time limits shortened ten times
  run_case.py timeout --full-time
"""
import argparse, http.client, json, pathlib, re, socket, ssl, sys, time
from urllib.parse import urlsplit

import fake_endpoint

ROOT = pathlib.Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "contracts"))
import check

FIRST, SECOND, ROUNDS, CALLS = 18, 10, 4, 8                          # seconds per provider, model rounds, tool calls


class Failed(Exception):
    """A provider failed. The text is one word of ours, never text from the provider."""


def post(endpoint, key, body, cert, until):
    left = until - time.monotonic()
    if left <= 0:
        raise Failed("timeout")
    u = urlsplit(endpoint)
    if u.scheme != "https":
        raise Failed("not_https")
    c = http.client.HTTPSConnection(u.hostname, u.port, timeout=left, context=ssl.create_default_context(cafile=cert))
    try:
        c.request("POST", u.path + "/chat/completions", json.dumps(body), {"Authorization": "Bearer " + key, "Content-Type": "application/json"})
        r = c.getresponse()                                          # http.client never follows a redirect
        data = r.read()
    except socket.timeout:
        raise Failed("timeout") from None
    except ssl.SSLCertVerificationError:
        raise Failed("certificate") from None
    except (OSError, http.client.HTTPException):
        raise Failed("unreachable") from None
    finally:
        c.close()
    for low, high, word in ((200, 200, None), (300, 399, "redirect"), (401, 401, "key_refused"), (403, 403, "key_refused"), (429, 429, "rate_limited"), (500, 599, "server_error")):
        if low <= r.status <= high:
            if word:
                raise Failed(word)
            return json.loads(data)
    raise Failed("rejected")


def examples():
    out = {}
    for p in sorted((ROOT / "contracts/fixtures/tools").glob("*.json")):
        d = json.loads(p.read_text())
        out.setdefault((d["request"]["tool"], json.dumps(d["request"]["arguments"], sort_keys=True)), d)
    return out


def tool_problem(call):
    """What is wrong with a tool call of the model, or None."""
    tool = check.TOOLS.get(call["function"]["name"])
    if not tool:
        return "unknown tool"
    try:
        arguments = json.loads(call["function"]["arguments"])
    except ValueError:
        return "arguments are not valid JSON"
    return "; ".join(check.errors(tool["arguments"], arguments, "arguments")) or None


def ask(settings, prefix, question, cert, seconds):
    """One provider, from a fresh conversation. Returns the text, the evidence and the tool calls."""
    until = time.monotonic() + seconds
    tools = [{"type": "function", "function": {"name": t["name"], "description": t["description"], "parameters": t["arguments"]}} for t in check.TOOLS.values()]
    messages, evidence, made, corrected = [{"role": "user", "content": question}], {}, [], False
    for _ in range(ROUNDS):
        reply = post(settings[prefix + "ENDPOINT"], settings[prefix + "KEY"], {"model": settings[prefix + "MODEL"], "messages": messages, "tools": tools, "max_tokens": 800}, cert, until)
        m = reply["choices"][0]["message"]
        calls = m.get("tool_calls") or []
        if not calls:
            return reply["model"], m["content"], evidence, made
        problems = [tool_problem(c) for c in calls]
        if any(problems):
            if corrected:
                raise Failed("invalid_tool_call")
            corrected = True
        messages.append(m)
        for c, problem in zip(calls, problems):
            if any(problems):
                content = {"error": problem or "not run, another call was invalid"}
            else:
                name, arguments = c["function"]["name"], json.loads(c["function"]["arguments"])
                example = examples()[(name, json.dumps(arguments, sort_keys=True))]
                one = json.loads(json.dumps(example))
                one["request"]["first_evidence_id"] = len(evidence) + 1
                for e in one["result"]["evidence"]:
                    e["evidence_id"] = "e%d" % (len(evidence) + 1)
                    evidence[e["evidence_id"]] = e
                made.append(one)
                if len(made) > CALLS:
                    raise Failed("too_many_tool_calls")
                content = {"evidence": one["result"]["evidence"]}
            messages.append({"role": "tool", "tool_call_id": c["id"], "content": json.dumps(content)})
    raise Failed("too_many_rounds")


def answer(settings, question, cert, scale):
    """The failure rules: no repeat on the first provider, then a fresh start on the second."""
    out = {"primary_ready": True}
    for name, prefix, seconds in (("primary", "ADVISOR_", FIRST), ("fallback", "ADVISOR_FALLBACK_", SECOND)):
        try:
            model, text, evidence, made = ask(settings, prefix, question, cert, seconds * scale)
            return dict(out, outcome="answer", model=model, text=text, evidence=evidence, calls=made)
        except Failed as e:
            out[name + "_failed"] = str(e)
            if str(e) == "key_refused":
                out[name + "_ready"] = False
    return dict(out, outcome="unavailable")


def run(name, scale=0.1):
    """Problems found in one case, the client's result and the log."""
    with fake_endpoint.Kit(name) as kit:
        want, got = kit.case["expected"], answer(kit.settings(), kit.case["question"], kit.cert, scale)
        log = kit.log()
    problems = ["%s is %r, not %r" % (k, got.get(k), want[k]) for k in ("outcome", "model", "primary_failed", "fallback_failed") if got.get(k) != want.get(k)]
    if got["primary_ready"] != want.get("primary_ready", True):
        problems.append("the first provider's readiness is wrong")
    seen = {p: sum(e["provider"] == p for e in log) for p in ("primary", "fallback")}
    if seen != want["requests"]:
        problems.append("requests were %s, not %s" % (seen, want["requests"]))
    if any(e["status"] == 400 for e in log):
        problems.append("the endpoint did not expect one of the requests")
    if any(e["provider"] == "other-host" or e["key"] not in (e["provider"],) for e in log):
        problems.append("a key went to a host it does not belong to")
    if any(k in json.dumps([got, log]) for k in fake_endpoint.KEYS.values()):
        problems.append("a key is in the result or the log")
    if got["outcome"] == "answer":
        named = re.findall(r"\{\{(e\d+)\}\}", got["text"])
        if not named or not set(named) <= set(got["evidence"]) or re.search(r"\d", re.sub(r"\{\{e\d+\}\}|SND \d+", "", got["text"])):
            problems.append("the answer names unknown evidence or writes a number itself")
        problems += [text for _, text in check.check_calls(got["calls"])]
    return problems, got, log


def main():
    p = argparse.ArgumentParser(description="Run cases of the fake model provider.")
    p.add_argument("case", nargs="*", help="case names; all when empty")
    p.add_argument("--full-time", action="store_true", help="use the real limits of 18 and 10 seconds")
    a = p.parse_args()
    unknown = set(a.case) - set(fake_endpoint.cases())
    if unknown:
        p.error("no case named " + ", ".join(sorted(unknown)))
    failed = 0
    for name in a.case or fake_endpoint.cases():
        start = time.monotonic()
        problems, got, log = run(name, 1 if a.full_time else 0.1)
        failed += bool(problems)
        path = ", ".join("%s: %s" % (n, got[n + "_failed"]) for n in ("primary", "fallback") if n + "_failed" in got)
        print("%s %-24s %s%s  (%.1f s)" % ("FAIL" if problems else "ok  ", name, got.get("model") or got["outcome"], " after " + path if path else "", time.monotonic() - start))
        for x in problems:
            print("     " + x)
    print("%d of %d cases as expected" % (len(a.case or fake_endpoint.cases()) - failed, len(a.case or fake_endpoint.cases())))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
