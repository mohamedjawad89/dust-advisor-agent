#!/usr/bin/env python3
"""A fake model provider for offline work: OpenAI-style chat completions over HTTPS, without streaming.

It plays the exchanges of one case in order, for up to two models, and refuses any request the case does not expect. Each
model has its own provider, or both share one address and one key, as behind a gateway, and the name in the request picks one.
Its log holds labels, never a key, an address or text from a request. Everything listens on 127.0.0.1. The keys and the
certificate are made for one run. With memory=True there is no port and no certificate, and the same code answers.

  fake_endpoint.py --list
  fake_endpoint.py normal              serve a case until Ctrl-C, for the application or curl to call
  fake_endpoint.py normal --shared     the same case with one address and one key for both models

Python 3.9 or later and the openssl command. No other library.
"""
import argparse, http.server, json, os, pathlib, re, secrets, signal, ssl, subprocess, sys, tempfile, threading

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[2] / "contracts"))
import check

KEY_START = "kit-synthetic-key-"                                     # every key starts with this, so output can be searched
MODELS = {"primary": "fake-granite-primary", "fallback": "fake-granite-fallback"}


def cases(shared=False):
    """The names of all cases, or of those that can be played at one shared address: a closed port cannot."""
    names = sorted(p.stem for p in (HERE / "exchanges").glob("*.json"))
    return [n for n in names if not any((load(n).get(m) or {}).get("closed") for m in MODELS)] if shared else names


def load(name):
    return json.loads((HERE / "exchanges" / (name + ".json")).read_text())


def make_certificate(folder):
    """A certificate for 127.0.0.1, valid for two days. A client must be told to trust it."""
    cert, key = pathlib.Path(folder) / "cert.pem", pathlib.Path(folder) / "tls-key.pem"
    config = pathlib.Path(folder) / "openssl.cnf"
    config.write_text("[req]\ndistinguished_name=dn\nx509_extensions=v3\nprompt=no\n[dn]\nCN=fake model endpoint\n"
                      "[v3]\nsubjectAltName=IP:127.0.0.1,DNS:localhost\nbasicConstraints=critical,CA:true\n"
                      "keyUsage=critical,digitalSignature,keyCertSign\nsubjectKeyIdentifier=hash\n")
    subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "2", "-config", str(config),
                    "-keyout", str(key), "-out", str(cert)], check=True, capture_output=True)
    key.chmod(0o600)
    return cert, key


def examples():
    """The tool results of the contract, by tool and arguments. For the calls the cases make, all are at 11:00."""
    out = {}
    for p in sorted((HERE.parents[2] / "contracts/fixtures/tools").glob("*.json")):
        d = json.loads(p.read_text())
        out.setdefault((d["request"]["tool"], json.dumps(d["request"]["arguments"], sort_keys=True)), d)
    return out


EXAMPLES = examples()


def parse(text):
    """JSON from a request. A name given twice is refused: json.loads would keep the last value and hide the first."""
    def once(pairs):
        if len(dict(pairs)) != len(pairs):
            raise ValueError("a name is given twice")
        return dict(pairs)
    return json.loads(text, object_pairs_hook=once)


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


def example(call):
    return EXAMPLES[(call["function"]["name"], json.dumps(json.loads(call["function"]["arguments"]), sort_keys=True))]


def called(message):
    """The calls of a message. Arguments are compared as values, so spaces and order of names do not matter."""
    out = []
    for c in message.get("tool_calls") or []:
        try:
            arguments = parse(c["function"]["arguments"])
        except ValueError:
            arguments = c["function"]["arguments"]
        out.append((c["id"], c["function"]["name"], arguments))
    return out


def facts(evidence):
    """What a tool message must say about each value: which one, about what, where and when."""
    return [[e.get(k) for k in ("evidence_id", "subject", "field", "value", "unit", "valid_time", "airport")] for e in evidence]


SNAPSHOT = list(check.SCHEMA["$defs"]["snapshot"]["properties"]) + ["first_evidence_id"]
# the names as written in JSON, with dashes or in camel case; not as two plain words, which a sentence may well hold
SNAPSHOT_NAME = re.compile("(?<![a-z])(%s)(?![a-z])" % "|".join(n.replace("_", "[_-]?") for n in SNAPSHOT), re.I)
# the values that cannot be anything else; "1.0" or an epoch of 1 could be
SNAPSHOT_VALUES = {d["request"]["snapshot"][n] for d in EXAMPLES.values() for n in ("scenario_id", "replay_time", "forecast_issue", "request_id")}


SNAPSHOT_IDS = {d["request"]["snapshot"][n] for d in EXAMPLES.values() for n in ("scenario_id", "request_id")}


def shows_snapshot(x, values=SNAPSHOT_VALUES):
    """Whether x holds the name of a snapshot field or one of the values, at any depth and also inside JSON text."""
    if isinstance(x, dict):
        return any(shows_snapshot(k, values) or shows_snapshot(v, values) for k, v in x.items())
    if isinstance(x, list):
        return any(shows_snapshot(v, values) for v in x)
    if not isinstance(x, str):
        return False
    try:
        inner = parse(x)
    except ValueError:
        inner = None
    if isinstance(inner, (dict, list, str)):
        return shows_snapshot(inner, values)
    plain = re.sub(r"\\+[nrtbf]", " ", re.sub(r"\\+u005f", "_", x, flags=re.I))   # escapes of JSON in the middle of a sentence
    return any(t == "snapshot" or SNAPSHOT_NAME.search(t) or any(v in t for v in values) for t in (x, plain))


def tool_message_shows_snapshot(got, calls, want):
    """The same for the content of a tool message, with two exceptions, each only in its own place:
    the rule version in the source of a value, when the contract has it there, and in an error the bare name of a
    snapshot field that the model used as an argument. Times are results here, so only the ids count as values."""
    got = json.loads(json.dumps(got))
    if isinstance(got.get("evidence"), list):
        for e, w in zip(got["evidence"], want):
            version = w["source"].get("rule_version")
            if version and isinstance(e, dict) and isinstance(e.get("source"), dict) and e["source"].get("rule_version") == version:
                del e["source"]["rule_version"]
    if isinstance(got.get("error"), str):
        error = got.pop("error")
        for name in {k for _, _, arguments in calls if isinstance(arguments, dict) for k in arguments if SNAPSHOT_NAME.fullmatch(k)}:
            # bare: not the name in a JSON object, and no value after it
            error = re.sub(r"""(?<![a-z])%s(?![a-z])(?!["'\\]+\s*[:=])(?![\s"'\\:=(]*\w*\d)""" % re.escape(name), "", error, flags=re.I)
        if shows_snapshot(error):
            return True
    return shows_snapshot(got, SNAPSHOT_IDS)


def leaks(body, question):
    """Whether a request shows the model any part of the snapshot. Left out: the tool list, which is compared with the
    contract, the question, which is sent word for word, the arguments the model wrote itself, and the content of tool
    messages, which fault() checks next to the call it belongs to."""
    if shows_snapshot({k: v for k, v in body.items() if k not in ("tools", "messages")}):
        return True
    for m in body["messages"]:
        m = json.loads(json.dumps(m))
        for c in m.get("tool_calls") or []:
            c["function"].pop("arguments", None)
        if m.get("role") == "tool" or m.get("role") == "user" and m.get("content") == question:
            m.pop("content")
        if shows_snapshot(m):
            return True
    return False


def offers_contract(tools):
    """Whether the tool list is that of the contract: names, descriptions and arguments, and nothing else but "strict"."""
    offered = []
    for t in tools or []:
        f = dict(t["function"])
        if not isinstance(f.pop("strict", False), bool):
            return False
        offered.append(dict(t, function=f))
    want = [{"type": "function", "function": {k: t[k] for k in ("name", "description")}} for t in check.TOOLS.values()]
    for w in want:
        w["function"]["parameters"] = check.TOOLS[w["function"]["name"]]["arguments"]
    return sorted(offered, key=lambda t: t["function"]["name"]) == sorted(want, key=lambda t: t["function"]["name"])


def fault(body, question, model, played):
    """Why a request is not the one the case expects next, or None. played holds the replies given so far.
    The reasons are fixed sentences: they never repeat anything from the request."""
    if body.get("stream"):
        return "streaming is not offered"
    if body.get("model") != model:
        return "the model is not the one in the settings"
    if not offers_contract(body.get("tools")):
        return "the tools are not those of the contract"
    if leaks(body, question):
        return "the model must not see the snapshot"
    messages = list(body["messages"])
    while messages and messages[0].get("role") == "system":
        if question in json.dumps(messages.pop(0), ensure_ascii=False):
            return "a system message must not hold text the user typed"
    if not messages or messages[0].get("role") != "user" or messages[0].get("content") != question:
        return "the first message is not the question"
    rest, number = messages[1:], 0
    if not played and rest:
        return "a provider starts with the question alone"
    for reply in played:
        said = reply["body"]["choices"][0]["message"]
        calls = said.get("tool_calls") or []
        if not rest or rest[0].get("role") != "assistant" or called(rest[0]) != called(said) or (rest[0].get("content") or None) != (said.get("content") or None):
            return "the history is not the conversation so far"
        if not calls:                                                # asked again after an answer: the check rejected it
            why, rest = rest[1] if len(rest) > 1 else {}, rest[2:]
            if why.get("role") != "user" or not isinstance(why.get("content"), str) or not why["content"].strip() or question in why["content"]:
                return "a rejected answer needs one user message with the reason"
            continue
        results, rest = rest[1:1 + len(calls)], rest[1 + len(calls):]
        if [m.get("role") for m in results] != ["tool"] * len(calls) or {m.get("tool_call_id") for m in results} != {c["id"] for c in calls}:
            return "every tool call needs exactly one tool message with its id"
        by_id = {m["tool_call_id"]: parse(m["content"]) for m in results}
        invalid = any(tool_problem(c) for c in calls)
        for c in calls:
            got = by_id[c["id"]]
            want = [] if invalid else [dict(e, evidence_id="e%d" % (number + i)) for i, e in enumerate(example(c)["result"]["evidence"], 1)]
            if tool_message_shows_snapshot(got, called(said) if invalid else [], want):
                return "the model must not see the snapshot"
            if invalid:
                if not isinstance(got.get("error"), str) or not got["error"] or "evidence" in got:
                    return "an invalid tool call needs an error, not a result"
                continue
            number += len(want)
            if not isinstance(got.get("evidence"), list) or not check.same(facts(got["evidence"]), facts(want)):
                return "a tool message does not hold the result of its call"
    if rest:
        return "there are messages after the expected ones"
    return None


class Endpoint:
    """One address. receive() says what it answers."""

    def __init__(self, name, cert=None, other_url="", closed=False):
        self.other_url, self.closed, self.closing, self.server = other_url, closed, threading.Event(), None
        self.url = "https://%s.memory/v1" % name
        if not cert:
            return
        if closed:                                                   # port 1: nobody listens, and the system never hands it to another program
            self.url = "https://127.0.0.1:1/v1"
            return
        endpoint = self

        class Handler(http.server.BaseHTTPRequestHandler):
            protocol_version, timeout = "HTTP/1.1", 150

            def log_message(self, *a):
                pass

            def do_GET(self):
                endpoint.send(self, None)

            def do_POST(self):
                endpoint.send(self, self.rfile.read(int(self.headers.get("Content-Length") or 0)))

        class Server(http.server.ThreadingHTTPServer):
            daemon_threads = True

            def handle_error(self, request, client_address):         # a client that gives up is part of the test
                pass

        self.server = Server(("127.0.0.1", 0), Handler)
        self.url = "https://127.0.0.1:%d/v1" % self.server.server_address[1]
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(*map(str, cert))
        self.server.socket = context.wrap_socket(self.server.socket, server_side=True, do_handshake_on_connect=False)
        threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()

    def send(self, h, raw):
        reply = self.receive(h.path, h.headers.get("Authorization"), raw)
        if self.closing.wait(120 if reply.get("hold") else reply.get("wait_seconds", 0)) or reply.get("hold"):
            h.close_connection = True                                # accepted, and never answered
            return
        data = json.dumps(reply["body"]).encode()
        h.send_response(reply["status"])
        for k, v in reply.get("headers", {}).items():
            h.send_header(k, v.replace("OTHER_ORIGIN", self.other_url))
        h.send_header("Content-Type", "application/json")
        h.send_header("Content-Length", str(len(data)))
        h.end_headers()
        if reply.get("body_seconds"):                                # a few bytes at a time, never a long silence
            size = max(1, len(data) // 200)
            for i in range(0, len(data), size):
                h.wfile.write(data[i:i + size])
                if self.closing.wait(reply["body_seconds"] * size / len(data)):
                    return
        else:
            h.wfile.write(data)

    def close(self):
        self.closing.set()
        if self.server:
            self.server.shutdown()
            self.server.server_close()


class Provider(Endpoint):
    """One model. name is primary, fallback or other-origin (where a redirect points). own names the key that belongs to it."""

    def __init__(self, name, case, keys, own, cert=None, other_url="", arrived=None):
        self.arrived = [] if arrived is None else arrived              # the log of all providers together, in the order of arrival
        self.name, self.spec, self.question, self.keys, self.own = name, case.get(name) or {}, case["question"], keys, own
        self.played, self.log, self.lock = [], [], threading.Lock()
        super().__init__(name, cert, other_url, bool(self.spec.get("closed")))

    def key_seen(self, header):
        """Which key came with the request. The log gets this word, never the key."""
        for name, key in self.keys.items():
            if header == "Bearer " + key:
                return name
        return "unknown" if header else "none"

    def receive(self, path, header, raw):
        """The reply to one request, over a socket or in memory. raw is None for anything but a POST."""
        chat, key, why = raw is not None and path == "/v1/chat/completions", self.key_seen(header), None
        reply = {"status": 404, "body": {"error": {"message": "not found"}}}
        with self.lock:
            script = self.spec.get("exchanges", [])
            if chat and self.name != "other-origin":
                refuses = key != self.own or self.spec.get("refuses_key")
                try:
                    text = raw.decode()
                    # also checked when the key is refused: the request must be the right one all the same
                    why = "a key is in the request body" if any(k in text for k in self.keys.values()) else \
                        "the case has no further exchange" if len(self.played) >= len(script) and not refuses else \
                        fault(parse(text), self.question, MODELS[self.name], self.played)
                except (ValueError, KeyError, TypeError, AttributeError):
                    why = "the request is not valid"
                if refuses:
                    # some providers repeat the key in this text; the application must not pass it on
                    reply = {"status": 401, "body": {"error": {"message": "Incorrect API key provided: %s" % (header or "")[7:], "code": "invalid_api_key"}}}
                elif why:
                    reply = {"status": 400, "body": {"error": {"message": why, "code": "kit_unexpected_request"}}}
                else:
                    reply = script[len(self.played)]
                    self.played.append(reply)
                    if reply.get("repeats_upstream_key"):             # the gateway took our key, and the service behind it refused the gateway's
                        reply = {"status": reply["status"], "body": {"error": {"message": "Incorrect API key provided: " + self.keys["upstream"], "code": "invalid_api_key"}}}
            entry = {"provider": self.name, "route": "chat" if chat else "other", "key": key, "status": "held" if reply.get("hold") else reply["status"]}
            self.log.append(dict(entry, refused=why) if why else entry)
            self.arrived.append(self.log[-1])
        return reply


class Gateway(Endpoint):
    """One address for both models. The name in the request picks the model, and nothing else does."""

    def __init__(self, models, cert=None, other_url=""):
        self.models = models
        super().__init__("gateway", cert, other_url)

    def receive(self, path, header, raw):
        try:
            name = parse((raw or b"").decode())["model"]
        except (ValueError, KeyError, TypeError):
            name = None
        # a name that nobody has goes to the first model, which refuses it and logs why
        return next((p for p in self.models if MODELS[p.name] == name), self.models[0]).receive(path, header, raw)


class Kit:
    """All providers of one case. Use it in a with block. The case is a name, or a dict of the same form.
    shared gives both models one address and one key. A case can ask for that itself."""

    def __init__(self, case, memory=False, shared=False):
        self.case, self.memory = load(case) if isinstance(case, str) else case, memory
        self.shared = shared or bool(self.case.get("shared"))
        # upstream is the key a gateway would use at the service behind it: the application never gets it, and must not show it
        self.keys = {n: KEY_START + n + "-" + secrets.token_hex(12) for n in (["shared"] if self.shared else list(MODELS)) + ["upstream"]}

    def own(self, name):
        """The name of the key that belongs to a model."""
        return "shared" if self.shared else name

    def __enter__(self):
        self.folder = tempfile.TemporaryDirectory(prefix="model-kit-")
        cert = None if self.memory else make_certificate(self.folder.name)
        self.cert = str(cert[0]) if cert else None
        self.arrived = []
        self.other = Provider("other-origin", self.case, self.keys, None, cert, arrived=self.arrived)
        self.providers = {n: Provider(n, self.case, self.keys, self.own(n), None if self.shared else cert, self.other.url[:-3], self.arrived) for n in MODELS}
        self.endpoints = [Gateway(list(self.providers.values()), cert, self.other.url[:-3])] if self.shared else list(self.providers.values())
        return self

    def settings(self):
        """The settings the application gets. A case with "fallback": null has no second model, so there are none for it."""
        out = {}
        for n, prefix in (("primary", "ADVISOR_"), ("fallback", "ADVISOR_FALLBACK_")):
            if self.case.get(n) is not None:
                out.update({prefix + "ENDPOINT": (self.endpoints[0] if self.shared else self.providers[n]).url, prefix + "KEY": self.keys[self.own(n)], prefix + "MODEL": MODELS[n]})
        return out

    def write_settings(self):
        """The settings in a private file, because a key must not be printed."""
        path = pathlib.Path(self.folder.name) / "settings.env"
        with os.fdopen(os.open(str(path), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as f:
            f.writelines("%s=%s\n" % x for x in self.settings().items())
        return str(path)

    def log(self):
        """Every request, in the order of arrival."""
        return list(self.arrived)

    def __exit__(self, *a):
        for p in self.endpoints + [self.other]:
            p.close()
        self.folder.cleanup()


def main():
    p = argparse.ArgumentParser(description="Serve one case of the fake model provider.")
    p.add_argument("case", nargs="?", choices=cases())
    p.add_argument("--list", action="store_true")
    p.add_argument("--shared", action="store_true", help="one address and one key for both models, as behind a gateway")
    a = p.parse_args()
    if a.list or not a.case:
        for n in cases():
            print("%-24s %s" % (n, load(n)["title"]))
        return
    if a.shared and a.case not in cases(True):
        p.error("this case needs two addresses")
    stop = threading.Event()                                         # Ctrl-C or a plain kill ends it cleanly
    for s in (signal.SIGINT, signal.SIGTERM):
        signal.signal(s, lambda *_: stop.set())
    with Kit(a.case, shared=a.shared) as kit:
        print("Case %s: %s\nSettings, with synthetic keys for this run only: %s" % (a.case, kit.case["title"], kit.write_settings()))
        print("Certificate to trust: %s\nThe case plays once. Ctrl-C stops it and removes both files." % kit.cert, flush=True)
        while not stop.wait(0.2):
            pass
        print("\n" + "\n".join(json.dumps(e) for e in kit.log()))


if __name__ == "__main__":
    main()
