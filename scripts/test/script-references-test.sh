#!/usr/bin/env bash
# Offline check that the scripts this repository runs, or tells a person to run, exist. No cluster, no network.
#  1 references: every script name (*.sh, *.py) in scripts/, install.sh, the README files, showroom/ and gitops/ is a file
#    of the repository. A name counts as a whole: key.sh is not model-key.sh.
#  2 calls between shell scripts: every path built from the script's own directory, and every relative path that is
#    sourced or executed, is resolved against the calling script. Broken copies then prove that each style is caught.
#    A name that is built at run time is listed, not checked.
#  3 steps of the installer: runs each step of install-step.sh in a copy in which every other script only writes down its
#    call. The steps are those of the chart, exactly the ones listed here and in that order. Each must call its scripts, in
#    that order, and a script that fails must show in the output. A script that cannot be executed stays so in the copy.
#  4 execution: every script with a first line #! can be executed, here and in Git, except the one that Jobs give to python3.
#  5 old labels: none of the mockup's words that part 10 of the plan changed comes back.
# Usage: scripts/test/script-references-test.sh
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
cd "$ROOT"
W="$(mktemp -d "${TMPDIR:-/tmp}/script-references-test.XXXXXX")"
trap 'rm -rf "$W"' EXIT
pass=0 fail=0
ok() { pass=$((pass + 1)); }
bad() { fail=$((fail + 1)); echo "FAIL $*" >&2; }

# ---- 1 references -----------------------------------------------------------------------------------------------
# the files of the work tree (tracked or new, not ignored) that exist on disk: a deletion counts before it is committed
files() { git ls-files --cached --others --exclude-standard "$@" | while IFS= read -r f; do [ ! -e "$f" ] || printf '%s\n' "$f"; done; }
files > "$W/tracked"
{
  files scripts install.sh README.md apps/README.md contracts/README.md gitops showroom \
    | grep -v '^scripts/test/script-references-test.sh$' | while read -r f; do { grep -InoE '(^|[^$A-Za-z0-9_./-])[A-Za-z0-9_./-]+\.(sh|py|mjs)\b|scripts/[A-Za-z0-9_./-]+\.(sh|py|mjs)\b' "$f" || true; } \
      | sed -E "s|^([0-9]+:)[^A-Za-z0-9_./-]|\\1|; s|^|$f:|"; done
} > "$W/refs"
while IFS= read -r line; do
  ref="${line##*:}" where="${line%:*}" file="${line%%:*}"
  case "$ref" in
    *scripts/*) want="scripts/${ref##*scripts/}"; exact=1;;                 # a repository path, whatever prefix it has
    /*) continue;;                                                           # a path inside a pod
    ./install.sh) want=install.sh; exact=1;;
    */*) want="$ref"; while [ "$want" != "${want#../}" ] || [ "$want" != "${want#./}" ]; do want="${want#../}"; want="${want#./}"; done; exact=0;;
    *) want="$ref"; exact=0;;                                                # a bare name: a script next to it
  esac
  if [ "$exact" = 1 ]; then grep -qxF "$want" "$W/tracked"
  else grep -qE "(^|/)$(printf '%s' "$want" | sed 's/[.]/\\./g')\$" "$W/tracked"; fi && ok || bad "$where names $ref, which is not a tracked file"
done < "$W/refs"
echo "references: $(wc -l < "$W/refs" | tr -d ' ') script names checked"

# ---- 2 calls between shell scripts ------------------------------------------------------------------------------
cat > "$W/calls.py" <<'PY'
"""calls.py <root> <file with the repository's paths>: checks the calls between the shell scripts under <root>."""
import os, re, sys
root, listing = sys.argv[1:3]
paths = set(open(listing).read().split("\n")) - {""}
names = {os.path.basename(p) for p in paths}
SELF_TEST = "scripts/test/script-references-test.sh"   # holds the broken examples
shell = sorted(p for p in paths if p.endswith(".sh") and p != SELF_TEST
               and (p == "install.sh" or p.startswith(("scripts/", "gitops/"))))
EXT = r"\.(?:sh|py|mjs|js)(?![\w-])"
ME = r"(?:\$0|\$\{0\}|\$\{BASH_SOURCE(?:\[0\])?\}|\$BASH_SOURCE)"
VAR = r"\$(?:\{(\w+)\}|(\w+))"

def norm(p):
    p = os.path.normpath(p)
    return "" if p == "." else p

def load(f):
    """The script without quotes and comment lines; its own directory written as @."""
    t = open(os.path.join(root, f), encoding="utf-8").read().replace("\\\n", " ")
    t = "\n".join(l for l in t.split("\n") if not re.match(r"\s*#", l)).replace("@", " ")
    t = re.sub(r"[\"']", "", t)
    t = re.sub(r"\$\((?:realpath|readlink -f) +(" + ME + r")\)", r"\1", t)
    t = re.sub(r"\$\( *dirname +(?:-- +)?" + ME + r" *\)|`dirname +" + ME + r"`|\$\{(?:0|BASH_SOURCE(?:\[0\])?)%/\*\}", "@", t)
    return t

text = {f: load(f) for f in shell}
def own_dirs(f):
    d = [os.path.dirname(f)]
    return d + ["scripts"] if f.startswith("scripts/test/") else d

def dirs_of(expr, f, vs):
    """The directories a path expression may mean; None when it does not start at the script's own directory."""
    if expr.startswith("@"):
        return {norm(os.path.join(d, expr[1:].lstrip("/"))) for d in own_dirs(f)}
    m = re.match(VAR, expr)
    if m and (m[1] or m[2]) in vs:
        return {norm(os.path.join(d, expr[m.end():].lstrip("/"))) for d in vs[m[1] or m[2]]}
    return None

CD = r"\$\( *cd +(?:-P +)?([^\s()&;]+)(?: *\d?>\S+)* *(?:&&|;) *pwd(?: -P)? *\)"
def variables(f, seen=()):
    vs = {}
    if f in seen or f not in text:
        return vs
    for _ in range(4):   # until sources and variables set from other variables are known
        for m in re.finditer(r"(?:^|[\s;&|({])(?:\.|source) +([^\s;&|)]+)", text[f], re.M):
            for p in dirs_of(m[1], f, vs) or ():
                for k, v in variables(p, (*seen, f)).items():
                    vs.setdefault(k, set()).update(v)
        for m in re.finditer(r"(?:^|[\s;&(])(\w+)=(?:" + CD + r"([\w./-]*)|([@$][^\s;&|()]*))", text[f], re.M):
            d = dirs_of(m[2] + (m[3] or "") if m[2] else m[4], f, vs)
            if d is not None:
                vs.setdefault(m[1], set()).update(d)
    return vs

checked, bad, dynamic = 0, [], set()
def need(f, shown, options):
    global checked
    checked += 1
    if not any(o in paths for o in options):
        bad.append("%s calls %s: %s is not in the repository" % (f, shown.replace("@", "<its own directory>"), " or ".join(sorted(options))))

for f in shell:
    vs, t = variables(f), text[f]
    t = re.sub(CD, r"\1", t)
    for m in re.finditer(r"(?:@|" + VAR + r")/[\w./-]+" + EXT, t):
        d = dirs_of(m[0], f, vs)
        if d is not None:
            need(f, m[0], d)
        elif "/scripts/" in m[0]:
            need(f, m[0], {"scripts/" + m[0].rsplit("/scripts/", 1)[1]})
        elif m[0].endswith(".sh"):
            checked += 1
            if os.path.basename(m[0]) not in names:
                bad.append("%s calls %s: no script of that name in the repository" % (f, m[0]))
    # sourced or executed relative paths: from the script's directory, a directory it changes to, or the repository root
    bases = set(own_dirs(f)) | {""}
    for m in re.finditer(r"(?:^|[\s;&|(])cd +([^\s;&|)]+)", t, re.M):
        bases |= dirs_of(m[1], f, vs) or set()
    run = r"(?:^|[\s;&|({`])(?:\.|source|bash|sh|exec|python3|node) +(?:-\w+ +)*((?:\.{1,2}/)*\w[\w./-]*" + EXT + ")"
    for m in list(re.finditer(run, t, re.M)) + list(re.finditer(r"(?:^|[\s;&|({`])(\.{1,2}/[\w./-]+" + EXT + ")", t, re.M)):
        need(f, m[1], {norm(os.path.join(b, m[1])) for b in bases})
    for m in re.finditer(r"[^\s;&|()]*" + VAR + r"[\w-]*\.(?:sh|py|mjs)(?![\w-])", t):
        dynamic.add("%s: %s" % (f, m[0].replace("@", "<its own directory>")))

for b in bad:
    print("FAIL " + b)
print("calls between scripts: %d checked in %d shell scripts, %d missing; names built at run time, not checked: %s"
      % (checked, len(shell), len(bad), "; ".join(sorted(dynamic)) or "none"))
sys.exit(1 if bad else 0)
PY
if python3 "$W/calls.py" "$ROOT" "$W/tracked"; then ok; else bad "a script calls a script that does not exist (above)"; fi

# Each broken example is appended to a copy of a kept script; the check must fail and name the missing script. The good
# examples use the same styles for scripts that exist and must pass.
M="$W/mutant"; mkdir -p "$M"
example() {   # example <caught|passes> <script to extend> <lines to append>
  local want="$1" f="$2" out rc=0
  rm -rf "$M"; mkdir -p "$M"
  grep -E '\.sh$' "$W/tracked" | while IFS= read -r p; do mkdir -p "$M/$(dirname "$p")"; cp "$p" "$M/$p"; done
  printf '\n%s\n' "$3" >> "$M/$f"
  out="$(python3 "$W/calls.py" "$M" "$W/tracked")" || rc=$?
  if [ "$want" = caught ]; then
    if [ "$rc" = 1 ] && grep -qE "^FAIL $f calls .*no-such-script\.sh" <<<"$out"; then ok; else bad "a broken call in $f was not caught: $3"; fi
  elif [ "$rc" = 0 ]; then ok; else bad "a good call in $f was refused: $3: $out"; fi
}
k=scripts/images.sh
example caught $k '"$(dirname "$0")/no-such-script.sh" break-glass on'
example caught $k '"$(dirname "$0")"/no-such-script.sh'
example caught $k '. "$(dirname "${BASH_SOURCE[0]}")/no-such-script.sh"'
example caught $k 'source "${BASH_SOURCE[0]%/*}/no-such-script.sh"'
example caught $k 'DIR="$(cd "$(dirname "$0")" && pwd)"; "$DIR/no-such-script.sh"'
example caught $k 'HERE="$(dirname "$0")"
if "${HERE}/no-such-script.sh" on; then :; fi'
example caught $k 'HERE="$(cd "$(dirname "$0")" && pwd)"
ROOT="$(cd "$HERE/.." && pwd)"
"$ROOT/scripts/no-such-script.sh"'
example caught $k '"$SOME_DIR/no-such-script.sh"'
example caught $k 'bash no-such-script.sh'
example caught $k '. ./no-such-script.sh'
example caught $k '"$(dirname "$0")/test/../no-such-script.sh"'
example passes $k '"$(dirname "$0")/status.sh"; . "$(dirname "$0")/owner.sh"
HERE="$(cd "$(dirname "$0")" && pwd)"; "$HERE/model-key.sh"; "$HERE/../install.sh"'
# a script of the same name in another directory is not the one called: install-test.sh exists only in scripts/test
lib="$(python3 - "$W/calls.py" "$M" "$W/tracked" "$k" <<'PY'
import subprocess, sys
calls, m, tracked, k = sys.argv[1:]
open(m + "/" + k, "a").write('\n. "$(dirname "$0")/install-test.sh"\n')
r = subprocess.run([sys.executable, calls, m, tracked], capture_output=True, text=True)
print("caught" if r.returncode == 1 and "scripts/install-test.sh is not in the repository" in r.stdout else "missed")
PY
)"
if [ "$lib" = caught ]; then ok; else bad "a call of scripts/install-test.sh was taken for scripts/test/install-test.sh"; fi

# ---- 3 steps of the installer -----------------------------------------------------------------------------------
T="$W/tree"; mkdir -p "$T/bin"; LOG="$W/calls"
files scripts | grep -E '\.(sh|py)$' | while IFS= read -r f; do
  mkdir -p "$T/$(dirname "$f")"
  printf '#!/bin/sh\necho "%s${*:+ $*}" >> "%s"\n[ "%s" != "$BREAK" ]\n' "$f" "$LOG" "$f" > "$T/$f"
  if [ -x "$f" ]; then chmod +x "$T/$f"; fi
done
cp scripts/install-step.sh "$T/scripts/install-step.sh"; cp -R gitops "$T/gitops"
printf '#!/bin/sh\nexit 0\n' > "$T/bin/oc"; chmod +x "$T/bin/oc"
step() { : > "$LOG"; rc=0; out="$(cd "$T" && env -u KUBERNETES_SERVICE_HOST BREAK="$2" PATH="$T/bin:$PATH" bash scripts/install-step.sh "$1" 2>&1)" || rc=$?; }
expected() {   # the scripts of each step, in their order
  case "$1" in
    operators) echo "scripts/ensure-operators.py";;
    rhoai) echo "scripts/rhoai-enable.sh gitops/platform/rhoai/dsc-base.yaml"; echo "scripts/registry-enable.sh";;
    images) echo "scripts/images.sh";;
    demo) echo "scripts/groups.sh"; echo "scripts/demo.sh";;
    showroom) echo "scripts/showroom.sh";;
    gateway) echo "scripts/ensure-operators.py"; echo "scripts/gateway-enable.sh";;
    secrets) echo "scripts/model-setup.sh";;
    model-key) echo "scripts/model-key.sh";;
    status) echo "scripts/status.sh --installing";;
  esac
}
steps="$(sed -nE 's/^ +- \{part: [a-z]+, name: ([a-z-]+),.*/\1/p' gitops/bootstrap/values.yaml | tr '\n' ' ')"
want="operators rhoai images demo showroom gateway secrets model-key status "
[ "$steps" = "$want" ] && ok || bad "the chart has the steps $steps, this test knows $want"
[ "$(grep -cE '^ +- ' gitops/bootstrap/values.yaml)" = "$(wc -w <<<"$steps" | tr -d ' ')" ] && ok || bad "a step of the chart is written in a way that this test does not read"
[ "$(sed -n 's/^# Steps, in order: \([a-z| -]*\) (.*/\1 /p' scripts/install-step.sh | sed 's/| //')" = "$want" ] && ok || bad "the first lines of install-step.sh name other steps"
[ "$(sed -nE 's/^([a-z-]+)\)$/\1/p' scripts/install-step.sh | tr '\n' ' ')" = "$want" ] && ok || bad "install-step.sh has other steps"
for s in $steps; do
  want="$(expected "$s")"
  [ -n "$want" ] && ok || { bad "step $s is not known to this test"; continue; }
  step "$s" ""
  if [ "$rc" = 0 ] && [ "$(cat "$LOG")" = "$want" ] && ! grep -qE 'WARN|No such file|not found' <<<"$out"; then ok; else bad "step $s ended with $rc and called: $(tr '\n' ',' < "$LOG") $out"; fi
  while IFS= read -r c; do   # each of its scripts fails once
    step "$s" "${c%% *}"
    if [ "$rc" != 0 ] || grep -q '^WARN: ' <<<"$out"; then ok; else bad "step $s hides that ${c%% *} failed"; fi
  done <<<"$want"
done
step no-such-step ""; [ "$rc" = 2 ] && ok || bad "an unknown step ended with $rc"

# ---- 5 old labels -----------------------------------------------------------------------------------------------
# Words of the first mockup that claim what the demo does not do (the product is the Dust advisor: gusts, no turbulence forecast). None may come back, in any file of the repository.
OLD='CAMS dust optical depth|granite-ttm-vis|dust-risk v1\.4|Checked by Granite Guardian|Replaying a past storm|1\.1 t more fuel|[Bb]umpy air|[Dd]ust and turbulence'
found="$(grep -v '^scripts/test/script-references-test.sh$' "$W/tracked" | while IFS= read -r f; do grep -IlE "$OLD" "$f" || true; done)"
if [ -z "$found" ]; then ok; else bad "old labels of the mockup in: $found"; fi
printf 'x\nChecked by Granite Guardian\n' > "$W/planted"
if grep -qE "$OLD" "$W/planted"; then ok; else bad "the check of old labels finds nothing"; fi
printf '<title>Dust and turbulence advisor</title>\n' > "$W/planted"
if grep -qE "$OLD" "$W/planted"; then ok; else bad "the check of old labels misses the old name"; fi

# The guide and the slides name the models that answer, and no Granite model is one of them.
rc=0; grep -rqi granite showroom || rc=$?   # 0 found, 1 not found, more: could not read
if [ "$rc" = 1 ]; then ok; else bad "the guide or the slides speak of a Granite model, or cannot be read (grep ended with $rc)"; fi

# ---- 4 execution ------------------------------------------------------------------------------------------------
while IFS= read -r f; do
  [ "$(head -c 2 "$f")" = '#!' ] && [ "$f" != gitops/platform/model/model-key.py ] || continue
  mode="$(git ls-files -s -- "$f" | cut -d ' ' -f 1)"
  if [ -x "$f" ] && [ "${mode:-100755}" = 100755 ]; then ok; else bad "$f cannot be executed. To repair: chmod +x and git add"; fi
done < <(grep -E '\.(sh|py)$' "$W/tracked")

if [ "$fail" = 0 ]; then echo "OK: $pass checks"; else echo "$fail of $((pass + fail)) checks failed" >&2; exit 1; fi
