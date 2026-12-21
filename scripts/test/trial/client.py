#!/usr/bin/env python3
"""A small program in place of the backend, for the renewal of the gateway key in the trial. It reads the key once, at its
start, as the backend will: the file can change or be emptied later, and that says nothing about this key. One JSON object on each line. Runs in the cluster only.

  client.py serve    calls a model until it is answered, and is then ready. With ONLY=<mark> it is never ready with a key that
                     has another mark: so a restart with a new key fails, as a backend that is broken by it would
  client.py watch    calls until the key is refused, and says after how long. For the key that is being revoked
  client.py --ready  ends with 0 when serve is ready

The mark is the start of a checksum of the key. It shows whether two keys are the same and nothing else about them.
Never printed: a key, or a text that came back.
Settings: GATEWAY, KEY and CA as in gateway_check.py. ONLY. PAUSE, seconds between calls. PATIENCE, seconds that watch waits.
Python 3.9, no library.
"""
import hashlib, json, os, signal, sys, time, uuid

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))   # python3 -I leaves it out
from gateway_check import MAIN, look, post, request  # noqa: E402

READY = "/tmp/ready"


def mark(key):
    return hashlib.sha256(key.encode()).hexdigest()[:12]


def call(n, key):
    """Status, and whether it is the answer of the made-up service."""
    status, headers, data = post(request(uuid.uuid4().hex, n, MAIN, "ok"), 20, key)
    return status, status == 200 and look(headers, data)["says"] == "OK."


def serve(write, key, call=call, pause=5.0):
    """True when the program may be ready."""
    here, only, n, last = mark(key), os.environ.get("ONLY", ""), 0, None
    if only and here != only:
        write({"what": "client", "mark": here, "is": "not the key it wants"})
        return False
    while True:
        n += 1
        status, good = call(n, key)
        if status != last or good:
            write({"what": "client", "mark": here, "is": "answered" if good else "not answered", "status": status})
        if good:
            return True
        last = status
        time.sleep(pause)


def watch(write, key, call=call, pause=3.0, patience=900.0, clock=time.monotonic):
    """The key must work first. Then the first of three refusals in a row counts, so that one hiccup is not a refusal."""
    here, begin, n, worked, refused = mark(key), clock(), 0, None, []
    while clock() - begin < patience:
        n += 1
        status, good = call(n, key)
        if good:
            if worked is None:
                write({"what": "watch", "mark": here, "is": "works"})
            worked, refused = clock(), []
        elif status in (401, 403) and worked is not None:
            refused.append(status)
            if len(refused) == 3:
                write({"what": "watch", "mark": here, "is": "refused", "status": status, "calls": n})
                return
        else:
            refused = []
        time.sleep(pause)
    write({"what": "watch", "mark": here, "is": "still works" if worked is not None and not refused else "unclear"})


def main(argv):
    write = lambda line: print(json.dumps(line), flush=True)
    if argv == ["--ready"]:
        return 0 if os.path.exists(READY) else 1
    if argv in (["serve"], ["watch"]):
        with open(os.environ["KEY"]) as f:
            mine = f.read().strip()
        if not mine:
            write({"what": argv[0] if argv == ["watch"] else "client", "is": "no key"})
            return 1
    if argv == ["serve"]:
        signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))   # the first program of a container does not end by itself
        if serve(write, mine):
            with open(READY, "w"):
                pass
        while True:
            time.sleep(60)
    if argv == ["watch"]:
        watch(write, mine, pause=float(os.environ.get("PAUSE", "3")), patience=float(os.environ.get("PATIENCE", "900")))
        return 0
    print("usage: see the top of this file", file=sys.stderr)
    return 3


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
