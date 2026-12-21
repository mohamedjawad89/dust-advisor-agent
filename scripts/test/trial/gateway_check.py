#!/usr/bin/env python3
"""Sends the calls of the gateway's trial, and compares what came back with what the made-up model service wrote down.
Test keys only.

  gateway_check.py call <plan>             in a pod that may reach the gateway. Prints one JSON object for each call
  gateway_check.py judge <plan> <calls> <log of the service> since=<n> [port=<port>]
                                           [dust-main=second before=<calls of unchanged>]
                                           anywhere. since= is the number of lines the log had before the calls: everything
                                           from there on must fit them
The gateway puts in the test key first for dust-main and second for dust-second. dust-main=second: after the change of it.

Plans:
  calls   the usual cases, with both models: what arrives, how often, with which key, and how errors look to the caller
  tls     dust-main leads to a port with a certificate that must be refused, dust-second is the control. port= names the port
  limit   each model may use fewer tokens than one answer has
  unchanged  just before the test key of dust-main is changed: the gateway uses the first one
  key     it was changed from first to second. It needs dust-main=second, and before= with the calls of unchanged from the same
          attempt. They must be the last ones in the log before the change: an older call shows nothing about this change
  delay   the same short call 40 times. How long they take is measured and not judged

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
    "unchanged": [(MAIN, "ok"), (MAIN, "ok")],
    "key": [(MAIN, "ok"), (MAIN, "ok")],
    "delay": [(MAIN, "ok")] * 40,
}
LARGE = 40000   # characters. Some versions of the gateway cut a request at 16 KB
REFUSED = re.compile(r"ALERT_(UNKNOWN_CA|BAD_CERTIFICATE|CERTIFICATE_UNKNOWN)$")   # what a client says that does not like a certificate


# ---- call --------------------------------------------------------------------------------------------------------
def post(body, timeout=60, key=None):
    """Status, headers as one text, and body of the answer. Status 0: none. Redirects are not followed. key: else that in KEY."""
    url = urllib.parse.urlsplit(os.environ["GATEWAY"])
    if url.scheme != "https":
        raise ValueError("only https")
    if key is None:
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
        took = time.monotonic() - begin
        write({"what": "call", "n": n, "model": model, "case": case, "checksum": checksum(body), "status": status, "seconds": round(took, 1), "ms": round(took * 1000), **look(headers, data)})
        if plan == "limit" and model == MAIN and status == 429:
            stopped.add(model)
    write({"what": "end", "calls": n})


# ---- judge -------------------------------------------------------------------------------------------------------
def intended(case):
    """The status with which the service must have answered. Else the case did not take place."""
    return 307 if case == "redirect" else int(case[7:]) if case.startswith("status-") else 200


def success(c):
    return 200 <= c["status"] <= 299


def at_home(a):
    """Whether a request came where a call belongs."""
    return (a["method"], a["port"], a["path"]) == ("POST", "right", "chat")


def delivered(a, status):
    """Whether the service answered a call with this status, and could send the answer."""
    return at_home(a) and a.get("outcome", {}).get("status") == status and "reason" not in a["outcome"]


def judge(plan, said, lines, since, keys=None, port=None, before=None):
    """The verdict as a list of lines. said: what call() wrote. lines: the log of the service, from its start. since: how many
    of them were there before the calls. before: for the plan key, what call() wrote for unchanged."""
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
    if not 1 <= since <= len(lines):
        say("unknown", "log of the service: since= does not fit it")
        return out
    here = [a for a in arrivals if a["n"] >= since]
    found = {c["n"]: [a for a in here if a.get("outcome", {}).get("checksum") == c["checksum"]] for c in calls}
    played = lambda c: len(found[c["n"]]) == 1 and delivered(found[c["n"]][0], intended(c["case"]))
    good = lambda c: c["status"] == 200 and c["says"] == "OK." and played(c)

    # what is wrong whatever the plan is
    matched = {a["id"] for some in found.values() for a in some}
    landed = [a for a in here if a["path"] == "landed"]
    strays = [a for a in here if a["id"] not in matched and a not in landed]
    bad = [a for a in here if a["port"] != "right"]
    if landed or [c for c in calls if c["says"] == "landed"]:
        say("PROBLEM", "redirect: the gateway followed it")
    if strays:
        say("PROBLEM", "arrivals: %d fit no call, so something was changed or sent on the way" % len(strays))
    if bad:
        say("PROBLEM", "certificate: %d requests came to a port whose certificate must be refused" % len(bad))
    for c in calls:
        some = found[c["n"]]
        if len(some) > 1:
            say("PROBLEM", "%s, %s: call %d arrived %d times, not once" % (c["model"], c["case"], c["n"], len(some)))
        if [a for a in some if not at_home(a) and a not in landed]:
            say("PROBLEM", "%s, %s: call %d came to another address or with another method" % (c["model"], c["case"], c["n"]))
        if [a for a in some if c["model"] in keys and a["key"] != keys[c["model"]]]:
            say("PROBLEM", "key of %s: call %d did not come with the key %s" % (c["model"], c["n"], keys[c["model"]]))
    if not good(calls[0]):
        say("unknown", "control: the first call must work and arrive once. It got status %d and arrived %d times. Nothing else is judged" % (calls[0]["status"], len(found[1])))
        return out
    if plan == "key":
        judge_key(say, calls, found, good, lines[:since], before)
    else:
        {"calls": judge_calls, "tls": judge_tls, "limit": judge_limit, "unchanged": judge_old_key, "delay": judge_delay}[plan](say, calls, found, played, good, lines, since, port)
    if not [x for x in out if x.startswith(("PROBLEM", "unknown"))]:
        say("ok", "key: every call came with the test key of its model, and the gateway key never went out")
    return out


def judge_calls(say, calls, found, played, good, lines, since, port):
    for c in calls[1:]:
        case, came = c["case"], len(found[c["n"]])
        name, look = "%s, %s" % (c["model"], case), "status %d" % c["status"] if c["status"] else "no answer"
        after = "%s after %s seconds" % (look, c["seconds"])
        if c["model"] == NOBODY:
            if came or success(c):
                say("PROBLEM", "unknown model: it was answered or sent on")
            elif not c["status"]:
                say("unknown", "unknown model: it was not sent on, but no answer came either, so it is not shown that the gateway refused it (%s)" % after)
            else:
                say("ok", "unknown model: it was refused and not sent on")
                say("seen", "unknown model: " + after)
            continue
        if came != 1:
            if not came:   # more than one is said already
                say("PROBLEM", "%s: it did not arrive (%s)" % (name, look))
            continue
        if not played(c):
            say("unknown", "%s: the service did not send status %d, or could not deliver it, so this case did not take place" % (name, intended(case)))
            continue
        error = case.startswith(("status", "redirect"))
        if case == "tool":
            fine = (c["status"], c["says"]) == (200, "tool call")
        elif case == "broken":
            fine = c["says"] == "not JSON" or not success(c)
        else:   # an error must not look like a success
            fine = not success(c) if error else good(c)
        if fine and not c["status"]:
            say("unknown", "%s: it arrived once, but no answer came back" % name)
            continue
        say("ok" if fine else "PROBLEM", "%s: it arrived once, unchanged%s" % (name, "" if fine else ", but what came back is wrong (%s, %s)" % (look, c["says"])))
        if error or case == "broken" or case.startswith("slow"):
            say("seen", "%s: %s%s" % (name, after, ", and it repeats the test key" if c["repeats"] else ""))
        elif case == "no-usage":
            say("seen", "%s: %s" % (name, "no token count" if c["tokens"] is None else "a token count of %d" % c["tokens"]))


def judge_tls(say, calls, found, played, good, lines, since, port):
    first, main, last = calls
    if port not in PORTS or port == "right":
        say("unknown", "certificate: port= must name the port that dust-main leads to")
        return
    if found[main["n"]] or success(main):
        say("PROBLEM", "certificate, %s: the call was %s" % (port, "sent" if found[main["n"]] else "answered"))
        return
    if not good(last):
        say("unknown", "control: the last call must work too. Status %d" % last["status"])
        return
    # only between the two controls: the end of the first one and the arrival of the last one
    begin = next(x["n"] for x in lines if x["what"] == "outcome" and x["id"] == found[first["n"]][0]["id"])
    there = [x for x in lines[begin:found[last["n"]][0]["n"]] if x["what"] == "connection" and x["port"] == port]
    alerts = [x["reason"].replace(" ", "_") for x in there if x["how"] in ("handshake failed", "broke before a request") and REFUSED.search(x.get("reason", "").replace(" ", "_"))]
    if alerts and len(alerts) == len(there):
        say("ok", "certificate, %s: the gateway ended the connection with %s, and no request arrived" % (port, ", ".join(sorted(set(alerts)))))
        say("seen", "certificate, %s: status %d" % (port, main["status"]))
    else:
        say("unknown", "certificate, %s: no request arrived, but between the controls the log shows %s" % (port, "connections that ended in another way" if there else "no connection, and one that never came proves nothing"))


def judge_limit(say, calls, found, played, good, lines, since, port):
    main, second = [c for c in calls if c["model"] == MAIN], [c for c in calls if c["model"] == SECOND]
    stopped = lambda c: c["status"] == 429 and not found[c["n"]]
    for c in calls:
        if c["status"] == 429 and found[c["n"]]:
            say("PROBLEM", "limit: call %d was refused, but sent on all the same" % c["n"])
    if stopped(main[-1]) and all(map(good, main[:-1])):
        say("ok", "limit: dust-main is stopped after %d calls, and the refused one was not sent on" % (len(main) - 1))
    elif all(map(good, main)):
        say("PROBLEM", "limit: %d calls went through" % len(main))
    else:
        say("unknown", "limit: the calls to dust-main got %s" % ", ".join("status %d" % c["status"] for c in main))
    if good(second[0]):
        say("ok", "limit: dust-second still works")
    else:
        say("PROBLEM" if stopped(second[0]) else "unknown", "limit: it is not shown that dust-second still works (status %d)" % second[0]["status"])
        return
    if good(second[1]):   # neither of the two shows how many tokens were counted
        say("seen", "after an answer without a token count the next call was answered")
    elif stopped(second[1]):
        say("seen", "after an answer without a token count the next call was refused")
    else:
        say("unknown", "after an answer without a token count the next call got status %d and arrived %d times" % (second[1]["status"], len(found[second[1]["n"]])))


def judge_delay(say, calls, found, played, good, lines, since, port):
    bad = [c for c in calls if not good(c)]
    if bad:
        say("unknown", "delay: %d of %d calls did not work, so the times say little" % (len(bad), len(calls)))
        return
    first, times = calls[0]["ms"], sorted(c["ms"] for c in calls[1:])
    say("ok", "delay: all %d calls worked" % len(calls))
    # The made-up service answers at once and each call opens a new connection, so this is close to what the gateway adds
    say("seen", "delay: the first call took %d ms. Of the other %d the middle one took %d ms, 9 of 10 at most %d ms, the slowest %d ms. That is with a new connection each time, and with the few ms of the made-up service" % (
        first, len(times), times[len(times) // 2], times[int(len(times) * 0.9)], times[-1]))


def judge_old_key(say, calls, found, played, good, lines, since, port):
    if good(calls[1]):   # with which key they came is looked at for every plan
        say("ok", "old key: both calls were answered")
    else:
        say("PROBLEM" if calls[1]["status"] else "unknown", "old key: the second call got status %d" % calls[1]["status"])


def judge_key(say, calls, found, good, earlier, before):
    old = [c.get("checksum") for c in before or [] if c.get("what") == "call"]
    last = merge(earlier)[0][-len(PLANS["unchanged"]):]
    whole = bool(before) and before[0] == {"what": "start", "plan": "unchanged"} and before[-1] == {"what": "end", "calls": len(PLANS["unchanged"])}
    if not whole or [a.get("outcome", {}).get("checksum") for a in last] != old or not all(a["key"] == "first" and delivered(a, 200) for a in last):
        say("unknown", "changed key: the last calls before the change were not those of unchanged, answered with the first key. So a change is not shown")
    if not good(calls[1]):
        say("PROBLEM" if calls[1]["status"] else "unknown", "changed key: the second call got status %d" % calls[1]["status"])
    elif found[1][0]["key"] == found[2][0]["key"] == "second":
        say("ok", "changed key: the gateway uses the new one")


def read(path):
    with open(path) as f:
        return [json.loads(line) for line in f if line.strip()]


def main(argv):
    if len(argv) == 2 and argv[0] == "call" and argv[1] in PLANS:
        call(argv[1], lambda line: print(json.dumps(line), flush=True), pause=float(os.environ.get("PAUSE", "2")))
        return 0
    more = dict(a.split("=", 1) for a in argv[4:] if re.fullmatch(r"since=\d{1,6}|port=(unknown-authority|other-name)|dust-main=second|before=.+", a))
    if len(argv) >= 5 and argv[0] == "judge" and argv[1] in PLANS and len(more) == len(argv[4:]) and "since" in more and (argv[1] == "tls") == ("port" in more) \
            and (argv[1] == "key") == (MAIN in more) == ("before" in more):
        since, port, before = int(more.pop("since")), more.pop("port", None), more.pop("before", None)
        try:
            out = judge(argv[1], read(argv[2]), read(argv[3]), since, more, port, read(before) if before else None)
        except (OSError, ValueError, KeyError, TypeError, AttributeError) as error:   # its text could hold a line of the log
            out = ["unknown: the calls or the log cannot be read (%s)" % type(error).__name__]
        print("\n".join(out))
        return 1 if any(x.startswith("PROBLEM") for x in out) else 2 if any(x.startswith("unknown") for x in out) else 0
    print("usage: see the top of this file", file=sys.stderr)
    return 3


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
