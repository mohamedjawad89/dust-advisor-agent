#!/usr/bin/env python3
"""A fake model provider for offline work: OpenAI-style chat completions over HTTPS, without streaming.

It plays the exchanges of one case in order, for up to two providers, and keeps a log that never holds a key.
Everything listens on 127.0.0.1. The keys are synthetic and the certificate is made for one run.

  fake_endpoint.py --list
  fake_endpoint.py normal              serve a case until Ctrl-C, for the application or curl to call

Python 3.9 or later and the openssl command. No other library.
"""
import argparse, http.server, json, pathlib, signal, socket, ssl, subprocess, sys, tempfile, threading

HERE = pathlib.Path(__file__).resolve().parent
KEYS = {"primary": "synthetic-primary-key-0001", "fallback": "synthetic-fallback-key-0002"}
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
                      "[v3]\nsubjectAltName=IP:127.0.0.1,DNS:localhost\nbasicConstraints=critical,CA:true\n")
    subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "2", "-config", str(config),
                    "-keyout", str(key), "-out", str(cert)], check=True, capture_output=True)
    key.chmod(0o600)
    return cert, key


def fault(body, script, step):
    """Why a request is not one the case expects, or None."""
    if body.get("stream"):
        return "streaming is not offered"
    if not isinstance(body.get("model"), str) or not isinstance(body.get("messages"), list) or not body["messages"]:
        return "model and messages are required"
    if not body.get("tools"):
        return "the tool list is missing"
    if any(w in json.dumps(body) for w in ("scenario_id", "forecast_issue", "session_epoch", "request_id", "first_evidence_id")):
        return "the model must not see the snapshot"
    asked, answered = [], []
    for m in body["messages"]:
        asked += [c["id"] for c in m.get("tool_calls") or []]
        answered += [m.get("tool_call_id")] if m.get("role") == "tool" else []
    if sorted(asked) != sorted(answered, key=str):
        return "every tool call needs exactly one tool message with its id"
    want = script[step].get("after", "user")
    if body["messages"][-1].get("role") != want:
        return "the last message must have the role " + want
    return None


class Provider:
    """One listening provider. name is primary, fallback or other-host (where a redirect points)."""

    def __init__(self, name, spec, cert, other_host=None):
        self.name, self.spec, self.other_host = name, spec, other_host
        self.step, self.log, self.lock, self.closing = 0, [], threading.Lock(), threading.Event()
        if spec.get("closed"):                                       # a port that nobody listens on
            with socket.socket() as s:
                s.bind(("127.0.0.1", 0))
                self.port = s.getsockname()[1]
            self.server = None
            return
        provider = self

        class Handler(http.server.BaseHTTPRequestHandler):
            protocol_version, timeout = "HTTP/1.1", 150

            def log_message(self, *a):
                pass

            def do_GET(self):
                provider.answer(self, None)

            def do_POST(self):
                provider.answer(self, self.rfile.read(int(self.headers.get("Content-Length") or 0)))

        class Server(http.server.ThreadingHTTPServer):
            daemon_threads = True

            def handle_error(self, request, client_address):         # a client that gives up is part of the test
                pass

        self.server = Server(("127.0.0.1", 0), Handler)
        self.port = self.server.server_address[1]
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(*map(str, cert))
        self.server.socket = context.wrap_socket(self.server.socket, server_side=True, do_handshake_on_connect=False)
        threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()

    @property
    def url(self):
        return "https://127.0.0.1:%d/v1" % self.port

    def key_seen(self, header):
        """Which key came with the request. The log gets this word, never the key."""
        for name, key in KEYS.items():
            if header == "Bearer " + key:
                return name
        return "unknown" if header else "none"

    def answer(self, h, raw):
        key = self.key_seen(h.headers.get("Authorization"))
        reply, hold = {"status": 404, "body": {"error": {"message": "not found"}}}, False
        with self.lock:
            entry = {"provider": self.name, "path": h.path, "key": key}
            script = self.spec.get("exchanges", [])
            if raw is not None and h.path == "/v1/chat/completions" and self.name != "other-host":
                if key != self.name or self.spec.get("refuses_key"):
                    # some providers repeat the key in this text; the application must not pass it on
                    reply = {"status": 401, "body": {"error": {"message": "Incorrect API key provided: %s" % (h.headers.get("Authorization") or "")[7:], "code": "invalid_api_key"}}}
                else:
                    try:
                        body = json.loads(raw)
                        why = "the case has no further exchange" if self.step >= len(script) else fault(body, script, self.step)
                    except (ValueError, KeyError, TypeError, AttributeError):
                        why = "the request is not valid"
                    if why:
                        reply = {"status": 400, "body": {"error": {"message": why, "code": "kit_unexpected_request"}}}
                    else:
                        reply = script[self.step]["respond"]
                        hold = bool(reply.get("hold"))
                        self.step += 1
            entry["status"] = "held" if hold else reply["status"]
            self.log.append(entry)
        if hold:                                                     # accept the request and never answer
            self.closing.wait(120)
            h.close_connection = True
            return
        data = json.dumps(reply["body"]).encode()
        h.send_response(reply["status"])
        for k, v in reply.get("headers", {}).items():
            h.send_header(k, v.replace("OTHER_HOST", self.other_host or ""))
        h.send_header("Content-Type", "application/json")
        h.send_header("Content-Length", str(len(data)))
        h.end_headers()
        h.wfile.write(data)

    def close(self):
        self.closing.set()
        if self.server:
            self.server.shutdown()
            self.server.server_close()


class Kit:
    """All providers of one case. Use it in a with block."""

    def __init__(self, name):
        self.name, self.case = name, load(name)

    def __enter__(self):
        self.folder = tempfile.TemporaryDirectory(prefix="model-kit-")
        cert = make_certificate(self.folder.name)
        self.cert = str(cert[0])
        self.other = Provider("other-host", {}, cert)
        self.providers = {n: Provider(n, self.case[n], cert, "https://127.0.0.1:%d" % self.other.port) for n in ("primary", "fallback")}
        return self

    def settings(self):
        """The settings an application needs, under the names used in install.env."""
        out = {}
        for n, prefix in (("primary", "ADVISOR_"), ("fallback", "ADVISOR_FALLBACK_")):
            out.update({prefix + "ENDPOINT": self.providers[n].url, prefix + "KEY": KEYS[n], prefix + "MODEL": MODELS[n]})
        return out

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
        print("Case %s: %s\nSynthetic settings, only for this run:" % (a.case, kit.case["title"]))
        for k, v in kit.settings().items():
            print("  %s=%s" % (k, v))
        print("Certificate to trust: %s\nThe case plays once. Ctrl-C stops it." % kit.cert, flush=True)
        while not stop.wait(0.2):
            pass
        print("\n" + "\n".join(json.dumps(e) for e in kit.log()))


if __name__ == "__main__":
    main()
