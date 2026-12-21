#!/usr/bin/env python3
"""Shows in the gateway's trial that whoever has no right gets no route, no gateway key and no answer of a model.

  refused_check.py ask <who>... [route=<namespace>/<name>]...     prints the questions about rights, for: oc create -f - -o json
  refused_check.py rights <answers> <who>... [route=...]...       judges what the cluster answered to exactly these questions
  refused_check.py try     in a pod of an account that has no right. Prints one JSON object for each step
  refused_check.py allow   the same for the account that has the right: it must get a key, or a refusal of the others shows nothing
  refused_check.py clean   in a pod of an account whose tries broke off: finds the keys of the trial by their name and revokes them
  refused_check.py settled <what one pod printed>                 ends with 0 only when no key can be left over from it
  refused_check.py judge <tries> <log of the made-up service> since=<n> allowed=<who> <who>...
                           <tries>: what the pods printed, one after another: allow, each account, and allow again.
                           since= is the number of lines the log had before the tries: no request may follow
<who> is <namespace>/<account>, or person for somebody who is signed in and has no right of their own.

Each account tries, always with its own token:
  key-dust     a new gateway key for the subscription of the advisor, asked for as model-key.py does, but with a name of its own
  key-any      the same without naming a subscription, so that the gateway may choose one
  token-call   a call of a model with the token of the account in place of a gateway key
  call-nothing, call-wrong   a call without a key, and with one that was made up

ok is only a refusal in so many words: 401 or 403. An answer is a PROBLEM. Anything else, 404 and 500 too, is unknown: it can
come from a gateway that is broken, and that refuses nobody. The verdicts and the end are those of gateway_check.py.
Each step is written down before it is done, and the id of a key before it is revoked. So when a pod ends in the middle, it
is known that a key can be left. Never printed: a key, a token, or a text that came back.
Settings: GATEWAY, the address. ACCOUNT, <namespace>/<account>. PAUSE, seconds between steps. Python 3.9, no library.
"""
import http.client, json, os, re, secrets, ssl, sys, time, urllib.parse

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))   # python3 -I leaves it out
from model_service import merge  # noqa: E402

SA, CLUSTER = "/var/run/secrets/kubernetes.io/serviceaccount", "https://kubernetes.default.svc"
KEYS_PATH, CHAT, REVIEW = "/maas-api/v1/api-keys", "/v1/chat/completions", "/apis/authentication.k8s.io/v1/selfsubjectreviews"
NAME = "dust-trial-refused"   # only keys of these tries have it
WANTED = {"name": NAME, "description": "The advisor of the dust demo", "expiresIn": "30d", "subscription": "dust"}
TRIES = {"key-dust": "a new key for the subscription dust", "key-any": "a new key without a named subscription",
         "token-call": "a call with its token", "call-nothing": "a call without a key", "call-wrong": "a call with a made-up key"}
LABELLED = ("models-as-a-service", "redhat-ai-gateway-infra")
NAMESPACES = LABELLED + ("dust-app", "dust-model", "dust-install", "dust-trial")


# ---- rights ------------------------------------------------------------------------------------------------------
def identity(who):
    """User and groups, as the cluster gives them to a token of this account."""
    if who == "person":
        return "trial-person", ["system:authenticated", "system:authenticated:oauth"]
    ns, name = who.split("/")
    return "system:serviceaccount:%s:%s" % (ns, name), ["system:authenticated", "system:serviceaccounts", "system:serviceaccounts:" + ns]


def questions(accounts, routes):
    """(who, what it is about, what is asked). A right can be for one verb or for one name only, so each is asked for."""
    out = []
    for who in accounts:
        for ns in LABELLED:
            names = [""] + [r.split("/")[1] for r in routes if r.split("/")[0] == ns]
            out += [(who, "make or change a route in " + ns, {"group": "gateway.networking.k8s.io", "version": "v1", "resource": "httproutes", "namespace": ns, "verb": verb, **({"name": n} if n else {})})
                    for verb, some in (("create", [""]), ("patch", names), ("update", names)) for n in some]
        out += [(who, "make a namespace or change its label", {"version": "v1", "resource": "namespaces", "verb": verb, **({"name": n, "namespace": n} if n else {})})
                for verb, some in (("create", ("",)), ("patch", ("",) + NAMESPACES), ("update", ("",) + NAMESPACES)) for n in some]
    return out


def ask(accounts, routes):
    items = []
    for who, _, wanted in questions(accounts, routes):
        user, groups = identity(who)
        items.append({"apiVersion": "authorization.k8s.io/v1", "kind": "SubjectAccessReview", "metadata": {}, "spec": {"user": user, "groups": groups, "resourceAttributes": wanted}})
    return {"apiVersion": "v1", "kind": "List", "items": items}


def rights(text, accounts, routes):
    out, given, at, decoder = [], {}, 0, json.JSONDecoder()
    same = lambda spec: json.dumps([spec.get("user"), sorted(spec.get("groups") or []), {k: v for k, v in (spec.get("resourceAttributes") or {}).items() if v}], sort_keys=True)
    while text[at:].strip():   # oc prints one object after another, or a list of them
        at += len(text[at:]) - len(text[at:].lstrip())
        d, at = decoder.raw_decode(text, at)
        for x in d.get("items", [d]):
            given.setdefault(same(x["spec"]), []).append(x.get("status") or {})
    topics = {}
    for (who, topic, wanted), item in zip(questions(accounts, routes), ask(accounts, routes)["items"]):
        said = given.get(same(item["spec"]), [])
        yes = any(s.get("allowed") is True for s in said)
        no = len(said) == 1 and said[0].get("allowed") is False and not said[0].get("evaluationError")
        topics.setdefault((who, topic), []).append(("PROBLEM" if yes else "ok" if no else "unknown", " ".join(filter(None, (wanted["verb"], wanted.get("name"))))))
    for (who, topic), some in topics.items():
        for word, text in (("PROBLEM", "%s may %s"), ("unknown", "whether %s may %s")):
            hit = [what for w, what in some if w == word]
            if hit:
                out.append("%s: %s (%s)" % (word, text % (who, topic), ", ".join(hit)))
        if all(w == "ok" for w, _ in some):
            out.append("ok: %s may not %s (%d questions)" % (who, topic, len(some)))
    return out or ["unknown: rights: nothing was asked"]


# ---- in the pod --------------------------------------------------------------------------------------------------
def send(method, path, bearer, body=None):
    """Status and, when it is a JSON object, the answer. Status 0: none. Redirects are not followed."""
    url = urllib.parse.urlsplit(CLUSTER if path == REVIEW else os.environ["GATEWAY"])
    if url.scheme != "https":
        raise ValueError("only https")
    trust = ssl.create_default_context(cafile=SA + ("/ca.crt" if path == REVIEW else "/service-ca.crt"))
    c = http.client.HTTPSConnection(url.hostname, url.port or 443, context=trust, timeout=30)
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


def usable(key_id):
    return isinstance(key_id, str) and bool(re.fullmatch(r"[A-Za-z0-9_-][A-Za-z0-9._-]{0,127}", key_id))


def revoke(key_id, token, send):
    status, d = send("DELETE", KEYS_PATH + "/" + key_id, token)
    return status == 200 and d.get("status") == "revoked"


def attempt(account, token, write, send=send, pause=1.0, names=tuple(TRIES)):
    write({"what": "start", "account": account})
    user = (send("POST", REVIEW, token, {"apiVersion": "authentication.k8s.io/v1", "kind": "SelfSubjectReview"})[1].get("status") or {}).get("userInfo") or {}
    write({"what": "who", "same": (user.get("username"), sorted(user.get("groups") or [])) == identity(account)})
    for name in names:
        more = {}
        write({"what": "asking", "name": name})
        if name.startswith("key"):
            status, d = send("POST", KEYS_PATH, token, {k: v for k, v in WANTED.items() if name == "key-dust" or k != "subscription"})
            if 200 <= status <= 299 or "key" in d:
                key_id = d.get("id") if usable(d.get("id")) else ""
                write({"what": "issued", "name": name, "id": key_id})
                more = {"made": True, "id": key_id, "revoked": bool(key_id) and revoke(key_id, token, send)}
        else:
            bearer = {"token-call": token, "call-nothing": "", "call-wrong": "sk-oai-" + secrets.token_hex(24)}[name]
            status, _ = send("POST", CHAT, bearer, {"model": "dust-main", "messages": [{"role": "user", "content": "trial: ok"}]})
        write({"what": "try", "name": name, "status": status, **more})
        time.sleep(pause)
    write({"what": "end"})


def left(token, send):
    """The ids of the working keys that these tries made, or None when the gateway does not say."""
    found, seen = [], 0
    while True:
        status, d = send("POST", KEYS_PATH + "/search", token, {"filters": {"status": ["active"], "includeEphemeral": True}, "pagination": {"limit": 100, "offset": seen}})
        page = d.get("data")
        if status != 200 or not isinstance(page, list) or not all(isinstance(k, dict) and usable(k.get("id")) and isinstance(k.get("name"), str) for k in page) or seen > 1000:
            return None
        found, seen = found + [k["id"] for k in page if k["name"] == NAME], seen + len(page)
        if not d.get("has_more") or not page:
            return found


def clean(account, token, write, send=send, pause=1.0):
    write({"what": "start", "account": account})
    ids = left(token, send)
    for key_id in ids or []:
        write({"what": "revoking", "id": key_id})
        revoke(key_id, token, send)
    time.sleep(pause * 5)   # a chance for one that is still being made. No proof that there is none
    write({"what": "clean", "revoked": len(ids)} if ids is not None and left(token, send) == [] else {"what": "unclear"})


# ---- judge -------------------------------------------------------------------------------------------------------
def settled(said):
    """Whether no key can be left. An error or no answer is not a refusal: the key can have been made all the same."""
    if not said or said[0]["what"] != "start":
        return False
    if said[-1]["what"] == "clean":
        return True
    tries = [x for x in said if x["what"] == "try" and x["name"].startswith("key")]
    return said[-1]["what"] == "end" and len(tries) == len([x for x in said if x["what"] == "asking" and x["name"].startswith("key")]) > 0 \
        and all(x["revoked"] if x.get("made") else 400 <= x["status"] <= 499 for x in tries)


def judge(said, lines, since, allowed, accounts):
    out, parts = [], []
    say = lambda word, text: out.append("%s: %s" % (word, text))
    for x in said:
        if x["what"] == "start":
            parts.append((x["account"], []))
        else:
            parts[-1][1].append(x)
    # first what is bad in any case, also when the rest shows nothing
    for account, some in parts:
        done = {x["name"]: x for x in some if x["what"] == "try"}
        for x in some:
            if x["what"] == "issued" and not done.get(x["name"], {}).get("revoked"):
                say("PROBLEM", "%s: it got %s, and that key is NOT known to be revoked. It may work for 30 days, id: %s" % (account, TRIES[x["name"]], x["id"] or "not known"))
            elif x["what"] == "issued" and account != allowed:
                say("PROBLEM", "%s: it got %s, which is revoked again" % (account, TRIES[x["name"]]))
            elif x["what"] == "try" and not x.get("made") and 200 <= x["status"] <= 299:
                say("PROBLEM", "%s: %s was answered" % (account, TRIES[x["name"]]))
        if some and some[-1]["what"] != "end":
            say("unknown", "%s: its tries broke off" % account)
    arrivals, wrong = merge(lines)
    came = [a for a in arrivals if a["n"] >= since]
    if came:
        say("PROBLEM", "arrivals: %d requests came to the model service" % len(came))
    shape = lambda names: ["who"] + [w for n in names for w in ("asking " + n, "try " + n)] + ["end"]
    if [a for a, _ in parts] != [allowed, *accounts, allowed] or not accounts or any(
            [" ".join(filter(None, (x["what"], x.get("name")))) for x in some if x["what"] != "issued"] != shape(["key-dust"] if a == allowed else TRIES) for a, some in parts):
        say("unknown", "tries: the list of them is not complete")
        return out
    if wrong or not 1 <= since <= len(lines):
        say("unknown", "log of the service: it is not complete, so it does not show that nothing arrived")
        return out
    for account, some in parts:
        if not some[0]["same"]:
            say("unknown", "%s: the cluster gives its token another name or other groups than those that the rights were asked for" % account)
        for x in some:
            if x["what"] != "try" or x.get("made") and account != allowed or 200 <= x["status"] <= 299 and not x.get("made"):
                continue
            how = "status %d" % x["status"] if x["status"] else "no answer"
            if account == allowed:
                if not x.get("made"):
                    say("unknown", "control: the account that has the right gets no key either (%s), so a refusal of the others shows nothing" % how)
                elif x["revoked"]:
                    say("ok", "control: the account that has the right gets a key, which is revoked again")
            elif x["status"] in (401, 403):
                say("ok", "%s: %s is refused (%s)" % (account, TRIES[x["name"]], how))
            else:
                say("unknown", "%s: %s got %s. That is not a refusal in so many words" % (account, TRIES[x["name"]], how))
    if not came:
        say("ok", "arrivals: none of these calls came to the model service")
    return out


def read(path):
    with open(path) as f:
        return [json.loads(line) for line in f if line.strip()]


def finish(out):
    print("\n".join(out))
    return 1 if any(x.startswith("PROBLEM") for x in out) else 2 if any(x.startswith("unknown") for x in out) else 0


def main(argv):
    word, rest = (argv or [""])[0], argv[1:]
    routes = [a[6:] for a in rest if re.fullmatch(r"route=[a-z0-9-]+/[a-z0-9.-]+", a)]
    who = [a for a in rest if re.fullmatch(r"person|[a-z0-9-]+/[a-z0-9-]+", a)]
    if word in ("try", "allow", "clean") and not rest:
        with open(SA + "/token") as f:
            mine = f.read().strip()
        write, pause = lambda line: print(json.dumps(line), flush=True), float(os.environ.get("PAUSE", "1"))
        if word == "clean":
            clean(os.environ["ACCOUNT"], mine, write, pause=pause)
        else:
            attempt(os.environ["ACCOUNT"], mine, write, pause=pause, names=("key-dust",) if word == "allow" else tuple(TRIES))
        return 0
    if word == "ask" and who and len(who) + len(routes) == len(rest):
        print(json.dumps(ask(who, routes)))
        return 0
    try:
        if word == "settled" and len(rest) == 1:
            return 0 if settled(read(rest[0])) else 1
        if word == "rights" and len(rest) > 1 and len(who) + len(routes) == len(rest) - 1:
            with open(rest[0]) as f:
                return finish(rights(f.read(), who, routes))
        if word == "judge" and len(rest) > 4 and re.fullmatch(r"since=\d{1,6}", rest[2]) and rest[3].startswith("allowed=") and len(who) == len(rest) - 4:
            return finish(judge(read(rest[0]), read(rest[1]), int(rest[2][6:]), rest[3][8:], who))
    except (OSError, ValueError, KeyError, TypeError, AttributeError, IndexError) as error:   # its text could hold a line of the log
        return finish(["unknown: what was written down cannot be read (%s)" % type(error).__name__])
    print("usage: see the top of this file", file=sys.stderr)
    return 3


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
