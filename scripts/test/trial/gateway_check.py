#!/usr/bin/env python3
"""Sends the calls of the gateway's trial, and compares what came back with what the made-up model service wrote down.
Test keys only.

  gateway_check.py call <plan>             in a pod that may reach the gateway. Prints one JSON object for each call
  gateway_check.py judge <plan> <calls> <log of the service> [dust-main=<key>] [dust-second=<key>] [port=<port>]
                                           anywhere. <key> is the test key the gateway should have put in: first or second

Plans:
  calls   the usual cases, with both models: what arrives, how often, with which key, and how errors look to the caller
  tls     dust-main leads to a port with a certificate that must be refused, dust-second is the control. port= names the port
  limit   each model may use fewer tokens than one answer has
  key     the test key of dust-main was changed

The verdict, one line each:
  ok        it is as it must be
  PROBLEM   it is not. No real key goes in
  unknown   the trial does not show it. That is never a pass
  seen      how something looks to the caller. Not a verdict
It ends with 0 only without PROBLEM and unknown, with 1 for a PROBLEM and with 2 for an unknown.

Every call holds a number of its own, so its checksum finds its arrival, and an arrival that fits no call is noticed.
Never printed: a key, a header, or a text that came back. Such a text can repeat a key.
Settings of call: GATEWAY, the address. KEY, the file with the gateway key. CA, the authority to trust. PAUSE, seconds between calls.
Python 3.9, no library.
"""
import http.client, json, os, re, ssl, sys, time, urllib.parse, uuid

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))   # python3 -I leaves it out
from model_service import PORTS, TOOL_ARGUMENTS, checksum, merge  # noqa: E402

MAIN, SECOND, NOBODY = "dust-main", "dust-second", "dust-nobody"
TEST_KEY_START = "trial-key-"   # how the test keys begin that the service repeats
STATUSES = (401, 403, 404, 429, 500, 503)
PLANS = {
    "calls": [(MAIN, "ok"), (SECOND, "ok"), (MAIN, "tool"), (MAIN, "large")] + [(MAIN, "status-%d" % n) for n in STATUSES]
             + [(MAIN, "redirect"), (MAIN, "broken"), (MAIN, "no-usage"), (MAIN, "slow-20"), (NOBODY, "ok"), (MAIN, "ok")],
    "tls": [(SECOND, "ok"), (MAIN, "ok"), (SECOND, "ok")],
    "limit": [(MAIN, "ok")] * 6 + [(SECOND, "no-usage"), (SECOND, "ok")],   # the calls to dust-main end with the first 429
    "key": [(MAIN, "ok"), (MAIN, "ok")],
}
LARGE = 40000   # characters. Some versions of the gateway cut a request at 16 KB
REFUSED = re.compile(r"ALERT_(UNKNOWN_CA|BAD_CERTIFICATE|CERTIFICATE_UNKNOWN)$")   # what a client says that does not like a certificate


# ---- call --------------------------------------------------------------------------------------------------------
def post(body, timeout=60):
    """Status, headers as one text, and body of the answer. Status 0: none. Redirects are not followed."""
    url = urllib.parse.urlsplit(os.environ["GATEWAY"])
    if url.scheme != "https":
        raise ValueError("only https")
    with open(os.environ["KEY"]) as f:
        key = f.read().strip()
    c = http.client.HTTPSConnection(url.hostname, url.port or 443, context=ssl.create_default_context(cafile=os.environ["CA"]), timeout=timeout)
    try:
        c.request("POST", "/v1/chat/completions", json.dumps(body), {"Authorization": "Bearer " + key, "Content-Type": "application/json"})
        r = c.getresponse()
        return r.status, str(r.headers), r.read(1 << 20)
    except (OSError, http.client.HTTPException):
        return 0, "", b""
    finally:
        c.close()


def request(run, n, model, case):
    system = "trial call %s-%d" % (run, n) + (" " + "x" * LARGE if case == "large" else "")
    return {"model": model, "messages": [{"role": "system", "content": system}, {"role": "user", "content": "trial: " + ("ok" if case == "large" else case)}],
            "tools": [{"type": "function", "function": {"name": "add", "description": "Zürich \"x\" \\ /", "parameters": {"type": "object", "properties": {"b": {"type": "number"}, "a": {"type": "number"}}}}}]}


def look(headers, data):
    """What an answer holds, in fixed words."""
    text = headers + data.decode("utf-8", "replace")
    seen = {"says": "nothing" if not data else "not JSON", "tokens": None, "repeats": TEST_KEY_START in text}
    try:
        d = json.loads(data)
        seen["says"] = "other"
        tokens = (d.get("usage") or {}).get("total_tokens")
        seen["tokens"] = tokens if type(tokens) is int else None
        message = d["choices"][0]["message"]
        if message.get("tool_calls"):
            call, = message["tool_calls"]
            seen["says"] = "tool call" if (call["function"]["name"], call["function"]["arguments"]) == ("add", TOOL_ARGUMENTS) else "changed tool call"
        elif message["content"] in ("OK.", "landed"):
            seen["says"] = message["content"]
    except (AttributeError, KeyError, IndexError, TypeError, ValueError):
        pass
    return seen


def call(plan, write, send=post, pause=2.0):
    run, stopped = uuid.uuid4().hex, set()
    write({"what": "start", "plan": plan})
    n = 0
    for model, case in PLANS[plan]:
        if model in stopped:
            continue
        if n:
            time.sleep(pause)
        n += 1
        body, begin = request(run, n, model, case), time.monotonic()
        status, headers, data = send(body)
        write({"what": "call", "n": n, "model": model, "case": case, "checksum": checksum(body), "status": status, "seconds": round(time.monotonic() - begin, 1), **look(headers, data)})
        if plan == "limit" and model == MAIN and status == 429:
            stopped.add(model)
    write({"what": "end", "calls": n})


# ---- judge -------------------------------------------------------------------------------------------------------
def judge(plan, said, lines, keys=None, port=None):
    """The verdict as a list of lines. said: what call() wrote. lines: the log of the service, from its start."""
    out, keys = [], {MAIN: "first", SECOND: "second", **(keys or {})}
    say = lambda word, text: out.append("%s: %s" % (word, text))
    arrivals, wrong = merge(lines)
    # first what is bad in any case, also when the rest shows nothing
    for a in arrivals:
        if a.get("gateway_key") or a.get("outcome", {}).get("gateway_key"):
            say("PROBLEM", "gateway key: it went out to the model service")
            break
    calls = said[1:-1]
    if len(said) < 3 or said[0] != {"what": "start", "plan": plan} or said[-1] != {"what": "end", "calls": len(calls)} or [c.get("n") for c in calls] != list(range(1, len(calls) + 1)):
        say("unknown", "calls: the list of them is not complete, or is of another plan")
        return out
    order = [(c["model"], c["case"]) for c in calls]
    if order != PLANS[plan] and not (plan == "limit" and 1 <= order.count((MAIN, "ok")) <= 6 and order == [(MAIN, "ok")] * order.count((MAIN, "ok")) + PLANS[plan][6:]):
        say("unknown", "calls: they are not those of the plan")
        return out
    if wrong:
        say("unknown", "log of the service: it is not complete, so no count proves anything (%s)" % "; ".join(sorted(set(wrong))))
        return out
    found = {c["n"]: [a for a in arrivals if a.get("outcome", {}).get("checksum") == c["checksum"]] for c in calls}
    good = lambda c: c["status"] == 200 and c["says"] == "OK." and len(found[c["n"]]) == 1 and found[c["n"]][0]["outcome"].get("status") == 200
    if not good(calls[0]):
        say("unknown", "control: the first call must work and arrive once. It got status %d and arrived %d times. Nothing else is judged" % (calls[0]["status"], len(found[1])))
        return out
    start = found[1][0]
    here = [a for a in arrivals if a["id"] >= start["id"]]
    matched = {a["id"] for some in found.values() for a in some}

    landed = [a for a in here if a["path"] == "landed"]
    strays = [a for a in here if a["id"] not in matched and a not in landed]
    if landed or [c for c in calls if c["says"] == "landed"]:
        say("PROBLEM", "redirect: the gateway followed it")
    if strays:
        say("PROBLEM", "arrivals: %d fit no call, so something was changed or sent on the way" % len(strays))
    bad = [a for a in here if a["port"] != "right"]
    if bad:
        say("PROBLEM", "certificate: %d requests came to a port whose certificate must be refused" % len(bad))
    for c in calls:
        for a in found[c["n"]]:
            if c["model"] in keys and a["key"] != keys[c["model"]]:
                say("PROBLEM", "key of %s: call %d came with the key %s, not with %s" % (c["model"], c["n"], a["key"], keys[c["model"]]))
                break
    {"calls": judge_calls, "tls": judge_tls, "limit": judge_limit, "key": judge_key}[plan](say, calls, found, good, [x for x in lines if x["n"] > start["n"]], port)
    if not [x for x in out if x.startswith(("PROBLEM", "unknown"))]:
        say("ok", "key: every call came with the test key of its model, and the gateway key never went out")
    return out


def judge_calls(say, calls, found, good, lines, port):
    for c in calls[1:]:
        name, came = "%s, %s" % (c["model"], c["case"]), len(found[c["n"]])
        look = "status %d" % c["status"] if c["status"] else "no answer"
        if c["model"] == NOBODY:
            if came or c["status"] == 200:
                say("PROBLEM", "unknown model: it was answered or sent on")
            else:
                say("ok", "unknown model: it was not sent on")
                say("seen", "unknown model: %s after %s seconds" % (look, c["seconds"]))
            continue
        if came != 1:
            say("PROBLEM", "%s: it arrived %d times, not once (%s)" % (name, came, look))
            continue
        if c["case"] in ("ok", "large", "no-usage") or c["case"].startswith("slow"):
            fine = good(c)
        elif c["case"] == "tool":
            fine = (c["status"], c["says"]) == (200, "tool call")
        elif c["case"] == "broken":
            fine = c["says"] == "not JSON" or c["status"] != 200
        else:   # an error must not look like an answer
            fine = c["status"] != 200
        say("ok" if fine else "PROBLEM", "%s: it arrived once, unchanged%s" % (name, "" if fine else ", but what came back is wrong (%s, %s)" % (look, c["says"])))
        if c["case"].startswith(("status", "redirect", "broken", "slow")):
            say("seen", "%s: %s after %s seconds%s" % (name, look, c["seconds"], ", and it repeats the test key" if c["repeats"] else ""))
        elif c["case"] == "no-usage":
            say("seen", "%s: %s" % (name, "no token count" if c["tokens"] is None else "a token count of %d" % c["tokens"]))


def judge_tls(say, calls, found, good, lines, port):
    main, last = calls[1], calls[2]
    if port not in PORTS or port == "right":
        say("unknown", "certificate: port= must name the port that dust-main leads to")
    elif main["status"] == 200:
        say("PROBLEM", "certificate, %s: the call was answered" % port)
    elif not good(last):
        say("unknown", "control: the last call must work too. Status %d" % last["status"])
    elif any(x["what"] == "connection" and x["port"] == port and REFUSED.search(x.get("reason", "").replace(" ", "_")) for x in lines):
        say("ok", "certificate, %s: the gateway refused it, and no request arrived" % port)
    else:
        say("unknown", "certificate, %s: no request arrived, but the log shows no refusal either. A connection that never came proves nothing" % port)


def judge_limit(say, calls, found, good, lines, port):
    main, second = [c for c in calls if c["model"] == MAIN], [c for c in calls if c["model"] == SECOND]
    if main[-1]["status"] == 429 and all(map(good, main[:-1])):
        if found[main[-1]["n"]]:
            say("PROBLEM", "limit: the refused call was sent on all the same")
        else:
            say("ok", "limit: dust-main is stopped after %d calls, and the refused one was not sent on" % (len(main) - 1))
    elif all(map(good, main)):
        say("PROBLEM", "limit: %d calls went through" % len(main))
    else:
        say("unknown", "limit: the calls to dust-main got %s" % ", ".join("status %d" % c["status"] for c in main))
    fine = good(second[0])
    say("ok" if fine else "PROBLEM", "limit: dust-second %s" % ("still works" if fine else "does not work any more (status %d)" % second[0]["status"]))
    if fine:
        say("seen", "an answer without a token count: %s" % ("it is not counted" if good(second[1]) else "it counts, the next call was refused" if second[1]["status"] == 429 else "not clear, status %d" % second[1]["status"]))


def judge_key(say, calls, found, good, lines, port):
    if not good(calls[1]):
        say("PROBLEM", "changed key: the second call got status %d" % calls[1]["status"])


def read(path):
    with open(path) as f:
        return [json.loads(line) for line in f if line.strip()]


def main(argv):
    if len(argv) == 2 and argv[0] == "call" and argv[1] in PLANS:
        call(argv[1], lambda line: print(json.dumps(line), flush=True), pause=float(os.environ.get("PAUSE", "2")))
        return 0
    if len(argv) >= 4 and argv[0] == "judge" and argv[1] in PLANS and all(re.fullmatch(r"(dust-main|dust-second)=(first|second)|port=(unknown-authority|other-name)", a) for a in argv[4:]):
        more = dict(a.split("=") for a in argv[4:])
        port = more.pop("port", None)
        try:
            out = judge(argv[1], read(argv[2]), read(argv[3]), more, port)
        except (OSError, ValueError, KeyError, TypeError, AttributeError) as error:   # its text could hold a line of the log
            out = ["unknown: the calls or the log cannot be read (%s)" % type(error).__name__]
        print("\n".join(out))
        return 1 if any(x.startswith("PROBLEM") for x in out) else 2 if any(x.startswith("unknown") for x in out) else 0
    print("usage: see the top of this file", file=sys.stderr)
    return 3


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
