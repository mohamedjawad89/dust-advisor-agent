#!/usr/bin/env python3
"""The access check of the model service, straight to the service, with no cluster. Run it as scripts/model-check.sh.

It reads PROVIDER_ENDPOINT, PROVIDER_KEY, PROVIDER_MODEL and, when filled in, PROVIDER_FALLBACK_ENDPOINT, PROVIDER_FALLBACK_KEY
and PROVIDER_FALLBACK_MODEL from install.env at the root of this repository, and from nowhere else: not from arguments and not
from the environment. The file must belong to you and be readable by you only (chmod 600 install.env).

For each model, at most six requests:
  1  the service's model list: is the model offered, and the ids of all models on offer
  2  one question with the tools of contracts/tools.json and the rules for the answer (INSTRUCTIONS): HTTP status, a call to flight_risk_score, arguments as the
     contract says, usage.total_tokens in the reply, seconds taken
  3  the tool result back (from contracts/fixtures/tools): does the answer use only references such as {{e1}} for its
     values; status, usage and seconds again. One more request only if the model asks for more tools first.
A model that does all of this passes, with four requests at most. When the reply to 2 brings no usable call, two requests look closer:
  - a call with wrong arguments: the error goes back to the model once, as the advisor does; then the first question again with the tool named
  - no call, HTTP 200: the question again with tool_choice "required", then, if that brings no usable call, with the tool named
  - HTTP 400, 422, 500 or 501: the question again without the tools, then with the tools and tool_choice "required"
The first usable call that this brings goes on with step 3, one or two more requests. The result of the model stays "fail": it did not
do it by itself at the first try.

What the lines of that search say. They are observations of single replies. They narrow the possible causes and prove none:
how the service is set up (a tool parser, a chat template, a gateway in front) is only known to its owner.
  wrong call            what does not fit the contract, one line for each kind: the tool, and "arguments are not JSON", "arguments are not an
                        object", "missing field", "unknown field", "wrong type" or "value outside the contract", with the name of the
                        field when it is one of ours. "flight number in it: yes": the value holds the number 214, not as part of a longer one
  after the error went back   whether the model then made a call as the contract says. The advisor allows this one correction too.
                        Asked only when flight_risk_score was among the calls; wrong calls to other tools alone count as "no call"
  finish_reason         stop, length, tool_calls, function_call, content_filter, none, or other: the service's word
  other tool called     yes: a call came, but to another tool, or to one that is not there, and with wrong arguments
  tool-like text        the text holds "in tags" (<tool_call> or <|tool_call|>), "as JSON" or "as code" something shaped like a call, or
                        the "tool name only". It can be a call that the service did not turn into tool_calls, or an example, or a quote
  tool-like content in another field   function_call or reasoning: the same in a field that is not part of the agreed form
  prompt tokens         the service's own count for the question. Our estimate, not measured with the model's tokenizer: about 250
                        without the tools, 1,000 or more with them. A low count makes it worth asking the owner if the tools are passed on
  tool_choice ...       whether this one request brought a call, and its HTTP status. A 400 can have many reasons
  retry without the tools   whether the same question was answered without them. If yes, the tools field may be the reason, or
                        the first failure was a passing one: the tool_choice line after it, with the tools again, helps to tell
  answer fails on       "no text", "no reference", "a reference that is not there", "a number of its own" or "more tool calls"

It prints those findings as fixed words and numbers, the names of our own tools and fields, and the ids of the models, nothing else: never the key, the address, the reply text or the
service's error text. The key is read from the file by this program and goes only into the request header.
Exit 0 when every model passes, 1 when one does not, 2 when the settings are not usable.
"""
import http.client, json, os, pathlib, re, ssl, stat, sys, threading, time
from urllib.parse import urlsplit

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "contracts"))
import check  # noqa: E402

SETTINGS = ROOT / "install.env"
NAMES = {"REPO_URL", "REPO_REVISION", "PROVIDER_ENDPOINT", "PROVIDER_KEY", "PROVIDER_MODEL", "PROVIDER_FALLBACK_ENDPOINT",
         "PROVIDER_FALLBACK_KEY", "PROVIDER_FALLBACK_MODEL", "DUST_VIEWERS", "DUST_PRESENTERS"}
ENDPOINT = re.compile(r"^https://[A-Za-z0-9.-]+(:[0-9]+)?(/[A-Za-z0-9._/-]*)?$")      # the rule of install.sh
EXAMPLE = "https://model.example.com/v1"                                    # the address in install.env.example
MODEL = re.compile(r"^[A-Za-z0-9._:/-]+\Z")
MOST_IDS = 60                                                               # model ids printed
QUESTION = "Why is SND 214 red?"
TOOL = "flight_risk_score"
WAIT = 30                                                                   # seconds for each request, to the last byte
FINISH = ("stop", "length", "tool_calls", "function_call", "content_filter")
LARGEST = 1_000_000                                                         # bytes of a reply; a real one is far smaller
# The answer rules of the advisor (Assistant.java) in short, and the one tool this check looks for.
INSTRUCTIONS = """You help an airline dispatcher to understand a sample dust storm and its effect on sample flights. All data is invented.

Use the tools to look things up. Never answer from memory. For this question, call the tool flight_risk_score for the flight first.
Each tool result lists its values as evidence, each with an evidence_id such as e12.

How to write the answer:
- Where a value belongs, write only its reference in double braces, such as {{e12}}. The value and its unit are put in for you.
- Never write a number, a time or a unit yourself, neither as digits nor as a word. Only the name of a flight may hold digits.
- Use only references that are in the tool results.
- Use plain English in at most three short sentences, without tables.
"""


# The system's certificate authorities, or the file SSL_CERT_FILE names (a company proxy, a test): the usual variable of
# OpenSSL, read here because not every Python reads it. Certificates are always checked.
TRUST = ssl.create_default_context(cafile=os.environ.get("SSL_CERT_FILE") or None)


class Stop(Exception):
    """The settings cannot be used. The text is ours and names no value."""


def settings():
    """The settings from install.env, read and never run, with the same rules as install.sh."""
    if not SETTINGS.is_file():
        raise Stop("install.env is not there: copy install.env.example to install.env and fill it in")
    s = SETTINGS.stat()
    if s.st_uid != os.getuid():
        raise Stop("install.env belongs to somebody else")
    if stat.S_IMODE(s.st_mode) not in (0o600, 0o400):
        raise Stop("install.env can be read by others (mode %o): run chmod 600 install.env" % stat.S_IMODE(s.st_mode))
    out = {}
    for n, line in enumerate(SETTINGS.read_text(encoding="ascii", errors="replace").splitlines(), 1):
        line = line.rstrip("\r")
        if re.match(r"^\s*(#.*)?$", line):
            continue
        m = re.match(r"^([A-Z_]+)=(.*)$", line)
        if not m:
            raise Stop("install.env line %d is not NAME=value" % n)       # the line itself may hold a key
        name, value = m.groups()
        if name not in NAMES:
            raise Stop("install.env line %d: unknown setting" % n)
        q = re.match(r"""^(["'])(.*)\1\s*$""", value)
        value = (q.group(2) if q else value).rstrip()
        if re.search(r'[^ -~]|["\\<]', value):
            raise Stop("install.env line %d: %s holds a character that is not allowed" % (n, name))
        out[name] = value
    return out


def models(s):
    """The models to check: (label, endpoint, key, model). As in install.sh, the three settings of a model belong together:
    for a second model on the same service, write the same address and key again."""
    out = []
    for label, prefix in (("first", "PROVIDER_"), ("second", "PROVIDER_FALLBACK_")):
        endpoint, key, model = (s.get(prefix + n, "") for n in ("ENDPOINT", "KEY", "MODEL"))
        if not key and endpoint in ("", EXAMPLE):                    # as the example has it, which names the models
            if label == "first":
                raise Stop("PROVIDER_ENDPOINT and PROVIDER_KEY are not filled in")
            continue
        if not (endpoint and key and model):
            raise Stop("%sENDPOINT, %sKEY and %sMODEL belong together: set all three" % (prefix, prefix, prefix))
        if not ENDPOINT.match(endpoint):
            raise Stop("%sENDPOINT must look like https://host/v1, without a name, key or query in it" % prefix)
        try:
            urlsplit(endpoint).port
        except ValueError:
            raise Stop("%sENDPOINT has a port that does not exist" % prefix) from None
        if " " in key:
            raise Stop("%sKEY has a space in it" % prefix)
        if not MODEL.match(model):
            raise Stop("%sMODEL holds a character that is not allowed" % prefix)
        out.append((label, endpoint.rstrip("/"), key, model))
    for label, _, _, model in out:                                  # also the key or the address of the other model
        if holds(model, secrets(s)):
            raise Stop("the name of the %s model holds a key or an address" % label)
    return out


def request(method, url, key, body=None):
    """(status or fixed word, parsed JSON or None, seconds). Redirects are not followed; nothing of the reply is printed.
    The exchange runs in a thread of its own, so that WAIT covers all of it: the name lookup, connecting, the headers, however
    slowly they come, and the last byte. The timeout of a socket starts again at every read and cannot do that."""
    start, done = time.monotonic(), []
    t = threading.Thread(target=lambda: done.append(exchange(method, url, key, body, start + WAIT)), daemon=True)
    t.start()
    t.join(WAIT)
    took = time.monotonic() - start
    if not done:
        return "timeout", None, took
    return (*done[0], took)


def exchange(method, url, key, body, end):
    """(status or fixed word, parsed JSON or None). After end it sends and reads nothing more."""
    c = None
    try:
        u = urlsplit(url)
        c = http.client.HTTPSConnection(u.hostname, u.port, timeout=WAIT, context=TRUST)
        headers = {"Authorization": "Bearer " + key, "Accept": "application/json"}
        if body is not None:
            headers["Content-Type"] = "application/json"
        c.connect()
        if time.monotonic() >= end:
            return "timeout", None
        c.request(method, u.path, None if body is None else json.dumps(body).encode(), headers)
        r, data = c.getresponse(), b""
        while True:
            part = r.read1(65536)
            if time.monotonic() >= end:
                return "timeout", None
            if not part:
                break
            data += part
            if len(data) > LARGEST:
                return "reply too large", None
        if 300 <= r.status < 400:
            return "redirect %d (not followed)" % r.status, None
        try:
            return r.status, json.loads(data)
        except (ValueError, RecursionError):
            return r.status, None
    except ssl.SSLCertVerificationError:
        return "certificate not trusted", None
    except TimeoutError:
        return "timeout", None
    except Exception:                                                # its text could hold an address
        return "no connection", None
    finally:
        if c:
            c.close()


def fixtures():
    """The tool results of the contract, by tool and arguments."""
    out = {}
    for p in sorted((ROOT / "contracts/fixtures/tools").glob("*.json")):
        d = json.loads(p.read_text())
        out.setdefault((d["request"]["tool"], json.dumps(d["request"]["arguments"], sort_keys=True)), d["result"])
    return out


def calls_of(reply):
    """The message and its tool calls, or (None, None) when the reply does not have the agreed form."""
    try:
        m = reply["choices"][0]["message"]
        calls = m.get("tool_calls") or []
        if isinstance(calls, list) and isinstance(m.get("content"), (str, type(None))) and \
                all(isinstance(x, str) and x for c in calls for x in (c["id"], c["function"]["name"])) and \
                all(isinstance(c["function"]["arguments"], str) for c in calls):
            return m, calls
    except (LookupError, TypeError, AttributeError):
        pass
    return None, None


def valid(call):
    tool = check.TOOLS.get(call["function"]["name"])
    try:
        return bool(tool) and not check.errors(tool["arguments"], json.loads(call["function"]["arguments"]), "arguments")
    except (ValueError, RecursionError):
        return False


def problems(call):
    """What does not fit the contract in a call: fixed words, and names of our own contract only. [] when it fits."""
    if valid(call):
        return []
    name = call["function"]["name"]
    if name not in check.TOOLS:
        return ["a tool that is not in the contract"]
    schema, out = check.TOOLS[name]["arguments"], []
    try:
        given = json.loads(call["function"]["arguments"])
    except (ValueError, RecursionError):
        return [name + ": arguments are not JSON"]
    if not isinstance(given, dict):
        return [name + ": arguments are not an object"]
    out += ["missing field " + f for f in schema["required"] if f not in given]
    if set(given) - set(schema["properties"]):
        out.append("unknown field")
    for f, rule in schema["properties"].items():
        if f in given and check.errors(rule, given[f]):
            fits = check.TYPES[rule.get("type", "string")](given[f])         # a rule with a list of values has no type: its values are texts
            seen = ", flight number in it: " + yes(re.search(r"(?<!\d)214(?!\d)", json.dumps(given[f]))) if f in ("flight", "aircraft_or_flight") else ""
            out.append("%s %s%s" % ("value outside the contract in field" if fits else "wrong type in field", f, seen))
    return ["%s: %s" % (name, x) for x in out]


def not_accepted(text, evidence):
    """Why the answer is not one with known references only, in fixed words, or None: the core of the answer check."""
    if not isinstance(text, str) or not text.strip():
        return "no text"
    named = re.findall(r"\{\{(e\d+)\}\}", text)
    if not named:
        return "no reference"
    if not set(named) <= set(evidence):
        return "a reference that is not there"
    return "a number of its own" if re.search(r"\d", re.sub(r"\{\{e\d+\}\}|SND \d+", "", text)) else None


def secrets(s):
    """Every key and every host name in the settings, of both models, in small letters. None of them may be printed."""
    return {x.lower() for p in ("PROVIDER_", "PROVIDER_FALLBACK_") for x in (s.get(p + "KEY"), urlsplit(s.get(p + "ENDPOINT", "")).hostname) if x}


def holds(text, hidden):
    return "://" in text or any(x in text.lower() for x in hidden)


def on_offer(listing, hidden):
    """The ids of the model list, without any that could hold more than a model name. hidden is from secrets()."""
    try:
        ids = [m.get("id") for m in listing["data"]]
    except (LookupError, TypeError, AttributeError):
        return "unknown"
    fine = sorted({i for i in ids if isinstance(i, str) and len(i) <= 100 and MODEL.match(i) and not holds(i, hidden)})
    left = len([i for i in ids if i not in fine]) + max(0, len(fine) - MOST_IDS)
    return (", ".join(fine[:MOST_IDS]) or "none") + (" (and %d not shown)" % left if left else "")


def finish(reply):
    """The finish_reason as a fixed word: one of the known ones, "none" or "other"."""
    try:
        word = reply["choices"][0].get("finish_reason")
    except (LookupError, TypeError, AttributeError):
        return "none"
    return "none" if word is None else word if word in FINISH else "other"


def written(text):
    """(a fixed word for text shaped like a tool call, whether its arguments are as the contract). Nothing of the text comes back."""
    if not isinstance(text, str):
        return "no", False
    text, found = text[:20000], []
    for start in re.finditer(r"[{\[]", text):                          # any JSON in it, also after a tag or inside a code fence
        try:
            value = json.JSONDecoder().raw_decode(text, start.start())[0]
        except (ValueError, RecursionError):
            continue
        for x in value if isinstance(value, list) else [value]:
            x = x.get("function") if isinstance(x, dict) and isinstance(x.get("function"), dict) else x
            if isinstance(x, dict) and isinstance(x.get("name"), str) and x["name"] in check.TOOLS:
                given = x.get("arguments", x.get("parameters"))
                found.append(valid({"function": {"name": x["name"], "arguments": given if isinstance(given, str) else json.dumps(given)}}))
    if re.search(r"<\|?/?tool_call", text):
        return "in tags", any(found)
    if found:
        return "as JSON", any(found)
    names = "|".join(map(re.escape, check.TOOLS))
    if re.search(r"\b(?:%s)\s*\(" % names, text):
        return "as code", False
    return ("tool name only" if re.search(r"\b(?:%s)\b" % names, text) else "no"), False


def elsewhere(m):
    """Something shaped like a call in a field that is not part of the agreed form."""
    if m.get("function_call"):
        return "function_call"
    return "reasoning" if any(written(m.get(n))[0] in ("in tags", "as JSON", "as code") for n in ("reasoning_content", "reasoning")) else "no"


def prompt_tokens(reply):
    """The service's own count of the prompt, as a number, or "not given". What it means is for the reader: see the top of this file."""
    u = reply.get("usage") if isinstance(reply, dict) else None
    n = u.get("prompt_tokens") if isinstance(u, dict) else None
    return str(n) if type(n) is int and 0 < n < 10_000_000 else "not given"


def look_closer(ask, status, reply, m, calls):
    """Two more requests at most, and the lines that say what was seen, not why. See the top of this file for the words.
    Returns (lines, how, m, calls, messages): the first usable call, how it came, and the messages that led to it; how is None without one."""
    lines, found = [], []

    def closer(title, how, messages=None, **choice):
        s, r, took = ask(**dict(choice, **({"messages": messages} if messages else {})))
        got, c = calls_of(r) if s == 200 else (None, None)
        hits = [x for x in c or [] if x["function"]["name"] == TOOL]
        lines.append("  %s: call %s, arguments as the contract: %s, tool-like text: %s, HTTP %s, %.1f s%s" % (
            title, yes(hits), yes(hits and all(valid(x) for x in hits)), written(got.get("content"))[0] if got else "no", s, took, form(s, got)))
        lines.extend(wrong(c))
        if hits and all(valid(x) for x in c) and not found:
            found.append((how, got, c, messages))
        return bool(found)

    def named():
        closer("tool_choice by name", "after the call by name", tool_choice={"type": "function", "function": {"name": TOOL}})

    def required():
        return closer("tool_choice required", "after the required call", tool_choice="required")

    lines += wrong(calls)
    if status != 200:
        s, r, took = ask(tools=None)
        got = calls_of(r)[0] if s == 200 else None
        lines.append("  retry without the tools: answered: %s, HTTP %s, %.1f s%s" % (yes(got is not None), s, took, form(s, got)))
        required()
    elif any(c["function"]["name"] == TOOL for c in calls):
        back = [{"role": "assistant", "content": m.get("content"), "tool_calls": calls}]
        for c in calls:
            what = problems(c)
            back.append({"role": "tool", "tool_call_id": c["id"], "content": json.dumps({"error": told(what[0]) if what else "not run, because another call was wrong"})})
        closer("after the error went back", "after the corrected call", ask.messages + back)
        named()
    else:
        word, usable = written(m.get("content"))
        lines.append("  no call: finish_reason %s, text: %s, other tool called: %s" % (finish(reply), yes((m.get("content") or "").strip()), yes(calls)))
        lines.append("  tool-like text: %s, arguments as the contract: %s, tool-like content in another field: %s, prompt tokens: %s" % (word, yes(usable), elsewhere(m), prompt_tokens(reply)))
        if not required():
            named()
    return (lines, *(found[0] if found else (None, m, calls, None)))


def wrong(calls):
    """A line for each kind of mistake in these calls."""
    return ["  wrong call: " + x for x in dict.fromkeys(p for c in calls or [] for p in problems(c))][:8]


def told(problem):
    """The same mistake in the words that the advisor sends to the model (ToolCall.java)."""
    name, _, what = problem.partition(": ")
    field = what.split(",")[0].split(" ")[-1]
    if not what:
        return "there is no such tool"
    if what == "arguments are not JSON":
        return "the arguments are not valid JSON"
    if what == "arguments are not an object":
        return "the arguments must be a JSON object"
    if what == "unknown field":
        return "this tool takes no other arguments than: " + ", ".join(check.TOOLS[name]["arguments"]["properties"])
    if what.startswith("missing field"):
        return "the argument %s is missing" % field
    return "the argument %s has a value that is not allowed. See the description of the tool" % field


def usage(reply):
    """Whether the reply counts its tokens. The reply may be any JSON: an error body can be a list or a text."""
    u = reply.get("usage") if isinstance(reply, dict) else None
    return isinstance(u, dict) and type(u.get("total_tokens")) is int


def form(status, m):
    """What a line says about a reply with HTTP 200 that is not a chat completion."""
    return ", the reply does not have the agreed form" if status == 200 and m is None else ""


def yes(b):
    return "yes" if b else "no"


def one(label, endpoint, key, model, results, hidden):
    """The findings for one model, as printed lines. True when it passes. hidden is from secrets()."""
    status, listing, _ = request("GET", endpoint + "/models", key)
    try:
        offered = yes(any(m.get("id") == model for m in listing["data"])) if status == 200 else "unknown"
    except (LookupError, TypeError, AttributeError):
        offered = "unknown"
    # The name only when the service lists it: with key and name in each other's place it would be the key.
    lines = ["%s model %s" % (label, model if offered == "yes" else "(name not shown: not in the model list)")]
    lines.append("  offered: %s (model list: HTTP %s)" % (offered, status) if isinstance(status, int) else "  offered: unknown (model list: %s)" % status)
    if status == 200:
        lines.append("  models on offer: " + on_offer(listing, hidden))

    tools = [{"type": "function", "function": {"name": t["name"], "description": t["description"], "parameters": t["arguments"]}} for t in check.TOOLS.values()]
    messages, evidence, passed = [{"role": "system", "content": INSTRUCTIONS}, {"role": "user", "content": QUESTION}], {}, False

    def ask(**other):
        body = dict({"model": model, "messages": messages, "tools": tools, "max_tokens": 800, "temperature": 0}, **other)
        return request("POST", endpoint + "/chat/completions", key, {k: v for k, v in body.items() if v is not None})
    ask.messages = messages

    status, reply, took = ask()
    m, calls = calls_of(reply) if status == 200 else (None, None)
    asked = [c for c in calls or [] if c["function"]["name"] == TOOL]
    lines.append("  tool call: %s, arguments as the contract: %s, usage: %s, HTTP %s, %.1f s%s" % (
        yes(asked), yes(asked and all(valid(c) for c in asked)), yes(usage(reply)), status, took, form(status, m)))
    how = ""                                                         # how the call came, when not by itself at the first try
    if status in (400, 422, 500, 501) or m is not None and not (calls and all(valid(c) for c in calls)):
        more, how, m, calls, led = look_closer(ask, status, reply, m, calls)
        lines += more
        messages[:] = led or messages
    for round_ in (3, 4):
        if how is None:
            break
        if not calls or not all(valid(c) for c in calls):
            break
        messages.append({"role": "assistant", "content": m.get("content"), "tool_calls": calls})
        for c in calls:
            result = results.get((c["function"]["name"], json.dumps(json.loads(c["function"]["arguments"]), sort_keys=True)))
            if result is None:
                content = {"error": "this check has no result for these arguments"}
            else:
                result = json.loads(json.dumps(result))
                for e in result["evidence"]:
                    e["evidence_id"] = "e%d" % (len(evidence) + 1)
                    evidence[e["evidence_id"]] = e
                content = {"evidence": result["evidence"]}
            messages.append({"role": "tool", "tool_call_id": c["id"], "content": json.dumps(content)})
        status, reply, took = ask()
        m, calls = calls_of(reply) if status == 200 else (None, None)
        if calls and round_ == 3:
            lines.append("  more tool calls first: %d, HTTP %s, %.1f s" % (len(calls), status, took))
            continue
        why = "more tool calls" if calls else not_accepted(m.get("content"), evidence) if m is not None else None
        good = m is not None and why is None
        lines.append("  %sanswer with references only: %s, usage: %s, HTTP %s, %.1f s%s" % (how and how + ", ", yes(good and (asked or how)), yes(usage(reply)), status, took, form(status, m)))
        if why:
            lines.append("  answer fails on: " + why)
        passed = good and bool(asked) and not how
        break
    if how != "":
        lines.append("  these are observations; the cause is not confirmed")
    passed = passed and offered == "yes"
    lines.append("  result: %s" % ("pass" if passed else "fail"))
    return passed, lines


def main():
    try:
        s = settings()
        todo = models(s)
    except Stop as e:
        print("model-check: %s. Nothing was sent." % e, file=sys.stderr)
        return 2
    results, ok = fixtures(), True
    print("model-check: %d model(s), at most 6 requests each. No key, address or reply text is printed." % len(todo))
    if len(todo) == 1:
        print("second model: not set (PROVIDER_FALLBACK_ENDPOINT and PROVIDER_FALLBACK_KEY)")
    for label, endpoint, key, model in todo:
        try:
            passed, lines = one(label, endpoint, key, model, results, secrets(s))
        except Exception:                                            # a reply nobody thought of must not stop the next model
            passed, lines = False, ["%s model" % label, "  result: fail (the check could not read a reply)"]
        print("\n".join(lines), flush=True)
        ok = ok and passed
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
