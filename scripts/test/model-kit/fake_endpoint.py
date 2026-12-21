#!/usr/bin/env python3
"""A fake model provider for offline work: OpenAI-style chat completions over HTTPS, without streaming.

It plays the exchanges of one case in order, for up to two providers, and refuses any request the case does not expect.
Its log holds labels, never a key, an address or text from a request. Everything listens on 127.0.0.1. The keys and the
certificate are made for one run. With memory=True there is no port and no certificate, and the same code answers.

  fake_endpoint.py --list
  fake_endpoint.py normal              serve a case until Ctrl-C, for the application or curl to call

Python 3.9 or later and the openssl command. No other library.
"""
import argparse, http.server, json, os, pathlib, re, secrets, signal, ssl, subprocess, sys, tempfile, threading

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[2] / "contracts"))
import check

KEY_START = "kit-synthetic-key-"                                     # every key starts with this, so output can be searched
MODELS = {"primary": "fake-granite-primary", "fallback": "fake-granite-fallback"}


def cases():
    return sorted(p.stem for p in (HERE / "exchanges").glob("*.json"))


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
            arguments = json.loads(c["function"]["arguments"])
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


def shows_snapshot(x, tool=False, source=False):
    """Whether x holds a snapshot field, at any depth and also inside JSON text. tool: x is what a tool message says.
    There the source of a value names its rule version, an error may name the argument it refuses, and times are results."""
    if isinstance(x, dict):
        for k, v in x.items():
            if k == "snapshot" or SNAPSHOT_NAME.search(k) and not (source and k == "rule_version"):
                return True
            if not (tool and k == "error" and isinstance(v, str) and not v.lstrip().startswith(("{", "[", '"'))) and shows_snapshot(v, tool, tool and k == "source"):
                return True
        return False
    if isinstance(x, list):
        return any(shows_snapshot(v, tool, source) for v in x)
    if not isinstance(x, str):
        return False
    try:
        inner = json.loads(x)
    except ValueError:
        inner = None
    if isinstance(inner, (dict, list, str)):
        return shows_snapshot(inner, tool, source)
    return bool(SNAPSHOT_NAME.search(x)) or not tool and any(v in x for v in SNAPSHOT_VALUES)


def leaks(body, question):
    """Whether a request shows the model any part of the snapshot. Left out: the tool list, which is compared with the
    contract, the question, which is sent word for word, and the arguments the model wrote itself."""
    if shows_snapshot({k: v for k, v in body.items() if k not in ("tools", "messages")}):
        return True
    for m in body["messages"]:
        m = json.loads(json.dumps(m))
        for c in m.get("tool_calls") or []:
            c["function"].pop("arguments", None)
        if m.get("role") == "user" and m.get("content") == question:
            m.pop("content")
        if shows_snapshot(m, m.get("role") == "tool"):
            return True
    return False


def fault(body, question, model, played):
    """Why a request is not the one the case expects next, or None. played holds the replies given so far.
    The reasons are fixed sentences: they never repeat anything from the request."""
    if body.get("stream"):
        return "streaming is not offered"
    if body.get("model") != model:
        return "the model is not the one in the settings"
    offered = {t["function"]["name"]: t["function"].get("parameters") for t in body.get("tools") or []}
    if offered != {n: t["arguments"] for n, t in check.TOOLS.items()}:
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
        by_id = {m["tool_call_id"]: json.loads(m["content"]) for m in results}
        invalid = any(tool_problem(c) for c in calls)
        for c in calls:
            got = by_id[c["id"]]
            if invalid:
                if not isinstance(got.get("error"), str) or not got["error"] or "evidence" in got:
                    return "an invalid tool call needs an error, not a result"
                continue
            want = [dict(e, evidence_id="e%d" % (number + i)) for i, e in enumerate(example(c)["result"]["evidence"], 1)]
            number += len(want)
            if not isinstance(got.get("evidence"), list) or not check.same(facts(got["evidence"]), facts(want)):
                return "a tool message does not hold the result of its call"
    if rest:
        return "there are messages after the expected ones"
    return None


class Provider:
    """One provider. name is primary, fallback or other-origin (where a redirect points)."""

    def __init__(self, name, case, keys, cert=None, other_url=""):
        self.name, self.spec, self.question, self.keys, self.other_url = name, case.get(name, {}), case["question"], keys, other_url
        self.played, self.log, self.lock, self.closing = [], [], threading.Lock(), threading.Event()
        self.server = None
        self.url = "https://%s.memory/v1" % name
        if not cert:
            return
        if self.spec.get("closed"):                                  # port 1: nobody listens, and the system never hands it to another program
            self.url = "https://127.0.0.1:1/v1"
            return
        provider = self

        class Handler(http.server.BaseHTTPRequestHandler):
            protocol_version, timeout = "HTTP/1.1", 150

            def log_message(self, *a):
                pass

            def do_GET(self):
                provider.send(self, None)

            def do_POST(self):
                provider.send(self, self.rfile.read(int(self.headers.get("Content-Length") or 0)))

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
                if key != self.name or self.spec.get("refuses_key"):
                    # some providers repeat the key in this text; the application must not pass it on
                    reply = {"status": 401, "body": {"error": {"message": "Incorrect API key provided: %s" % (header or "")[7:], "code": "invalid_api_key"}}}
                else:
                    try:
                        text = raw.decode()
                        why = "a key is in the request body" if any(k in text for k in self.keys.values()) else \
                            "the case has no further exchange" if len(self.played) >= len(script) else \
                            fault(json.loads(text), self.question, MODELS[self.name], self.played)
                    except (ValueError, KeyError, TypeError, AttributeError):
                        why = "the request is not valid"
                    if why:
                        reply = {"status": 400, "body": {"error": {"message": why, "code": "kit_unexpected_request"}}}
                    else:
                        reply = script[len(self.played)]
                        self.played.append(reply)
            entry = {"provider": self.name, "route": "chat" if chat else "other", "key": key, "status": "held" if reply.get("hold") else reply["status"]}
            self.log.append(dict(entry, refused=why) if why else entry)
        return reply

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


class Kit:
    """All providers of one case. Use it in a with block. The case is a name, or a dict of the same form."""

    def __init__(self, case, memory=False):
        self.case, self.memory = load(case) if isinstance(case, str) else case, memory
        self.keys = {n: KEY_START + n + "-" + secrets.token_hex(12) for n in MODELS}

    def __enter__(self):
        self.folder = tempfile.TemporaryDirectory(prefix="model-kit-")
        cert = None if self.memory else make_certificate(self.folder.name)
        self.cert = str(cert[0]) if cert else None
        self.other = Provider("other-origin", self.case, self.keys, cert)
        self.providers = {n: Provider(n, self.case, self.keys, cert, self.other.url[:-3]) for n in MODELS}
        return self

    def settings(self):
        """The settings an application needs, under the names used in install.env."""
        out = {}
        for n, prefix in (("primary", "ADVISOR_"), ("fallback", "ADVISOR_FALLBACK_")):
            out.update({prefix + "ENDPOINT": self.providers[n].url, prefix + "KEY": self.keys[n], prefix + "MODEL": MODELS[n]})
        return out

    def write_settings(self):
        """The settings in a private file, because a key must not be printed."""
        path = pathlib.Path(self.folder.name) / "settings.env"
        with os.fdopen(os.open(str(path), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as f:
            f.writelines("%s=%s\n" % x for x in self.settings().items())
        return str(path)

    def log(self):
        return [e for p in list(self.providers.values()) + [self.other] for e in p.log]

    def __exit__(self, *a):
        for p in list(self.providers.values()) + [self.other]:
            p.close()
        self.folder.cleanup()


def main():
    p = argparse.ArgumentParser(description="Serve one case of the fake model provider.")
    p.add_argument("case", nargs="?", choices=cases())
    p.add_argument("--list", action="store_true")
    a = p.parse_args()
    if a.list or not a.case:
        for n in cases():
            print("%-24s %s" % (n, load(n)["title"]))
        return
    stop = threading.Event()                                         # Ctrl-C or a plain kill ends it cleanly
    for s in (signal.SIGINT, signal.SIGTERM):
        signal.signal(s, lambda *_: stop.set())
    with Kit(a.case) as kit:
        print("Case %s: %s\nSettings, with synthetic keys for this run only: %s" % (a.case, kit.case["title"], kit.write_settings()))
        print("Certificate to trust: %s\nThe case plays once. Ctrl-C stops it and removes both files." % kit.cert, flush=True)
        while not stop.wait(0.2):
            pass
        print("\n" + "\n".join(json.dumps(e) for e in kit.log()))


if __name__ == "__main__":
    main()
