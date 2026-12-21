#!/usr/bin/env python3
"""Makes, checks, switches and revokes the gateway key of the advisor. Runs only in Jobs, each with its own small rights.
scripts/model-key.sh decides which part runs when.

In namespace dust-model, as dust-model-client, which can create keys and write advisor-model-next, and can read nothing:
  make      a new key, valid 30 days, into advisor-model-next. Then one short call with it. Only when a model answers is
            the key marked as tested. Else it is revoked
  drop      revokes the one key named in ID
  state     asks the gateway about the key named in ID: "result: active" or "result: gone"
  list      prints the ids of all working keys of this account
In namespace dust-app, as model-key, which can read and write the three Secrets of the key, and nothing else:
  check     prints "result: ok", "result: renew" or "result: refused" for the key in use, and the models it may call
  ask       calls every model with the key in use and offers a small tool. Prints for each one "tool call" when it asks for
            the tool with the right numbers, else what came. The tool itself does not exist, so nothing runs
  prove     calls a model with the key named in ID, from any of the three: "result: ok, ends: " with the
            end in seconds since 1970, or "result: no"
  switch    advisor-model to advisor-model-previous, then advisor-model-next to advisor-model, marked as pending
  restore   advisor-model-previous back to advisor-model, and the key that was there to advisor-model-next
  clear     empties advisor-model-next
  settle    empties advisor-model-previous and takes the mark off advisor-model
Every part can stop at any point: what the Secrets then hold is enough to go on.

No key, no answer and no error text of a server is ever printed: a server can repeat what it was sent. Redirects are not
followed and certificates are always checked. Python 3.9, no library.
"""
import base64, datetime, http.client, json, os, re, ssl, sys, time, urllib.parse

ENV = os.environ
SA = ENV.get("ACCOUNT_DIR", "/var/run/secrets/kubernetes.io/serviceaccount")
GATEWAY = ENV.get("GATEWAY", "https://maas-default-gateway-openshift-default.openshift-ingress.svc.cluster.local")
CLUSTER = ENV.get("CLUSTER", "https://kubernetes.default.svc")
NEXT, NOW, PREVIOUS = "advisor-model-next", "advisor-model", "advisor-model-previous"
NOTES = ("dust/key-id", "dust/key-expires", "dust/key-tested", "dust/key-pending")
DAYS_LEFT = 7
WAIT_S = float(ENV.get("WAIT_S", "5"))


class Stop(Exception):
    """Its text is printed, so it never holds anything a server sent."""


def token():
    with open(SA + "/token") as f:
        return f.read().strip()


def call(base, method, path, bearer, body=None, kind="application/json", timeout=30):
    """Status and, when it is a JSON object, the answer. Status 0: no answer."""
    url = urllib.parse.urlsplit(base)
    if url.scheme != "https":
        raise Stop("only https addresses are used")
    trust = ssl.create_default_context(cafile=SA + ("/ca.crt" if base == CLUSTER else "/service-ca.crt"))
    connection = http.client.HTTPSConnection(url.hostname, url.port or 443, context=trust, timeout=timeout)
    try:
        connection.request(method, path, None if body is None else json.dumps(body), {"Authorization": "Bearer " + bearer, "Content-Type": kind, "Accept": "application/json"})
        answer = connection.getresponse()
        status, data = answer.status, answer.read(1 << 20)
    except (OSError, http.client.HTTPException):
        return 0, {}
    finally:
        connection.close()
    try:
        data = json.loads(data)
    except ValueError:
        data = {}
    return status, data if isinstance(data, dict) else {}


def secret_path(name):
    return "/api/v1/namespaces/dust-app/secrets/" + name


def read(name):
    """Key, id, end and the two marks of one Secret. Empty strings for what is not there."""
    status, d = call(CLUSTER, "GET", secret_path(name), token())
    if status != 200:
        raise Stop("cannot read Secret %s (status %d)" % (name, status))
    notes = d.get("metadata", {}).get("annotations") or {}
    return base64.b64decode((d.get("data") or {}).get("key") or "").decode(), *(notes.get(n) or "" for n in NOTES)


def write(name, key="", key_id="", expires="", tested="", pending=""):
    """One request changes key and notes together. Its answer holds the key and is dropped."""
    body = {"metadata": {"annotations": dict(zip(NOTES, (key_id, expires, tested, pending)))}, "data": {"key": base64.b64encode(key.encode()).decode()}}
    return call(CLUSTER, "PATCH", secret_path(name), token(), body, "application/merge-patch+json")[0]


def must_write(name, *values):
    status = write(name, *values)
    if status != 200:
        raise Stop("cannot write Secret %s (status %d)" % (name, status))


def now():
    return datetime.datetime.now(datetime.timezone.utc)


def moment(text):
    """The time in a note or an answer, or None. Fractions of a second are dropped."""
    m = re.fullmatch(r"(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d)(?:\.\d+)?(Z|[+-]\d\d:\d\d)", text if isinstance(text, str) else "")
    try:
        return datetime.datetime.fromisoformat(m[1] + m[2].replace("Z", "+00:00")).astimezone(datetime.timezone.utc) if m else None
    except ValueError:
        return None


def is_id(text):
    return isinstance(text, str) and bool(re.fullmatch(r"[A-Za-z0-9._-]{1,128}", text)) and text.strip(".") != ""


def revoke(key_id):
    """True when the gateway says that the key does not work any more. An unclear answer is looked up by the id."""
    path = "/maas-api/v1/api-keys/" + key_id
    status, d = call(GATEWAY, "DELETE", path, token())
    if status == 200 and d.get("status") == "revoked":
        return True
    return known(key_id) == "gone"


def known(key_id):
    """What the gateway says about a key: active, gone (revoked, expired or not known), or nothing when it is unclear."""
    status, d = call(GATEWAY, "GET", "/maas-api/v1/api-keys/" + key_id, token())
    if status == 404:   # also the answer of a gateway without its key service, so ask that for something it always has
        return "gone" if call(GATEWAY, "POST", "/maas-api/v1/api-keys/search", token(), {})[0] == 200 else ""
    if status == 200 and d.get("status") in ("revoked", "expired"):
        return "gone"
    return "active" if status == 200 and d.get("status") == "active" else ""


def answers(status, d):
    """Whether this is a chat completion with text in it."""
    try:
        text = d["choices"][0]["message"]["content"]
    except (KeyError, IndexError, TypeError):
        return False
    return status == 200 and isinstance(text, str) and bool(text.strip())


def works(key, models):
    """Whether one model answers a call with this key. The rules for a new key can take a moment to arrive."""
    for attempt in range(6):
        time.sleep(WAIT_S if attempt else 0)
        seen = []
        for model in models:
            status, d = call(GATEWAY, "POST", "/v1/chat/completions", key,
                             {"model": model, "messages": [{"role": "user", "content": "Say OK."}], "max_tokens": 20})
            if answers(status, d):
                return True
            seen.append("%s: %s" % (model, "200 without a text" if status == 200 else status or "no answer"))
        print("test call: " + ", ".join(seen), flush=True)
    return False


def make():
    models = ENV.get("MODELS", "").split()
    if not models:
        raise Stop("there is no model")
    status, d = call(GATEWAY, "POST", "/maas-api/v1/api-keys", token(),
                     {"name": "dust-advisor", "description": "The advisor of the dust demo", "expiresIn": "30d", "subscription": "dust"})
    if status != 201 and status != 200:
        raise Stop("the gateway gave no key (status %d)" % status)
    key, key_id, end = d.get("key"), d.get("id"), moment(d.get("expiresAt"))
    if not is_id(key_id):
        raise Stop("the gateway made a key without a usable id, so it cannot be used or revoked here. It ends by itself")
    problem = ""
    if not isinstance(key, str) or not re.fullmatch(r"[!-~]{16,512}", key) or not end:
        problem = "the answer of the gateway holds no usable key or end date"
    elif (end - now()).days < DAYS_LEFT:
        problem = "the new key would end in less than %d days. Look at the longest time the gateway allows" % DAYS_LEFT
    else:
        ends = end.strftime("%Y-%m-%dT%H:%M:%SZ")
        status = write(NEXT, key, key_id, ends)
        if status != 200:
            problem = "cannot write Secret %s (status %d)" % (NEXT, status)
        elif not works(key, models):
            problem = "no model answers a call with the new key"
        else:
            must_write(NEXT, key, key_id, ends, "yes")
    if problem:
        gone = revoke(key_id)
        if gone:
            write(NEXT)   # else its id stays there, and the next run revokes it
        raise Stop(problem + (". The new key is revoked" if gone else ". The new key %s could not be revoked" % key_id))
    print("done, valid until " + end.strftime("%Y-%m-%d"))


def asked():
    key_id = ENV.get("ID", "")
    if not is_id(key_id):
        raise Stop("ID must name a key")
    return key_id


def drop():
    if not revoke(asked()):
        raise Stop("not revoked: " + asked())
    print("done")


def state():
    result = known(asked())
    if not result:
        raise Stop("the gateway does not say what became of key " + asked())
    print("result: " + result)


def list_keys():
    found = []
    while True:
        status, d = call(GATEWAY, "POST", "/maas-api/v1/api-keys/search", token(),
                         {"filters": {"status": ["active"], "includeEphemeral": True}, "pagination": {"limit": 100, "offset": len(found)}})
        page = d.get("data")
        if status != 200 or not isinstance(page, list) or not all(isinstance(k, dict) and is_id(k.get("id")) for k in page):
            raise Stop("cannot list the keys (status %d)" % status)
        if any(k.get("username") != "system:serviceaccount:dust-model:dust-model-client" for k in page):
            raise Stop("the list holds keys of somebody else")
        found += [k["id"] for k in page]
        if not d.get("has_more") or not page:
            print("keys: " + " ".join(found))
            return
        if len(found) > 1000:
            raise Stop("too many keys")


def check():
    key, key_id, end = read(NOW)[:3]
    end = moment(end)
    if not key or not is_id(key_id) or not end:
        print("no key yet\nresult: renew")
        return
    days = (end - now()).days
    if days < DAYS_LEFT:
        print("days left: %d\nresult: renew" % max(days, 0))
        return
    status, d = call(GATEWAY, "GET", "/maas-api/v1/models", key)
    if status == 200:
        try:
            print("models: " + " ".join(m["id"] for m in d["data"] if re.fullmatch(r"[A-Za-z0-9._:/-]{1,128}", m["id"])))
        except (KeyError, TypeError):
            print("the list of models cannot be understood")
        print("days left: %d\nresult: ok" % days)
    elif status in (401, 403):   # the key, or a policy: only the gateway's record of the key tells
        print("the gateway refuses the key (status %d)\nresult: refused" % status)
    else:
        raise Stop("the gateway does not answer as expected (status %d), so nothing is known about the key" % status)


def tool_call(d):
    """What a model did with the question to add 2 and 3: exactly one call, of the tool offered, with these two numbers."""
    try:
        calls = d["choices"][0]["message"].get("tool_calls")
        if not calls:
            return "no tool call"
        given = json.loads(calls[0]["function"]["arguments"])
        good = len(calls) == 1 and calls[0]["function"]["name"] == "add" and set(given) == {"a", "b"} \
            and all(type(n) is int for n in given.values()) and sorted(given.values()) == [2, 3]
    except (AttributeError, KeyError, IndexError, TypeError, ValueError):
        good = False
    return "tool call" if good else "a tool call that cannot be used"


def ask():
    key, key_id = read(NOW)[:2]
    if not key or not is_id(key_id):
        raise Stop("there is no key")
    tool = {"type": "function", "function": {"name": "add", "description": "Adds two whole numbers", "parameters": {
        "type": "object", "properties": {"a": {"type": "integer"}, "b": {"type": "integer"}}, "required": ["a", "b"]}}}
    for model in ENV.get("MODELS", "").split():
        status, d = call(GATEWAY, "POST", "/v1/chat/completions", key, {"model": model, "tools": [tool], "max_tokens": 100,
                         "messages": [{"role": "user", "content": "Use the tool to add 2 and 3."}]}, timeout=60)
        print("%s: %s" % (model, tool_call(d) if status == 200 else "status %d" % status))


def prove():
    found = [s for s in map(read, (NEXT, NOW, PREVIOUS)) if s[0] and s[1] == asked()]
    if not found:
        raise Stop("no Secret holds key " + asked())
    if not works(found[0][0], ENV.get("MODELS", "").split()):
        print("result: no")
        return
    end = moment(found[0][2])
    print("result: ok, ends: %d" % (end.timestamp() if end else 0))


def switch():
    new = read(NEXT)
    if not new[0] or not is_id(new[1]) or not moment(new[2]) or new[3] != "yes":
        raise Stop("Secret %s holds no tested key" % NEXT)
    old = read(NOW)
    if old[1] != new[1]:
        must_write(PREVIOUS, *old[:4])
        must_write(NOW, *new[:4], "yes")
    must_write(NEXT)
    print("done")


def restore():
    old, bad = read(PREVIOUS), read(NOW)
    if not old[0] or not is_id(old[1]):
        raise Stop("there is no previous key")
    if bad[1] != old[1]:
        must_write(NEXT, *bad[:4])   # the mark on advisor-model says that this is a way back, so it is to be revoked
        must_write(NOW, *old[:4], "yes")
    print("done")


def clear():
    must_write(NEXT)
    print("done")


def settle():
    must_write(PREVIOUS)
    status = call(CLUSTER, "PATCH", secret_path(NOW), token(), {"metadata": {"annotations": {NOTES[3]: ""}}}, "application/merge-patch+json")[0]
    if status != 200:
        raise Stop("cannot write Secret %s (status %d)" % (NOW, status))
    print("done")


def main():
    modes = {f.__name__.split("_")[0]: f for f in (make, drop, state, list_keys, check, ask, prove, switch, restore, clear, settle)}
    try:
        modes[ENV["MODE"]]()
        return 0
    except Stop as problem:
        print("FAILED: %s" % problem)
    except Exception as problem:   # its text could hold a key
        print("FAILED: %s in %s" % (type(problem).__name__, ENV.get("MODE")))
    return 1


if __name__ == "__main__":
    sys.exit(main())
