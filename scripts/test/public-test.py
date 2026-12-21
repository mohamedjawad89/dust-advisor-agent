#!/usr/bin/env python3
"""Looks for things that must not be public, before every push: in the files as they are now, and in every file, path and
message of every commit that any branch or tag holds. Once pushed, a deleted file is still public.

    scripts/test/public-test.py                 keys, tokens, sign-ins in addresses, local paths, private addresses, e-mail
    PRIVATE_WORDS=<file> scripts/test/public-test.py    also the regular expressions in that file, one on each line. Keep
                                                        names that must not be public there, outside this repository

It names the place and the kind of a finding, never the text. It also lists who wrote the commits, how many large files
and archives there are, and branches and tags, for the person who approves the push. It cannot find everything.
Python 3.9 and git, no network."""
import os, re, subprocess, sys

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
KINDS = {
    "private key": r"-----BEGIN [A-Z ]*PRIVATE KEY-----",
    "key of a model service": r"\bsk-[A-Za-z0-9_-]{12,}",
    "token of a Git host": r"\b(?:gh[pousr]_[A-Za-z0-9]{20,}|github_pat_\w{20,}|glpat-[\w-]{16,})",
    "key of a cloud": r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b|\bAIza[\w-]{30,}",
    "token of a chat service": r"\bxox[abprs]-[\w-]{10,}",
    "token of OpenShift": r"\bsha256~[\w-]{20,}",
    "signed token": r"\beyJ[\w-]{10,}\.eyJ[\w-]{10,}",
    "sign-in in an address": r"\bhttps?://[^\s/@:\"'$%{}<>]+:[^\s/@\"'$%{}<>]+@",
    "password": r"(?i)\b(?:password|passwd|client_secret|api[_-]?key)[\"']?\s*[:=]\s*[\"']?(?=[^\s\"']*\d)[A-Za-z0-9+/_-]{12,}",
    "local path": r"(?:/Users/|/home/|[A-Z]:\\Users\\)(?!default\b)[A-Za-z0-9._-]+",
    "private address": r"\b(?:10(?:\.\d{1,3}){3}|192\.168(?:\.\d{1,3}){2}|172\.(?:1[6-9]|2\d|3[01])(?:\.\d{1,3}){2})\b",
    "e-mail address": r"\b[\w.+-]+@(?!(?:[\w-]+\.)*example\.(?:com|org|net|test)\b)[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[a-z]{2,}\b",
    "address of a cluster": r"\bapps\.(?!(?:[\w-]+\.)*example\.(?:com|test)\b)[a-z0-9-]+(?:\.[a-z0-9-]+)+\b",
}
# Made-up keys of the tests say so themselves. The rest are names that only look like a finding.
FINE = {
    "key of a model service": r"(?i)test|secret|fake|sample|example",
    "password": r"(?i)test|secret|fake|sample|example|0123456789abcdef",
    "e-mail address": r"^noreply@anthropic\.com$|\.(?:example|invalid|svc)$",
    "address of a cluster": r"^apps\.kubernetes\.io|^apps\.openshift\.io",
}
LARGE = 1 << 20
ARCHIVE = r"\.(?:zip|tar|t?gz|tgz|bz2|xz|7z|jar|war|p12|jks|pfx|har|log|sqlite|db)$"


def git(*args, **kw):
    return subprocess.run(["git", "-C", kw.pop("root", ROOT), *args], stdout=subprocess.PIPE, check=True, **kw).stdout


def look(kinds, text):
    """The kinds of finding in a text, each with its lines."""
    found = {}
    for kind, pattern in kinds.items():
        for m in pattern.finditer(text):
            if not re.search(FINE.get(kind, r"(?!)"), m[0]):
                found.setdefault(kind, []).append(text.count("\n", 0, m.start()) + 1)
    return found


def scan(root, private=()):
    """Findings, and what a person should look at."""
    kinds = {k: re.compile(p) for k, p in KINDS.items()}
    kinds.update({"private word %d" % n: re.compile(w, re.I) for n, w in enumerate(private, 1)})
    findings, big = set(), set()

    def check(where, text):
        for kind, lines in look(kinds, text).items():
            findings.add("%s: %s, line %s" % (where, kind, ", ".join(map(str, sorted(set(lines))[:5]))))

    for name in git("ls-files", "-z", "--cached", "--others", "--exclude-standard", root=root).decode().split("\0"):   # as they are now
        path = os.path.join(root, name)
        if name and os.path.isfile(path):
            with open(path, "rb") as f:
                check(name, f.read().decode("utf-8", "replace"))
    for name in set(git("log", "--all", "-m", "--format=", "--name-only", "-z", root=root).decode("utf-8", "replace").split("\0")) - {""}:
        check("a path in history (git log --all --name-only)", name)
    # every object that a branch, tag or other name reaches. One reading of each, however many commits hold it
    names = {}
    for line in git("rev-list", "--objects", "--all", root=root).decode("utf-8", "replace").splitlines():
        sha, _, name = line.partition(" ")
        names.setdefault(sha, name)
    out = git("cat-file", "--batch", root=root, input="".join(s + "\n" for s in names).encode())
    at, count = 0, 0
    while at < len(out):
        end = out.index(b"\n", at)
        sha, kind, size = out[at:end].decode().split()
        body = out[end + 1:end + 1 + int(size)]
        at, count = end + 2 + int(size), count + 1
        if kind == "blob":
            if int(size) > LARGE or re.search(ARCHIVE, names[sha], re.I):
                big.add("%s (%d kB)" % (names[sha], int(size) // 1024))
            check("%s in history (%s)" % (names[sha], sha[:10]), body.decode("utf-8", "replace"))
        elif kind in ("commit", "tag"):   # without its first lines: those name the author, who is listed below
            check("message of %s %s" % (kind, sha[:10]), body.decode("utf-8", "replace").partition("\n\n")[2])
    return sorted(findings), sorted(big), count


def main():
    private = []
    if os.environ.get("PRIVATE_WORDS"):
        with open(os.environ["PRIVATE_WORDS"]) as f:
            private = [w.strip() for w in f if w.strip() and not w.startswith("#")]
    findings, big, count = scan(ROOT, private)
    who = sorted(set(git("log", "--all", "--format=%an <%ae>%n%cn <%ce>").decode().splitlines()))
    trailers = sorted(set(git("log", "--all", "--format=%(trailers:only)").decode().split("\n")) - {""})
    print("objects in history: %d, private words: %d" % (count, len(private)))
    print("branches and tags: " + ", ".join(git("for-each-ref", "--format=%(refname:short)").decode().split()))
    print("authors and committers: %d, trailers: %d. To see them: git log --all --format='%%an <%%ae> %%cn <%%ce> %%(trailers)' | sort -u" % (len(who), len(trailers)))
    print("large files, archives and logs: " + (", ".join(big) or "none"))
    for f in findings:
        print("FOUND " + f)
    print("%d findings" % len(findings))
    return 1 if findings else 0


if __name__ == "__main__":
    sys.exit(main())
