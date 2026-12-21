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
The two questions of gitops/platform/model/model-key.py work too: they are the cases ok and add.
It listens on three ports: with the right certificate, with one of an authority that nobody knows, and with one for
another host name. A gateway that checks certificates never sends a request to the last two.

The log on standard output, one JSON object on each line, numbered without a gap:
  arrival      a request whose first line and headers were read, with an id. Written before the body is read, so nothing
               that happens later can hide it. Only these lines are counted
  outcome      exactly one for each arrival: the status that was sent, what was asked, and a checksum of messages and tools to
               compare with what was sent, or why there is none
  connection   one that brought no request, or broke between two: a refused certificate, for example, with OpenSSL's word for it
  fault        something this service did not expect
Never a key, a header, an address or a text. merge() puts the lines together and says whether they are complete.

Settings: KEYS, a folder with the keys it takes in the files first and second, read once for each request. CERTS, a folder with right/ and
other-name/, each with tls.crt and tls.key. GATEWAY_KEY_START, how keys of the gateway begin: one must never arrive here.
model_service.py --ready ends with 0 when all three ports of this computer are open (Linux only).
Python 3.9 and the openssl command. No other library.
"""
import hashlib, http.server, io, json, os, re, socket, ssl, subprocess, sys, tempfile, threading, time

PORTS = {"right": 8443, "unknown-authority": 8444, "other-name": 8445}
LANDED = "/trial/landed"
PATHS = {"/v1/chat/completions": "chat", LANDED: "landed"}
KEY_NAMES = ("first", "second")
QUESTIONS = {"Say OK.": "ok", "Use the tool to add 2 and 3.": "add"}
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
    if case in ("tool", "add"):
        arguments = TOOL_ARGUMENTS if case == "tool" else '{"a": 2, "b": 3}'
        return 200, answer({"content": None, "tool_calls": [{"id": "call-1", "type": "function", "function": {"name": "add", "arguments": arguments}}]}), 0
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


def merge(lines):
    """The arrivals in their order, each with its outcome, and what makes the log incomplete. With anything in the second
    list a count proves nothing."""
    arrivals, wrong = {}, []
    for i, line in enumerate(lines):
        if line["n"] != i:
            wrong.append("line %d is missing" % i)
            break
        if line["what"] == "arrival":
            arrivals[line["id"]] = dict(line)
        elif line["what"] == "outcome":
            if "outcome" in arrivals.get(line["id"], {"outcome": 0}):
                wrong.append("an outcome without its arrival, or a second one: %d" % line["id"])
            else:
                arrivals[line["id"]]["outcome"] = {k: v for k, v in line.items() if k not in ("n", "what", "id")}
        elif line["what"] == "fault" or line.get("unclear"):
            wrong.append(line["how"])
    if not lines or lines[0]["what"] != "ready":
        wrong.append("the start is missing")
    wrong += ["no outcome of request %d" % i for i, a in arrivals.items() if "outcome" not in a]
    return list(arrivals.values()), wrong


def listening(tables):
    """The local ports that are open, from the text of /proc/net/tcp and tcp6. 0A is the state LISTEN."""
    rows = [line.split() for text in tables for line in text.splitlines()[1:]]
    return {int(row[1].rsplit(":", 1)[1], 16) for row in rows if len(row) > 3 and row[3] == "0A"}


class Counted(socket.SocketIO):
    """The incoming side of a connection. got is the number of bytes that came."""
    got = 0

    def readinto(self, buffer):
        n = super().readinto(buffer)
        self.got += n or 0
        return n


class Service:
    """The three ports. note gets the lines of the log."""

    def __init__(self, certs, keys, note, ports=PORTS, host="", gateway_key_start="sk-oai-", patience=20):
        self.keys, self.note, self.gateway_key_start, self.patience = keys, note, gateway_key_start, patience
        self.lock, self.lines, self.arrivals, self.servers = threading.Lock(), 0, 0, {}
        self.write("ready")
        for port, number in ports.items():
            self.servers[port] = self.listen(port, (host, number), certs[port])

    def write(self, what, **line):
        with self.lock:
            if what == "arrival":
                self.arrivals += 1
                line["id"] = self.arrivals
            self.note({"n": self.lines, "what": what, **line})
            self.lines += 1
            return line.get("id")

    def key_name(self, header):
        """Which key came. An error when a key file is there and cannot be read, or when there is none at all."""
        names = [name for name in KEY_NAMES if os.path.lexists(os.path.join(self.keys, name))]
        if not names:
            raise FileNotFoundError
        for name in names:
            with open(os.path.join(self.keys, name)) as f:
                key = f.read().strip()
            if key and header == "Bearer " + key:
                return name
        return "unknown" if header else "none"

    def listen(self, port, address, cert):
        service = self
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(*cert)

        def reason(error):   # a fixed word of OpenSSL, such as TLSV1_ALERT_UNKNOWN_CA, or the kind of error
            word = getattr(error, "reason", None)
            return {"reason": word if isinstance(word, str) and re.fullmatch(r"[A-Z0-9_ ]{1,80}", word) else type(error).__name__}

        class Handler(http.server.BaseHTTPRequestHandler):
            protocol_version, id, seen, strange = "HTTP/1.1", None, 0, False

            def log_message(self, *a):
                pass

            def setup(self):
                self.request.settimeout(service.patience)   # for a connection that says nothing
                try:
                    self.request = context.wrap_socket(self.request, server_side=True)
                except OSError as error:
                    service.write("connection", port=port, how="handshake failed", **reason(error))
                    raise
                super().setup()
                self.incoming = Counted(self.request, "r")
                self.rfile = io.BufferedReader(self.incoming)

            def handle(self):
                try:
                    super().handle()
                except OSError as error:   # in the first line or the headers of a request. Later ones are caught in answer()
                    service.write("connection", port=port, how="broke before a request" if not self.seen else "broke after a request", **reason(error))
                else:
                    if not self.seen and self.incoming.got:
                        service.write("connection", port=port, how="ended inside the first line", unclear=True)
                    elif not self.seen:
                        service.write("connection", port=port, how="ended without a request")

            def finish(self):
                try:
                    super().finish()
                finally:
                    self.request.close()   # the server closes only the plain connection below it

            def parse_request(self):
                self.id = None
                try:
                    good = super().parse_request()
                except OSError as error:
                    if self.id is None:   # part of a request came: neither an arrival nor none
                        service.write("connection", port=port, how="broke inside the headers", unclear=True, **reason(error))
                    else:
                        service.write("outcome", id=self.id, reason="the answer could not be sent")
                    self.seen += 1
                    self.close_connection = True
                    return False
                if good:
                    self.arrive()
                else:
                    self.not_http()
                return good

            def not_http(self):
                if not self.strange:
                    self.seen, self.strange = self.seen + 1, True
                    service.write("connection", port=port, how="not a request of HTTP", unclear=True)
                self.close_connection = True

            def send_error(self, *a, **kw):   # the library calls it, for example for a first line that is too long
                self.not_http()
                super().send_error(*a, **kw)

            def handle_expect_100(self):   # answers in the middle of parse_request
                self.arrive()
                return super().handle_expect_100()

            def arrive(self):
                if self.id is None:
                    self.seen += 1
                    try:   # once for each request: what the log says is also what decides, whatever happens to the files meanwhile
                        self.key = service.key_name(self.headers.get("Authorization") or "")
                    except Exception:
                        self.key = "not read"
                    line = {"port": port, "method": self.command if self.command in ("GET", "POST", "HEAD") else "other", "path": PATHS.get(self.path, "other"), "key": self.key}
                    if service.gateway_key_start in self.requestline or any(service.gateway_key_start in k + v for k, v in self.headers.items()):
                        line["gateway_key"] = True   # the gateway passed its own key on
                    self.id = service.write("arrival", **line)
                    if self.key == "not read":
                        service.write("fault", port=port, how="the keys could not be read")

            def __getattr__(self, name):   # every method has its body read and gets an answer
                if name.startswith("do_"):
                    return self.answer
                raise AttributeError(name)

            def answer(self):
                line = {}
                try:
                    status, body, headers = self.decide(line)
                    if status:
                        line["status"] = status
                        self.send(status, body, headers)
                except OSError:
                    line["reason"] = "the answer could not be sent"
                    self.close_connection = True
                except Exception as error:   # its text could hold a key
                    line["reason"] = "fault: " + type(error).__name__
                    service.write("fault", port=port, how=type(error).__name__)
                    self.close_connection = True
                service.write("outcome", id=self.id, **line)

            def body(self):
                """The body, or None when it cannot be read as a whole. Then the connection ends: what follows is not a request."""
                sizes = self.headers.get_all("Content-Length") or []
                if self.headers.get("Transfer-Encoding") or len(sizes) > 1 or not all(re.fullmatch(r"[0-9]{1,8}", n) for n in sizes) or (self.command == "POST" and not sizes):
                    return "no usable length", None
                size, raw = int((sizes or [0])[0]), b""
                if size > 1 << 24:
                    return "too long", None
                try:
                    while len(raw) < size:
                        part = self.rfile.read1(size - len(raw))
                        if not part:
                            break
                        raw += part
                except OSError:
                    pass
                return ("the body is incomplete", None) if len(raw) < size else ("", raw)

            def decide(self, line):
                """Status, body and headers of the answer. Status None: no answer. What there is to say goes into line."""
                problem, raw = self.body()
                if problem:
                    line["reason"], self.close_connection = problem, True
                    return (None if "incomplete" in problem else 411 if "length" in problem else 413), {"error": {"message": problem}}, {}
                line["bytes"] = len(raw)
                if service.gateway_key_start.encode() in raw:
                    line["gateway_key"] = True
                case = None
                try:
                    body = json.loads(raw)
                    question = [m for m in body["messages"] if m["role"] == "user"][-1]["content"]
                    case = QUESTIONS.get(question) or re.fullmatch(r"trial: ([a-z0-9-]{1,40})", question)[1]
                    line.update(case=case if play(case, "") else "unknown", checksum=checksum(body), stream=bool(body.get("stream")))
                except (ValueError, KeyError, TypeError, IndexError, AttributeError):
                    pass
                if PATHS.get(self.path) == "landed":
                    return 200, answer({"content": "landed"}), {}
                if PATHS.get(self.path) != "chat" or self.command != "POST":
                    return 404, {"error": {"message": "not found"}}, {}
                if self.key == "not read":
                    line["reason"] = "the keys could not be read"
                    return 500, {"error": {"message": line["reason"]}}, {}
                if self.key not in KEY_NAMES:
                    return 401, {"error": {"message": "the key is refused", "code": "invalid_api_key"}}, {}
                played = play(case, self.headers["Authorization"][7:]) if case else None
                if not played:
                    return 400, {"error": {"message": "the question names no case of the trial"}}, {}
                time.sleep(played[2])
                return played[0], played[1], {"Location": LANDED} if played[0] == 307 else {}

            def send(self, status, body, headers):
                data = b"this is not JSON" if body is None else json.dumps(body).encode()
                self.send_response(status)
                for k, v in {"Content-Type": "application/json", "Content-Length": str(len(data)), **headers}.items():
                    self.send_header(k, v)
                if self.close_connection:
                    self.send_header("Connection", "close")
                self.end_headers()
                if self.command != "HEAD":
                    self.wfile.write(data)

        class Server(http.server.ThreadingHTTPServer):
            daemon_threads = True

            def handle_error(self, request, client_address):
                error = sys.exc_info()[1]
                if not isinstance(error, OSError):   # those are written where they happen
                    service.write("fault", port=port, how=type(error).__name__)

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
    if sys.argv[1:] == ["--ready"]:
        tables = []
        for name in ("/proc/net/tcp", "/proc/net/tcp6"):
            if os.path.exists(name):   # the second one is missing on a computer without IPv6
                with open(name) as f:
                    tables.append(f.read())
        sys.exit(0 if set(PORTS.values()) <= listening(tables) else 1)
    pair = lambda name: tuple(os.path.join(os.environ["CERTS"], name, f) for f in ("tls.crt", "tls.key"))
    folder = tempfile.mkdtemp()
    certs = {"right": pair("right"), "other-name": pair("other-name"), "unknown-authority": unknown_authority(folder, os.environ["HOST"])}
    Service(certs, os.environ["KEYS"], lambda line: print(json.dumps(line), flush=True), gateway_key_start=os.environ.get("GATEWAY_KEY_START", "sk-oai-"))
    threading.Event().wait()


if __name__ == "__main__":
    main()
