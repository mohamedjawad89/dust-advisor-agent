#!/usr/bin/env python3
"""Looks for things that must not be public, before every push: in the files as they are now, and in every file, path and
message of every commit that any branch or tag holds. Once pushed, a deleted file is still public. What no branch or tag
reaches any more is not looked at, because a push does not send it.

    scripts/test/public-test.py                 keys, passwords, tokens, the address of a model service, sign-ins in
                                                addresses, local paths, private addresses, e-mail
    PRIVATE_WORDS=<file> scripts/test/public-test.py    also the regular expressions in that file, one on each line. Keep
                                                        names that must not be public there, outside this repository

It names the place and the kind of a finding, never the text. A path or a branch name that is itself a finding is not
printed either: it gets the id of a commit or object, or its number in a list of git. A commit or tag by anybody but the
expected author is a finding too: without an author set, git takes the name of the computer. It also lists how many authors,
large files and archives there are, and branches and tags, for the person who approves the push. It cannot find everything.
Python 3.9 and git, no network."""
import hashlib, os, re, subprocess, sys

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
# Who may be author, committer or tagger: the SHA-256 of "Name <address>", as printed by
# git log -1 --format="%an <%ae>" | tr -d "\n" | shasum -a 256
AUTHORS = {"63702254b75977ac8da379f6b06ccafbb3fdbd83f2a1291613b18c1d02a4e90d"}
KINDS = {
    "private key": r"-----BEGIN [A-Z ]*PRIVATE KEY-----",
    "key of a model service": r"\bsk-[A-Za-z0-9_-]{12,}",
    "token of a Git host": r"\b(?:gh[pousr]_[A-Za-z0-9]{20,}|github_pat_\w{20,}|glpat-[\w-]{16,})",
    "key of a cloud": r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b|\bAIza[\w-]{30,}",
    "token of a chat service": r"\bxox[abprs]-[\w-]{10,}",
    "token of OpenShift": r"\bsha256~[\w-]{20,}",
    "signed token": r"\beyJ[\w-]{10,}\.eyJ[\w-]{10,}",
    "sign-in in an address": r"\bhttps?://[^\s/@:\"'$%{}<>]+:[^\s/@\"'$%{}<>]+@",
    "local path": r"(?:/Users/|/home/|[A-Z]:\\Users\\)(?!default\b)[A-Za-z0-9._-]+",
    "private address": r"\b(?:10(?:\.\d{1,3}){3}|192\.168(?:\.\d{1,3}){2}|172\.(?:1[6-9]|2\d|3[01])(?:\.\d{1,3}){2})\b",
    "e-mail address": r"\b[\w.+-]+@(?!(?:[\w-]+\.)*example\.(?:com|org|net|test)\b)[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[a-z]{2,}\b",
    "address of a cluster": r"\bapps\.(?!(?:[\w-]+\.)*example\.(?:com|test)\b)[a-z0-9-]+(?:\.[a-z0-9-]+)+\b",
}
# Names that only look like a finding, and the made-up keys of the tests, which say so where they start.
FINE = {
    "key of a model service": r"^sk-(?:test|SECRET|oai-SECRET)-",
    "e-mail address": r"^noreply@anthropic\.com$|\.(?:example|invalid|svc)$",
    "address of a cluster": r"^apps\.kubernetes\.io|^apps\.openshift\.io",
}
# A setting with a value written out: NAME=value, "name": "value", or the name and value of a container's setting. A key can
# look like anything, so for these names every value is a finding, except those of NO_VALUE.
VALUE = r"""(\\?"[^"\n]*"|'[^'\n]*'|[^\s,;)}\]]+)"""
SECRET = r"[\w.-]*(?:password|passwd|passphrase|secret|token|[_-]key|apikey)"
ADDRESS = r"(?:PROVIDER(?:_FALLBACK)?_ENDPOINT|(?:MAIN|SECOND)_HOST)"
SETTING = r"""(?i)(?<![\w.-])\w*?(?:%%s)\\?["']?[ \t]*(?:=(?!=)|:(?!=))[ \t]*%s|\bname\\?["']?:\s*["']?(?:%%s)["']?\s*,?\s*["']?value["']?:[ \t]*%s""" % (VALUE, VALUE)
SETTINGS = {"password or key in a setting": re.compile(SETTING % (SECRET, SECRET)), "address of a model service": re.compile(SETTING % (ADDRESS, ADDRESS))}
# The two lines of install.env that hold a key, read as install.sh reads them. Any character can be in a key, so here all
# of the line counts and nothing is an exception. Also when the line is commented out.
KEY_LINE = re.compile(r"^[ \t]*(?:#[ \t]*)*(?:export[ \t]+)?PROVIDER(?:_FALLBACK)?_KEY=(.*)$", re.M)
# Compared with the whole value: what a program fills in, code, and the made-up values of the tests.
NO_VALUE = re.compile(r"""\W*|\$[A-Za-z_({].*|%s(?:\W.*)?|[\[({<].*|r["'].*|\w+\(.*|lambda:?|(?i:true|false|none|null)|KEYS?2?|self\.\w+
    |stops|from-the-shell|from-outside|SENTINEL|0123456789abcdef|maas-upstream-(?:%s-%s|\$n-\$.*|other)|password:\ |eyJ|m\.on_offer\(\{"data":""", re.X | re.S)
RESERVED = re.compile(r"(?:https?://)?(?:[^/@\s]*@)?(?:[\w-]+\.)*(?:example\.(?:com|net|org)|example|test|invalid|localhost)(?:[:/\\].*)?", re.I | re.S)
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
    for kind, pattern in SETTINGS.items():
        for m in pattern.finditer(text):
            value = (m[1] or m[2] or "").strip("\\\"'")
            if not NO_VALUE.fullmatch(value) and not (kind.startswith("address") and RESERVED.fullmatch(value)):
                found.setdefault(kind, []).append(text.count("\n", 0, m.start()) + 1)
    for m in KEY_LINE.finditer(text):
        if m[1].strip() not in ("", '""', "''"):
            found.setdefault("password or key in a setting", []).append(text.count("\n", 0, m.start(1)) + 1)
    return found


def scan(root, private=()):
    """Findings, and what a person should look at."""
    kinds = {k: re.compile(p) for k, p in KINDS.items()}
    kinds.update({"private word %d" % n: re.compile(w, re.I) for n, w in enumerate(private, 1)})
    findings, big = set(), set()

    def check(where, text):
        for kind, lines in look(kinds, text).items():
            findings.add("%s: %s, line %s" % (where, kind, ", ".join(map(str, sorted(set(lines))[:5]))))

    def safe(name, instead):
        """A path or name as it is, or something else that finds it when it must not be shown. A finding of its own then."""
        kinds_of_it = look(kinds, name)
        for kind in kinds_of_it:
            findings.add("%s: %s, in the name itself" % (instead, kind))
        return instead if kinds_of_it else name

    # as they are now, committed or not
    for n, name in enumerate(git("ls-files", "-z", "--cached", "--others", "--exclude-standard", root=root).decode("utf-8", "surrogateescape").split("\0"), 1):
        path = os.path.join(root, name)
        if not name or not os.path.lexists(path):
            continue
        shown = safe(name, "file number %d of git ls-files --cached --others --exclude-standard" % n)
        if os.path.realpath(os.path.dirname(path)) != os.path.join(os.path.realpath(root), os.path.dirname(name)).rstrip("/"):
            continue   # behind a link that replaced a folder: not in this repository
        if os.path.islink(path):   # git keeps the target's name, not what is there
            check(shown, os.readlink(path))
        elif os.path.isfile(path):
            with open(path, "rb") as f:
                check(shown, f.read().decode("utf-8", "replace"))
    commit = ""
    for name in git("log", "--all", "-m", "--format=%x01%H", "--name-only", "-z", root=root).decode("utf-8", "replace").split("\0"):
        if name.strip("\n").startswith("\1"):
            commit, _, name = name.strip("\n")[1:].partition("\n")
        if name:
            safe(name, "a path in commit " + commit[:10])
    refs = [safe(name, "name number %d of git for-each-ref" % n) for n, name in enumerate(git("for-each-ref", "--format=%(refname:short)", root=root).decode("utf-8", "replace").splitlines(), 1)]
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
            shown = safe(names[sha], "a path of object " + sha[:10])
            if int(size) > LARGE or re.search(ARCHIVE, names[sha], re.I):
                big.add("%s (%d kB)" % (shown, int(size) // 1024))
            check("%s in history (%s)" % (shown, sha[:10]), body.decode("utf-8", "replace"))
        elif kind in ("commit", "tag"):   # its first lines name the author, who is only compared
            head, _, text = body.decode("utf-8", "replace").partition("\n\n")
            for role in ("author", "committer") if kind == "commit" else ("tagger",):
                who = re.search((r"^%s (.*) \d+ [+-]\d+$" % role).encode(), body.partition(b"\n\n")[0], re.M)
                if not who or hashlib.sha256(who[1]).hexdigest() not in AUTHORS:
                    findings.add("%s %s: the %s is not the expected one" % (kind, sha[:10], role))
            check("message of %s %s" % (kind, sha[:10]), text)
            for line in head.splitlines():
                if kind == "tag" and line.startswith("tag "):
                    safe(line[4:], "name in tag " + sha[:10])
    return sorted(findings), sorted(big), count, refs


def main():
    private = []
    if os.environ.get("PRIVATE_WORDS"):
        with open(os.environ["PRIVATE_WORDS"]) as f:
            private = [w.strip() for w in f if w.strip() and not w.startswith("#")]
    for n, word in enumerate(private, 1):
        try:
            re.compile(word)
        except re.error:
            sys.exit("private word %d is not a regular expression" % n)   # not the word
    findings, big, count, refs = scan(ROOT, private)
    who = set(git("log", "--all", "--format=%an <%ae>%n%cn <%ce>").decode().splitlines())
    who |= set(git("for-each-ref", "refs/tags", "--format=%(taggername) %(taggeremail)").decode().splitlines()) - {"", " "}
    trailers = sorted(set(git("log", "--all", "--format=%(trailers:only)").decode().split("\n")) - {""})
    print("objects in history: %d, private words: %d" % (count, len(private)))
    print("branches and tags: " + ", ".join(refs))
    print("authors, committers and taggers: %d, different trailers: %d. To see them: git log --all --format='%%an <%%ae> %%cn <%%ce> %%(trailers)' | sort -u" % (len(who), len(trailers)))
    print("large files, archives and logs: " + (", ".join(big) or "none"))
    for f in findings:
        print("FOUND " + f)
    print("%d findings" % len(findings))
    return 1 if findings else 0


if __name__ == "__main__":
    sys.exit(main())
