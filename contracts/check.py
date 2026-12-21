#!/usr/bin/env python3
"""Checks tool calls against the contract: the schema, the tool list and the rules a schema cannot express.

  contracts/check.py FILE...    each file holds {"request", "result"}, or {"calls": [...]} for the calls of one answer

Python 3.9 or later, standard library only. The schema reader covers the keywords this contract uses and refuses any other.
"""
import json, pathlib, re, sys
from datetime import datetime

HERE = pathlib.Path(__file__).resolve().parent
SCHEMA = json.loads((HERE / "advisor.schema.json").read_text())
TOOLS = {t["name"]: t for t in json.loads((HERE / "tools.json").read_text())["tools"]}
TYPES = {"object": lambda v: isinstance(v, dict), "array": lambda v: isinstance(v, list), "string": lambda v: isinstance(v, str),
         "boolean": lambda v: isinstance(v, bool), "null": lambda v: v is None,
         "number": lambda v: isinstance(v, (int, float)) and not isinstance(v, bool),
         "integer": lambda v: not isinstance(v, bool) and (isinstance(v, int) or isinstance(v, float) and v.is_integer())}
KNOWN = {"$ref", "$defs", "$schema", "$id", "title", "description", "type", "enum", "const", "required", "properties", "additionalProperties",
         "items", "minItems", "maxItems", "uniqueItems", "pattern", "minLength", "maxLength", "minimum", "maximum", "anyOf", "allOf", "if", "then", "else"}


def same(a, b):
    return a == b and isinstance(a, bool) == isinstance(b, bool)


def errors(schema, v, at="$"):
    """The ways v breaks the schema, as texts."""
    if schema is True or schema is False:
        return [] if schema else [at + ": not allowed here"]
    unknown = set(schema) - KNOWN
    if unknown:
        raise ValueError("schema keyword not supported: " + ", ".join(sorted(unknown)))
    out = []
    if "$ref" in schema:
        out += errors(SCHEMA["$defs"][schema["$ref"].rsplit("/", 1)[1]], v, at)
    if "type" in schema:
        types = schema["type"] if isinstance(schema["type"], list) else [schema["type"]]
        if not any(TYPES[t](v) for t in types):
            return out + ["%s: is not %s" % (at, " or ".join(types))]
    if "enum" in schema and not any(same(v, e) for e in schema["enum"]):
        out.append("%s: %r is not one of the allowed values" % (at, v))
    if "const" in schema and not same(v, schema["const"]):
        out.append("%s: is not %r" % (at, schema["const"]))
    if isinstance(v, str):
        if "pattern" in schema and not re.search(schema["pattern"], v):
            out.append("%s: %r has the wrong form" % (at, v))
        if not schema.get("minLength", 0) <= len(v) <= schema.get("maxLength", 10 ** 9):
            out.append(at + ": wrong length")
    if TYPES["number"](v) and not schema.get("minimum", v) <= v <= schema.get("maximum", v):
        out.append("%s: %s is out of range" % (at, v))
    if isinstance(v, list):
        if not schema.get("minItems", 0) <= len(v) <= schema.get("maxItems", 10 ** 9):
            out.append(at + ": wrong number of items")
        if schema.get("uniqueItems") and len({json.dumps(x, sort_keys=True) for x in v}) < len(v):
            out.append(at + ": repeated item")
        for i, x in enumerate(v):
            out += errors(schema.get("items", True), x, "%s[%d]" % (at, i))
    if isinstance(v, dict):
        out += ["%s: %s is missing" % (at, k) for k in schema.get("required", []) if k not in v]
        for k, x in v.items():
            out += errors(schema.get("properties", {}).get(k, schema.get("additionalProperties", True)), x, at + "." + k)
    if "anyOf" in schema and all(errors(s, v, at) for s in schema["anyOf"]):
        out.append(at + ": fits none of the allowed forms")
    for s in schema.get("allOf", []):
        out += errors(s, v, at)
    if "if" in schema:
        out += errors(schema.get("else" if errors(schema["if"], v, at) else "then", True), v, at)
    return out


def definition(name, v):
    return errors({"$ref": "#/$defs/" + name}, v)


def check_calls(calls):
    """Problems in the tool calls of one answer, as (code, text). An empty list means they keep the contract."""
    out, seen, snapshots = [], set(), []
    for n, c in enumerate(calls, 1):
        q, r = c["request"], c["result"]
        bad = [("schema", "call %d request %s" % (n, e)) for e in definition("toolRequest", q)] + \
              [("schema", "call %d result %s" % (n, e)) for e in definition("toolResult", r)]
        if bad:
            out += bad
            continue
        say = lambda code, text: out.append((code, "call %d: %s" % (n, text)))
        snap = q["snapshot"]
        snapshots.append(snap)
        if r["snapshot"] != snap:
            say("result_snapshot", "the result repeats another snapshot than the request")
        now = datetime.fromisoformat(snap["replay_time"])
        if datetime.fromisoformat(snap["forecast_issue"]) > now:
            say("future_forecast", "the forecast is issued after the replay time")
        tool = TOOLS.get(q["tool"])
        if not tool or r["tool"] != q["tool"]:
            say("tool", "unknown tool, or the result names another tool")
            continue
        for e in errors(tool["arguments"], q["arguments"], "arguments"):
            say("arguments", e)
        if "options" in r and q["tool"] != "flight_options" or q["tool"] == "flight_options" and r["status"] == "ok" and "options" not in r:
            say("options", "options belong to flight_options, and it always returns them")
        fields = {f["field"]: f for f in tool["fields"]}
        ids = [e["evidence_id"] for e in r["evidence"]]
        if ids != ["e%d" % (q["first_evidence_id"] + i) for i in range(len(ids))]:
            say("evidence_id", "ids do not count up from first_evidence_id")
        if seen & set(ids):
            say("evidence_id", "an id is used twice in one answer")
        seen |= set(ids)
        for e in r["evidence"]:
            f, src, name = fields.get(e["field"]), e["source"], e["evidence_id"] + " " + e["field"]
            if not f:
                say("field", name + " is not a field of this tool")
                continue
            if e["unit"] != f["unit"]:
                say("unit", "%s is in %s, not %s" % (name, e["unit"], f["unit"]))
            if e["subject"]["type"] != f["subject"] or src["type"] != f["source"]:
                say("subject", name + " has the wrong kind of subject or source")
            asked = q["arguments"]
            wanted = [asked["flight"]] if "flight" in asked else asked.get("airports", [asked["airport"]] if "airport" in asked else None)
            if wanted and e["subject"]["id"] not in wanted:
                say("subject", name + " is about something the call did not ask for")
            if src.get("issue", snap["forecast_issue"]) != snap["forecast_issue"] or src.get("rule_version", snap["rule_version"]) != snap["rule_version"]:
                say("old_source", name + " comes from another forecast or rule version than the snapshot")
            if src["type"] == "observed" and e["valid_time"] and datetime.fromisoformat(e["valid_time"]) > now:
                say("future_report", name + " is a report from after the replay time")
        for o in r.get("options", []):
            if not set(o["evidence_ids"]) <= set(ids):
                say("options", o["option"] + " names evidence that is not in this result")
        if len({o["option"] for o in r.get("options", [])}) < len(r.get("options", [])):
            say("options", "an option is listed twice")
    if any(s != snapshots[0] for s in snapshots):
        out.append(("mixed_snapshots", "the calls of one answer use different snapshots"))
    return out


def main(paths):
    failed = 0
    for p in paths:
        d = json.loads(pathlib.Path(p).read_text())
        found = check_calls(d.get("calls", [d]))
        failed += bool(found)
        print("%s %s" % ("FAIL" if found else "ok  ", p))
        for code, text in found:
            print("     %s: %s" % (code, text))
    return 1 if failed or not paths else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
