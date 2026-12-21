#!/usr/bin/env python3
"""Makes, checks, switches and revokes the gateway key of the advisor. Runs only in Jobs, each with its own small rights.

In namespace dust-model, as dust-model-client, which can create keys and write advisor-model-next, and can read nothing:
  make      a new key, valid 30 days, into advisor-model-next. Then one short call with it. If that fails, it is revoked
  tidy      revokes every key of this account except KEEP
In namespace dust-app, as model-key, which can read and write the three Secrets of the key, and nothing else:
  check     prints "result: ok" or "result: renew" for the key in use
  switch    advisor-model to advisor-model-previous, then advisor-model-next to advisor-model
  restore   advisor-model-previous back to advisor-model
  settle    empties advisor-model-previous

No key, no answer and no error text of a server is ever printed: a server can repeat what it was sent. Redirects are not
followed and certificates are always checked. Python 3.9, no library.
"""
import base64, datetime, http.client, json, os, re, ssl, sys, time, urllib.parse

SA = os.environ.get("ACCOUNT_DIR", "/var/run/secrets/kubernetes.io/serviceaccount")
GATEWAY = os.environ.get("GATEWAY", "https://maas-default-gateway-openshift-default.openshift-ingress.svc.cluster.local")
CLUSTER = os.environ.get("CLUSTER", "https://kubernetes.default.svc")
NEXT, NOW, PREVIOUS = "advisor-model-next", "advisor-model", "advisor-model-previous"
ID, EXPIRES = "dust/key-id", "dust/key-expires"
DAYS_LEFT = 7
WAIT_S = float(os.environ.get("WAIT_S", "5"))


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
    """Key, id and end of one Secret. Empty strings when it holds no key."""
    status, d = call(CLUSTER, "GET", secret_path(name), token())
    if status != 200:
        raise Stop("cannot read Secret %s (status %d)" % (name, status))
    notes = d.get("metadata", {}).get("annotations") or {}
    return base64.b64decode((d.get("data") or {}).get("key") or "").decode(), notes.get(ID, ""), notes.get(EXPIRES, "")


def write(name, key, key_id, expires):
    """One request changes key and notes together. Its answer holds the key and is dropped."""
    body = {"metadata": {"annotations": {ID: key_id, EXPIRES: expires}}, "data": {"key": base64.b64encode(key.encode()).decode()}}
    return call(CLUSTER, "PATCH", secret_path(name), token(), body, "application/merge-patch+json")[0]


def must_write(name, *values):
    status = write(name, *values)
    if status != 200:
        raise Stop("cannot write Secret %s (status %d)" % (name, status))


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
    """True when the gateway says that the key is revoked. An unclear answer is looked up by the id."""
    path = "/maas-api/v1/api-keys/" + key_id
    status, d = call(GATEWAY, "DELETE", path, token())
    if status == 200 and d.get("status") == "revoked":
        return True
    status, d = call(GATEWAY, "GET", path, token())
    return status == 200 and d.get("status") in ("revoked", "expired")


def works(key, models):
    """Whether one model answers a call with this key. The rules for a new key can take a moment to arrive."""
    for attempt in range(6):
        time.sleep(WAIT_S if attempt else 0)
        seen = []
        for model in models:
            status, d = call(GATEWAY, "POST", "/v1/chat/completions", key,
                             {"model": model, "messages": [{"role": "user", "content": "Say OK."}], "max_tokens": 5})
            seen.append("%s: %s" % (model, status or "no answer"))
            if status == 200 and d.get("choices"):
                return True
        print("test call: " + ", ".join(seen), flush=True)
    return False


def make():
    models = os.environ.get("MODELS", "").split()
    if not models:
        raise Stop("there is no model")
    status, d = call(GATEWAY, "POST", "/maas-api/v1/api-keys", token(),
                     {"name": "dust-advisor", "description": "The advisor of the dust demo", "expiresIn": "30d", "subscription": "dust"})
    if status != 201 and status != 200:
        raise Stop("the gateway gave no key (status %d)" % status)
    key, key_id, end = d.get("key"), d.get("id"), moment(d.get("expiresAt"))
    if not is_id(key_id):
        raise Stop("the gateway made a key without a usable id. The next run of this step revokes it")
    problem = ""
    if not isinstance(key, str) or not re.fullmatch(r"[!-~]{16,512}", key) or not end:
        problem = "the answer of the gateway holds no usable key or end date"
    else:
        status = write(NEXT, key, key_id, end.strftime("%Y-%m-%dT%H:%M:%SZ"))
        if status != 200:
            problem = "cannot write Secret %s (status %d)" % (NEXT, status)
        elif not works(key, models):
            problem = "no model answers a call with the new key"
    if problem:
        gone = revoke(key_id)
        write(NEXT, "", "", "")
        raise Stop(problem + (". The new key is revoked" if gone else ". The new key %s could not be revoked. The next run of this step does it" % key_id))
    print("done, valid until " + end.strftime("%Y-%m-%d"))


def own_keys():
    """The ids of all working keys of this account."""
    found = []
    while True:
        status, d = call(GATEWAY, "POST", "/maas-api/v1/api-keys/search", token(),
                         {"filters": {"status": ["active"], "includeEphemeral": True}, "pagination": {"limit": 100, "offset": len(found)}})
        page = d.get("data")
        if status != 200 or not isinstance(page, list) or not all(isinstance(k, dict) and is_id(k.get("id")) for k in page):
            raise Stop("cannot list the keys (status %d)" % status)
        if any(k.get("username") != "system:serviceaccount:dust-model:dust-model-client" for k in page):
            raise Stop("the list holds keys of somebody else. Nothing is revoked")
        found += [k["id"] for k in page]
        if not d.get("has_more") or not page:
            return found
        if len(found) > 1000:
            raise Stop("too many keys")


def tidy():
    keep = os.environ.get("KEEP", "")
    if not is_id(keep):
        raise Stop("KEEP must name the key in use")
    keys = own_keys()
    if keep not in keys:
        raise Stop("the key in use is not in the list of the gateway. Nothing is revoked")
    left = [k for k in keys if k != keep and not revoke(k)]
    if left:
        raise Stop("not revoked: " + " ".join(left))
    print("done, keys revoked: %d" % (len(keys) - 1))


def check():
    key, key_id, end = read(NOW)
    end = moment(end)
    if not key or not is_id(key_id) or not end:
        print("no key yet\nresult: renew")
        return
    days = (end - datetime.datetime.now(datetime.timezone.utc)).days
    if days < DAYS_LEFT:
        print("days left: %d\nresult: renew" % max(days, 0))
        return
    status, _ = call(GATEWAY, "GET", "/maas-api/v1/models", key)
    if status == 200:
        print("days left: %d\nresult: ok" % days)
    elif status in (401, 403):
        print("the gateway refuses the key (status %d)\nresult: renew" % status)
    else:
        raise Stop("the gateway does not answer as expected (status %d), so nothing is known about the key" % status)


def switch():
    new = read(NEXT)
    if not new[0] or not is_id(new[1]) or not moment(new[2]):
        raise Stop("Secret %s holds no key" % NEXT)
    now = read(NOW)
    if now[1] != new[1]:   # else a switch that was cut short: the previous key is already kept
        must_write(PREVIOUS, *now)
        must_write(NOW, *new)
    must_write(NEXT, "", "", "")
    print("done")


def restore():
    old = read(PREVIOUS)
    if not old[0]:
        raise Stop("there is no previous key")
    must_write(NOW, *old)
    print("done")


def settle():
    must_write(PREVIOUS, "", "", "")
    print("done")


if __name__ == "__main__":
    modes = {f.__name__: f for f in (make, tidy, check, switch, restore, settle)}
    try:
        modes[os.environ["MODE"]]()
    except Stop as problem:
        print("FAILED: %s" % problem)
        sys.exit(1)
    except Exception as problem:   # its text could hold a key
        print("FAILED: %s in %s" % (type(problem).__name__, os.environ.get("MODE")))
        sys.exit(1)
