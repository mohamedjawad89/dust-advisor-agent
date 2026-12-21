#!/usr/bin/env python3
"""A made-up model service for the trial of the model gateway on a cluster. Test keys only.

The question says what is to happen, so one service plays every case and nothing has to be set up again in between:
  "trial: ok"            a short answer
  "trial: tool"          a tool call, with arguments that are easy to damage on the way (TOOL_ARGUMENTS)
  "trial: tokens-<n>"    an answer that says it used n tokens
  "trial: no-usage"      an answer that does not say how many tokens it used
  "trial: status-<n>"    an error with this status, 400 to 599. Its text repeats the key that came, as some services do
  "trial: redirect"      307 to another path of this service, where an arrival is written down
  "trial: slow-<n>"      an answer after n seconds, 120 at most
  "trial: broken"        status 200 and a text that is not JSON
It listens on three ports: with the right certificate, with one of an authority that nobody knows, and with one for
another host name. A gateway that checks certificates never sends a request to the last two.

One line of JSON for each arrival goes to standard output: port, path, name of the key, what was asked, and a checksum of
messages and tools, to compare with what was sent. Never a key, a header or a text. A refused certificate gets a line too.

Settings: KEYS, a folder with one file for each key it takes, read again each time. CERTS, a folder with right/ and
other-name/, each with tls.crt and tls.key. GATEWAY_KEY_START, how keys of the gateway begin: one must never arrive here.
Python 3.9 and the openssl command. No other library.
"""
import hashlib, http.server, json, os, re, socket, ssl, subprocess, sys, tempfile, threading, time

PORTS = {"right": 8443, "unknown-authority": 8444, "other-name": 8445}
LANDED = "/trial/landed"
TOOL_ARGUMENTS = '{"b": 3, "a": 2, "text": "Zür\\u0131ch \\"x\\" \\\\ /", "list": [1, 1.50, {"z": null}], "big": 12345678901234567}'


def checksum(body):
    """Of messages and tools as values: the order of names and the spaces do not count."""
    return hashlib.sha256(json.dumps([body.get("messages"), body.get("tools")], sort_keys=True).encode()).hexdigest()[:16]


def answer(message, tokens=30):
    usage = {} if tokens is None else {"usage": {"prompt_tokens": 0, "completion_tokens": tokens, "total_tokens": tokens}}
    return {"id": "trial", "object": "chat.completion", "created": 0, "model": "trial", "choices": [
        {"index": 0, "finish_reason": "tool_calls" if "tool_calls" in message else "stop", "message": {"role": "assistant", **message}}], **usage}


def play(case, key):
    """Status, body and seconds to wait for one case, or None when there is no such case."""
    what, _, number = case.partition("-") if re.fullmatch(r"(?:tokens|status|slow)-\d{1,9}", case) else (case, "", "")
    n = int(number or 0)
    if what == "ok":
        return 200, answer({"content": "OK."}), 0
    if what == "tool":
        return 200, answer({"content": None, "tool_calls": [{"id": "call-1", "type": "function", "function": {"name": "add", "arguments": TOOL_ARGUMENTS}}]}), 0
    if what == "tokens":
        return 200, answer({"content": "OK."}, n), 0
    if case == "no-usage":
        return 200, answer({"content": "OK."}, None), 0
    if what == "status" and 400 <= n <= 599:
        return n, {"error": {"message": "made-up error, key: " + key, "code": "trial"}}, 0
    if case == "redirect":
        return 307, {}, 0
    if what == "slow" and n <= 120:
        return 200, answer({"content": "OK."}), n
    if case == "broken":
        return 200, None, 0
    return None


class Service:
    """The three ports. note gets one dict for each arrival."""

    def __init__(self, certs, keys, note, ports=PORTS, host="", gateway_key_start="sk-oai-"):
        self.keys, self.note, self.gateway_key_start, self.lock, self.count, self.servers = keys, note, gateway_key_start, threading.Lock(), 0, {}
        for port, number in ports.items():
            self.servers[port] = self.listen(port, (host, number), certs[port])

    def write(self, **line):
        with self.lock:
            self.count += 1
            self.note({"n": self.count, **line})

    def key_name(self, header):
        """The name of the file that holds this key. Anything else in the folder, such as the links of a mounted Secret, is left out."""
        for name in sorted(os.listdir(self.keys)):
            path = os.path.join(self.keys, name)
            if not name.startswith(".") and os.path.isfile(path):
                with open(path) as f:
                    key = f.read().strip()
                if key and header == "Bearer " + key:
                    return name
        return "unknown" if header else "none"

    def listen(self, port, address, cert):
        service = self
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(*cert)

        class Handler(http.server.BaseHTTPRequestHandler):
            protocol_version, timeout = "HTTP/1.1", 150

            def log_message(self, *a):
                pass

            def setup(self):
                self.request.settimeout(20)   # a connection that says nothing
                self.request = context.wrap_socket(self.request, server_side=True)
                super().setup()

            def finish(self):
                super().finish()
                self.request.close()   # the server closes only the plain connection below it

            def do_GET(self):
                self.reply(None)

            def do_POST(self):
                size = self.headers.get("Content-Length")
                if size is None or not size.isdigit() or int(size) > 1 << 24:   # chunks are not read, so say so
                    service.write(port=port, path="?", refused="no usable length")
                    self.close_connection = True
                    return self.send(411, {"error": {"message": "a length is needed"}})
                self.reply(self.rfile.read(int(size)))

            def reply(self, raw):
                header = self.headers.get("Authorization") or ""
                key = service.key_name(header)
                known = self.path in ("/v1/chat/completions", LANDED)
                line = {"port": port, "path": self.path if known else "other", "key": key, "bytes": len(raw or b"")}
                stray = [v for k, v in self.headers.items() if service.gateway_key_start in v]
                if stray or service.gateway_key_start.encode() in (raw or b""):
                    line["gateway_key"] = True   # the gateway passed its own key on
                try:
                    body = json.loads(raw or b"")
                    case = re.fullmatch(r"trial: ([a-z0-9-]{1,40})", [m for m in body["messages"] if m["role"] == "user"][-1]["content"])[1]
                    line.update(case=case if play(case, "") else "unknown", checksum=checksum(body), stream=bool(body.get("stream")))
                except (ValueError, KeyError, TypeError, IndexError, AttributeError):
                    body = case = None
                service.write(**line)
                if self.path == LANDED:
                    return self.send(200, answer({"content": "landed"}))
                if self.path != "/v1/chat/completions" or raw is None:
                    return self.send(404, {"error": {"message": "not found"}})
                if key in ("unknown", "none"):
                    return self.send(401, {"error": {"message": "the key is refused", "code": "invalid_api_key"}})
                played = play(case, header[7:]) if case else None
                if not played:
                    return self.send(400, {"error": {"message": "the question names no case of the trial"}})
                status, answered, wait = played
                time.sleep(wait)
                self.send(status, answered, {"Location": LANDED} if status == 307 else {})

            def send(self, status, body, headers={}):
                data = b"this is not JSON" if body is None else json.dumps(body).encode()
                self.send_response(status)
                for k, v in {"Content-Type": "application/json", "Content-Length": str(len(data)), **headers}.items():
                    self.send_header(k, v)
                self.end_headers()
                self.wfile.write(data)

        class Server(http.server.ThreadingHTTPServer):
            daemon_threads = True

            def handle_error(self, request, client_address):
                error = sys.exc_info()[1]
                if isinstance(error, ssl.SSLError) or isinstance(error, (ConnectionError, socket.timeout)):
                    service.write(port=port, event="the connection ended before a request")
                else:
                    service.write(port=port, event="fault: " + type(error).__name__)

        server = Server(address, Handler)
        threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.1}, daemon=True).start()
        return server

    def close(self):
        for s in self.servers.values():
            s.shutdown()
            s.server_close()


def unknown_authority(folder, host):
    """A certificate for the right host name, signed by itself."""
    cert, key = os.path.join(folder, "tls.crt"), os.path.join(folder, "tls.key")
    with open(os.path.join(folder, "openssl.cnf"), "w") as f:
        f.write("[req]\ndistinguished_name=dn\nx509_extensions=v3\nprompt=no\n[dn]\nCN=unknown authority\n[v3]\nsubjectAltName=DNS:%s\n" % host)
    subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "30", "-config", os.path.join(folder, "openssl.cnf"), "-keyout", key, "-out", cert],
                   check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return cert, key


def main():
    pair = lambda name: tuple(os.path.join(os.environ["CERTS"], name, f) for f in ("tls.crt", "tls.key"))
    folder = tempfile.mkdtemp()
    certs = {"right": pair("right"), "other-name": pair("other-name"), "unknown-authority": unknown_authority(folder, os.environ["HOST"])}
    Service(certs, os.environ["KEYS"], lambda line: print(json.dumps(line), flush=True), gateway_key_start=os.environ.get("GATEWAY_KEY_START", "sk-oai-"))
    print(json.dumps({"n": 0, "event": "ready"}), flush=True)
    threading.Event().wait()


if __name__ == "__main__":
    main()
