#!/usr/bin/env python3
"""The access check of the model service, straight to the service, with no cluster. Run it as scripts/model-check.sh.

It reads PROVIDER_ENDPOINT, PROVIDER_KEY, PROVIDER_MODEL and, when filled in, PROVIDER_FALLBACK_ENDPOINT, PROVIDER_FALLBACK_KEY
and PROVIDER_FALLBACK_MODEL from install.env at the root of this repository, and from nowhere else: not from arguments and not
from the environment. The file must belong to you and be readable by you only (chmod 600 install.env).

For each model, at most four requests:
  1  the service's model list: is the model offered
  2  one question with the tools of contracts/tools.json and the rules for the answer (INSTRUCTIONS): HTTP status, a call to flight_risk_score, arguments as the
     contract says, usage.total_tokens in the reply, seconds taken
  3  the tool result back (from contracts/fixtures/tools): does the answer use only references such as {{e1}} for its
     values; status, usage and seconds again. A fourth request only if the model asks for more tools first.

It prints those findings as fixed words and numbers, nothing else: never the key, the address, the reply text or the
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
MODEL = re.compile(r"^[A-Za-z0-9._:/-]+$")
QUESTION = "Why is SND 214 red?"
TOOL = "flight_risk_score"
WAIT = 30                                                                   # seconds for each request, to the last byte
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
        if not key and not model:                                   # the example fills in only the address
            if label == "first":
                raise Stop("PROVIDER_KEY and PROVIDER_MODEL are not filled in")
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


def references_only(text, evidence):
    """Whether the answer names known evidence and writes no number of its own: the core of the answer check."""
    if not isinstance(text, str):
        return False
    named = re.findall(r"\{\{(e\d+)\}\}", text)
    return bool(named) and set(named) <= set(evidence) and not re.search(r"\d", re.sub(r"\{\{e\d+\}\}|SND \d+", "", text))


def usage(reply):
    """Whether the reply counts its tokens. The reply may be any JSON: an error body can be a list or a text."""
    u = reply.get("usage") if isinstance(reply, dict) else None
    return isinstance(u, dict) and type(u.get("total_tokens")) is int


def form(status, m):
    """What a line says about a reply with HTTP 200 that is not a chat completion."""
    return ", the reply does not have the agreed form" if status == 200 and m is None else ""


def yes(b):
    return "yes" if b else "no"


def one(label, endpoint, key, model, results):
    """The findings for one model, as printed lines. True when it passes."""
    lines = ["%s model %s" % (label, model)]
    status, listing, _ = request("GET", endpoint + "/models", key)
    try:
        offered = yes(any(m.get("id") == model for m in listing["data"])) if status == 200 else "unknown"
    except (LookupError, TypeError, AttributeError):
        offered = "unknown"
    lines.append("  offered: %s (model list: HTTP %s)" % (offered, status) if isinstance(status, int) else "  offered: unknown (model list: %s)" % status)

    tools = [{"type": "function", "function": {"name": t["name"], "description": t["description"], "parameters": t["arguments"]}} for t in check.TOOLS.values()]
    messages, evidence, passed = [{"role": "system", "content": INSTRUCTIONS}, {"role": "user", "content": QUESTION}], {}, False
    status, reply, took = request("POST", endpoint + "/chat/completions", key, {"model": model, "messages": messages, "tools": tools, "max_tokens": 800, "temperature": 0})
    m, calls = calls_of(reply) if status == 200 else (None, None)
    asked = [c for c in calls or [] if c["function"]["name"] == TOOL]
    lines.append("  tool call: %s, arguments as the contract: %s, usage: %s, HTTP %s, %.1f s%s" % (
        yes(asked), yes(asked and all(valid(c) for c in asked)), yes(usage(reply)), status, took, form(status, m)))
    for round_ in (3, 4):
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
        status, reply, took = request("POST", endpoint + "/chat/completions", key, {"model": model, "messages": messages, "tools": tools, "max_tokens": 800, "temperature": 0})
        m, calls = calls_of(reply) if status == 200 else (None, None)
        if calls and round_ == 3:
            lines.append("  more tool calls first: %d, HTTP %s, %.1f s" % (len(calls), status, took))
            continue
        passed = bool(asked) and m is not None and not calls and references_only(m.get("content"), evidence)
        lines.append("  answer with references only: %s, usage: %s, HTTP %s, %.1f s%s" % (yes(passed), yes(usage(reply)), status, took, form(status, m)))
        break
    passed = passed and offered == "yes"
    lines.append("  result: %s" % ("pass" if passed else "fail"))
    return passed, lines


def main():
    try:
        todo = models(settings())
    except Stop as e:
        print("model-check: %s. Nothing was sent." % e, file=sys.stderr)
        return 2
    results, ok = fixtures(), True
    print("model-check: %d model(s), at most 4 requests each. No key, address or reply text is printed." % len(todo))
    if len(todo) == 1:
        print("second model: not set (PROVIDER_FALLBACK_MODEL)")
    for label, endpoint, key, model in todo:
        try:
            passed, lines = one(label, endpoint, key, model, results)
        except Exception:                                            # a reply nobody thought of must not stop the next model
            passed, lines = False, ["%s model %s" % (label, model), "  result: fail (the check could not read a reply)"]
        print("\n".join(lines), flush=True)
        ok = ok and passed
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
