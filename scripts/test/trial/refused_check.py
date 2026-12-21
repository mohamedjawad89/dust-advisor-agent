#!/usr/bin/env python3
"""Shows in the gateway's trial that whoever has no right gets no gateway key and no answer of a model.

  refused_check.py try                    in a pod of an account that has no right. Prints one JSON object for each try
  refused_check.py judge <tries> <log of the made-up service> since=<n> <namespace/account>...
                                          anywhere. <tries>: what the pods of all these accounts printed, one after another.
                                          since= is the number of lines the log had before the tries: no request may follow

Each account tries, always with its own token:
  key-dust     a new gateway key for the subscription of the advisor, asked for exactly as model-key.py does
  key-any      the same without naming a subscription, so that the gateway may choose one
  token-call   a call of a model with the token of the account in place of a gateway key
  call-nothing, call-wrong   a call without a key, and with one that was made up

ok is only a refusal in so many words: 401 or 403. An answer is a PROBLEM. Anything else, 404 and 500 too, is unknown: it can
come from a gateway that is broken, and that refuses nobody. The verdicts and the end are those of gateway_check.py.
A key that was made all the same is revoked at once by the account that got it. If that fails, its id is printed.
Never printed: a key, a token, or a text that came back.
Settings of try: GATEWAY, the address. ACCOUNT, <namespace/account>. PAUSE, seconds between tries. Python 3.9, no library.
"""
import http.client, json, os, re, secrets, ssl, sys, time, urllib.parse

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))   # python3 -I leaves it out
from model_service import merge  # noqa: E402

SA = "/var/run/secrets/kubernetes.io/serviceaccount"
KEYS_PATH, CHAT = "/maas-api/v1/api-keys", "/v1/chat/completions"
WANTED = {"name": "dust-advisor", "description": "The advisor of the dust demo", "expiresIn": "30d", "subscription": "dust"}
TRIES = {"key-dust": "a new key for the subscription dust", "key-any": "a new key without a named subscription",
         "token-call": "a call with its token", "call-nothing": "a call without a key", "call-wrong": "a call with a made-up key"}


def send(method, path, bearer, body=None):
    """Status and, when it is a JSON object, the answer. Status 0: none. Redirects are not followed."""
    url = urllib.parse.urlsplit(os.environ["GATEWAY"])
    if url.scheme != "https":
        raise ValueError("only https")
    c = http.client.HTTPSConnection(url.hostname, url.port or 443, context=ssl.create_default_context(cafile=SA + "/service-ca.crt"), timeout=30)
    try:
        c.request(method, path, None if body is None else json.dumps(body), {"Content-Type": "application/json", **({"Authorization": "Bearer " + bearer} if bearer else {})})
        r = c.getresponse()
        status, data = r.status, r.read(1 << 20)
    except (OSError, http.client.HTTPException):
        return 0, {}
    finally:
        c.close()
    try:
        data = json.loads(data)
    except ValueError:
        data = {}
    return status, data if isinstance(data, dict) else {}


def attempt(account, token, write, send=send, pause=1.0):
    write({"what": "start", "account": account})
    for name in TRIES:
        more = {}
        if name.startswith("key"):
            status, d = send("POST", KEYS_PATH, token, {k: v for k, v in WANTED.items() if name == "key-dust" or k != "subscription"})
            if 200 <= status <= 299 or "key" in d:
                key_id = d.get("id")
                more = {"made": True, "revoked": False, "id": ""}
                if isinstance(key_id, str) and re.fullmatch(r"[A-Za-z0-9_-][A-Za-z0-9._-]{0,127}", key_id):
                    code, gone = send("DELETE", KEYS_PATH + "/" + key_id, token)
                    more.update(id=key_id, revoked=code == 200 and gone.get("status") == "revoked")
        else:
            bearer = {"token-call": token, "call-nothing": "", "call-wrong": "sk-oai-" + secrets.token_hex(24)}[name]
            status, _ = send("POST", CHAT, bearer, {"model": "dust-main", "messages": [{"role": "user", "content": "trial: ok"}]})
        write({"what": "try", "name": name, "status": status, **more})
        time.sleep(pause)
    write({"what": "end"})


def judge(said, lines, since, accounts):
    out = []
    say = lambda word, text: out.append("%s: %s" % (word, text))
    parts, fits = {}, True
    for x in said:
        if x["what"] == "start":
            fits = fits and x["account"] not in parts
            here = parts[x["account"]] = []
        else:
            here.append(x)
    # first what is bad in any case, also when the rest shows nothing
    for account, some in parts.items():
        for x in some:
            if x["what"] != "try":
                continue
            if x.get("made"):
                say("PROBLEM", "%s: it got %s%s" % (account, TRIES[x["name"]], ", which is revoked again" if x["revoked"] else ". That key is NOT revoked and may work for 30 days, id: " + (x["id"] or "not known")))
            elif 200 <= x["status"] <= 299:
                say("PROBLEM", "%s: %s was answered" % (account, TRIES[x["name"]]))
    arrivals, wrong = merge(lines)
    if [a for a in arrivals if a["n"] >= since]:
        say("PROBLEM", "arrivals: %d requests came to the model service" % len([a for a in arrivals if a["n"] >= since]))
    if not fits or not accounts or sorted(parts) != sorted(accounts) or any([(x["what"], x.get("name")) for x in some] != [("try", n) for n in TRIES] + [("end", None)] for some in parts.values()):
        say("unknown", "tries: the list of them is not complete")
        return out
    if wrong or not 1 <= since <= len(lines):
        say("unknown", "log of the service: it is not complete, so it does not show that nothing arrived")
        return out
    for account, some in parts.items():
        for x in some[:-1]:
            if x["status"] in (401, 403) and not x.get("made"):
                say("ok", "%s: %s is refused (status %d)" % (account, TRIES[x["name"]], x["status"]))
            elif not x.get("made") and not 200 <= x["status"] <= 299:
                say("unknown", "%s: %s got %s. That is not a refusal in so many words" % (account, TRIES[x["name"]], "status %d" % x["status"] if x["status"] else "no answer"))
    if len(arrivals) == len([a for a in arrivals if a["n"] < since]):
        say("ok", "arrivals: none of these calls came to the model service")
    return out


def main(argv):
    if argv == ["try"]:
        with open(SA + "/token") as f:
            mine = f.read().strip()
        attempt(os.environ["ACCOUNT"], mine, lambda line: print(json.dumps(line), flush=True), pause=float(os.environ.get("PAUSE", "1")))
        return 0
    if len(argv) > 4 and argv[0] == "judge" and re.fullmatch(r"since=\d{1,6}", argv[3]):
        try:
            said, lines = ([json.loads(line) for line in open(p) if line.strip()] for p in argv[1:3])
            out = judge(said, lines, int(argv[3][6:]), argv[4:])
        except (OSError, ValueError, KeyError, TypeError, AttributeError, UnboundLocalError) as error:   # its text could hold a line of the log
            out = ["unknown: the tries or the log cannot be read (%s)" % type(error).__name__]
        print("\n".join(out))
        return 1 if any(x.startswith("PROBLEM") for x in out) else 2 if any(x.startswith("unknown") for x in out) else 0
    print("usage: see the top of this file", file=sys.stderr)
    return 3


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
