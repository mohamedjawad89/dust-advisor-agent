#!/usr/bin/env python3
"""Checks tool calls against the contract: the schema, the tool list and the rules a schema cannot express.

Each value is tied to its field, airport and time, and compared with the sample day. So this checks calls of the sample
scenario only. Scores, alerts and doses are compared with calculator/risk.py.

  contracts/check.py FILE...    each file holds {"request", "result"}, or {"calls": [...]} for the calls of one answer

Python 3.9 or later, standard library only. The schema reader covers the keywords this contract uses and refuses any other.
"""
import json, pathlib, re, sys
from datetime import timedelta
from fractions import Fraction

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE / "calculator"))
import risk

SCHEMA = json.loads((HERE / "advisor.schema.json").read_text())
TOOLS = {t["name"]: t for t in json.loads((HERE / "tools.json").read_text())["tools"]}
TYPES = {"object": lambda v: isinstance(v, dict), "array": lambda v: isinstance(v, list), "string": lambda v: isinstance(v, str),
         "boolean": lambda v: isinstance(v, bool), "null": lambda v: v is None,
         "number": lambda v: isinstance(v, (int, float)) and not isinstance(v, bool),
         "integer": lambda v: not isinstance(v, bool) and (isinstance(v, int) or isinstance(v, float) and v.is_integer())}
KNOWN = {"$ref", "$defs", "$schema", "$id", "title", "description", "type", "enum", "const", "required", "properties", "additionalProperties",
         "items", "minItems", "maxItems", "uniqueItems", "pattern", "minLength", "maxLength", "minimum", "maximum", "anyOf", "allOf", "if", "then", "else"}

RULE_OF = {"gust_front_alert": "gust-front-1.0", "aircraft_exposure": "exposure-1.0"}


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


def sample_day():
    return risk.load(HERE / "fixtures/sample-day.json")


class Facts:
    """What the sample day says for one tool call: the right airport, time and value of each field."""

    def __init__(self, day, snap, tool, arguments):
        self.day, self.tool, self.args = day, tool, arguments
        self.now, self.fc, self.rule = risk.when(snap["replay_time"]), risk.newest_issue(day, risk.when(snap["replay_time"])), risk.rule_file(snap["rule_version"])
        self.end, self.minimum = risk.when(self.fc["valid_to"]), self.rule["sample_minimum_km"]
        name = arguments.get("flight", arguments.get("aircraft_or_flight"))
        self.flight = next((f for f in day["flights"] if f["flight"] == name), None)
        self.aircraft = self.flight["aircraft"] if self.flight else next((a["aircraft"] for a in day["aircraft"] if a["aircraft"] == name), None)
        self.front = risk.gust_front(risk.rule_file("1.0", "gust-front"), self.fc, arguments["airport"], self.now) if tool == "gust_front_alert" else {}
        self.limit = risk.rule_file("1.0", "exposure")
        self.dose = risk.exposure(self.limit, day, self.aircraft, self.now) if tool == "aircraft_exposure" and self.aircraft else {}
        if self.flight:
            self.dep, self.arr = risk.when(self.flight["departure"]), risk.when(self.flight["arrival"])
            self.result = risk.score(self.rule, self.flight, self.fc, self.now)
            self.delay = self.shortest_delay()

    def forecast(self, airport, t, field="visibility"):
        """The value at the step of time t, or None when the forecast has none."""
        step = risk.next_step(t)
        row = next((r for r in self.fc["airports"].get(airport, []) if risk.when(r["valid_time"]) == step), {})
        return row.get(field)

    def clear(self, airport, t):
        v = self.forecast(airport, t)
        return v is not None and v >= self.day["delay_visibility_km"]

    def shortest_delay(self):
        """Quarter hours until both airports have the delay visibility; None when the forecast ends first."""
        late = timedelta(0)
        while risk.next_step(self.arr + late) <= self.end:
            if self.clear(self.flight["from"], self.dep + late) and self.clear(self.flight["to"], self.arr + late):
                return late
            late += risk.STEP
        return None

    def alternate_window(self, place):
        """(lowest visibility and its step, below the minimum, the last step looked at, why one of them is missing) at the alternate after a diverted arrival.

        Every step is looked at. One reading below the minimum proves the fall. "Not below" and a lowest value need every reading that the
        forecast reaches, and "not below" also a forecast that reaches the end of the window."""
        first = risk.next_step(self.arr + timedelta(minutes=int(self.day["diversion_minutes"])))
        last = first + timedelta(minutes=int(self.day["alternate_window_minutes"]))
        end, rows, t = min(last, self.end), [], first
        while t <= end:
            rows.append((self.forecast(place, t), t))
            t += risk.STEP
        under = any(v is not None and v < self.minimum for v, _ in rows)
        gap = any(v is None for v, _ in rows)
        why = "missing_input" if gap else "not_in_window" if not rows or last > self.end and not under else None
        v, t = min(rows, key=lambda r: r[0]) if not why else (None, None)
        return v, t, True if under else None if why else False, end if under or not why else None, why

    def option_reason(self, option):
        """Why an option is not available, or None when it is."""
        if self.result["status"] != "scored":
            return self.result["status"]
        if self.now >= self.dep and option == "delay":
            return "already_departed"
        if option == "delay":
            return "none_in_forecast_window" if self.delay is None else None if self.delay else "delay_not_needed"
        if self.clear(self.flight["to"], self.arr):
            return "arrival_not_affected"
        return "no_sample_alternate" if option == "use_alternate" and not self.flight["alternate"] else None

    def missing_reason(self, name):
        """The only reason a missing value of this field may give."""
        if name.startswith("alternate_") and self.result["status"] == "scored":
            if name != "alternate_visibility":
                return self.alternate_window(self.flight["alternate"])[4]
            return "not_in_window" if risk.next_step(self.arr + timedelta(minutes=int(self.day["diversion_minutes"]))) > self.end else "missing_input"
        if self.tool in ("flight_risk_score", "flight_options"):
            return "not_in_window" if self.result["status"] == "scored" else self.result.get("reason", self.result["status"])
        if self.tool in ("gust_front_alert", "aircraft_exposure"):
            return self.front.get("reason", self.dose.get("reason"))
        return {"connection_check": "no_sample_data", "dust_forecast": "not_in_window", "visibility_forecast": "not_in_window"}.get(self.tool)

    def airport(self, role):
        return self.result["worst"]["airport"] if role == "worst_end" and "worst" in self.result else self.flight.get(role) if self.flight else None

    def window(self, airport, field):
        return [(r[field], risk.when(r["valid_time"])) for r in self.fc["airports"][airport] if risk.when(r["valid_time"]) >= self.now and r[field] is not None]

    def expect(self, f, e):
        """(valid_time, value) that evidence e of field f must have. None as value: the sample day has no such value."""
        name, subject, place = f["field"], e["subject"]["id"], self.airport(f.get("airport"))
        low = lambda v: None if v is None else v < self.minimum
        below = name.endswith("below_sample_minimum")
        if self.tool == "get_airport_report":
            row = max((r for r in self.day["observed"]["airports"][subject] if risk.when(r["valid_time"]) <= self.now), key=lambda r: risk.when(r["valid_time"]))
            return risk.when(row["valid_time"]), low(row["visibility"]) if below else row[name]
        if name == "aircraft":
            return None, self.aircraft
        if self.tool == "gust_front_alert":
            t = self.front.get("expected_time")
            return {"now": self.now, "own_value": t, "expected": t}[f["time"]], {"expected_time": t}.get(name, self.front.get(name))
        if self.tool == "aircraft_exposure":
            return (None, self.limit["sample_limit"]) if name == "sample_limit" else (self.now, self.dose.get("dose" if name == "dust_dose" else "over"))
        if f["time"] == "asked":
            t = risk.next_step(risk.moment(self.day, self.args["time"]))
            v = self.forecast(subject, t, "visibility" if below else name)
            return t, low(v) if below else v
        if name in ("lowest_visibility", "highest_dust_index"):
            rows = self.window(subject, "visibility" if name == "lowest_visibility" else "dust_index")
            v, t = (min if name == "lowest_visibility" else max)(rows, key=lambda r: r[0]) if rows else (None, None)
            return t, v
        if self.tool == "visibility_forecast":
            times = [t for v, t in self.window(subject, "visibility") if v < self.minimum]
            if name == "goes_below_sample_minimum":
                return self.end, bool(times)
            t = (times[0] if name.startswith("first") else times[-1]) if times else None
            return t, t
        if name in ("departure", "arrival"):
            return None, getattr(self, name[:3])
        if name == "connections_at_risk":
            return None, self.flight[name]
        if self.tool == "flight_risk_score":
            r = self.result
            if r["status"] != "scored":
                return None, None
            t = r["worst"]["valid_time"]
            if name.startswith("contribution_"):
                return t, r["parts"][name[13:]]
            return t, {"score": r["score"], "level": r["level"], "worst_end": r["worst"]["name"], "worst_end_visibility": r["worst"]["visibility"], "worst_end_gust": r["worst"]["gust"],
                       "worst_end_below_sample_minimum": low(r["worst"]["visibility"])}[name]
        if self.tool == "flight_options":
            late = self.delay or None                                # zero means no delay is needed
            if name == "alternate":
                a = next((a for a in self.day["airports"] if a["code"] == place), None)
                return None, a and "%s (%s)" % (a["name"], a["code"])
            if f["time"] == "none":
                return None, None if late is None else {"delay": late.seconds // 60, "new_departure": self.dep + late, "new_arrival": self.arr + late}[name]
            if name.startswith("alternate_") and name != "alternate_visibility":
                v, t, under, last, _ = self.alternate_window(place)
                return (t, v) if name == "alternate_lowest_visibility_3h" else (last, under)
            t = self.dep if "departure" in name else self.arr
            if name == "alternate_visibility":
                t += timedelta(minutes=int(self.day["diversion_minutes"]))
            if name.startswith("new_"):
                if late is None:
                    return None, None
                t += late
            if self.result["status"] == "landed" or t is self.dep and self.now >= self.dep:
                return None, None                                    # a planned end that is already behind
            v = self.forecast(place, t)
            return risk.next_step(t), low(v) if below else v
        return None, e["value"]                                      # the manual: free text


def right(value, want, unit):
    if want is None or value is None:
        return value is None and want is None
    if unit == "time":
        return risk.when(value) == want
    if unit in ("flag", "text"):
        return same(value, want)
    places = 4 if unit == "score" else 2
    return Fraction(str(value)) == Fraction(str(risk.half_up(want, places)))


def check_evidence(facts, f, e, say, name):
    if "airport" in f and e.get("airport") != facts.airport(f["airport"]) or "airport" not in f and "airport" in e:
        return say("airport", name + " is tied to the wrong airport")
    t, want = facts.expect(f, e)
    given = e["valid_time"] and risk.when(e["valid_time"])
    if e["value"] is None:
        if want is not None:
            say("value", name + " is reported missing, but the sample day has it")
        elif given and given != t:
            say("time", name + " has the wrong time")
        elif e["missing_reason"] != facts.missing_reason(f["field"]):
            say("value", name + " gives the wrong reason for the missing value")
    elif want is not None and given != t:
        say("time", "%s is for %s, not %s" % (name, e["valid_time"], t and t.isoformat()))
    elif not right(e["value"], want, e["unit"]):
        say("value", name + " is not the value of the sample day")


def check_options(facts, spec, r, say):
    by_id = {e["evidence_id"]: e for e in r["evidence"]}
    if [o["option"] for o in r["options"]] != [x["option"] for x in spec]:
        return say("options", "the three options must each be there once, in order")
    for o, x in zip(r["options"], spec):
        if not set(o["evidence_ids"]) <= set(by_id):
            say("options", o["option"] + " names evidence that is not in this result")
            continue
        cited = {by_id[i]["field"] for i in o["evidence_ids"]}
        if o["available"] and not set(x["needs"]) <= cited or not cited <= set(x["needs"] + x["may_cite"]) or not o["available"] and cited - set(x["may_cite"]):
            say("options", o["option"] + " does not cite its own evidence")
        want = facts.option_reason(o["option"])
        if o.get("reason") != want:
            say("options", "%s should be %s" % (o["option"], want or "available"))


def check_calls(calls, day=None):
    """Problems in the tool calls of one answer, as (code, text). An empty list means they keep the contract."""
    out, seen, snapshots, day = [], set(), [], day or sample_day()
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
        now, issue = risk.when(snap["replay_time"]), risk.newest_issue(day, risk.when(snap["replay_time"]))
        if (snap["scenario_id"], snap["scenario_version"]) != (day["scenario_id"], day["scenario_version"]) or \
                not (HERE.parent / "rules" / ("dust-risk-%s.json" % snap["rule_version"])).exists() or \
                not issue or not risk.when(day["replay_from"]) <= now <= risk.when(day["replay_to"]):
            say("snapshot", "the scenario, rule version or replay time does not exist")
            continue
        if risk.when(snap["forecast_issue"]) != risk.when(issue["issued"]):
            say("forecast_issue", "the newest forecast at the replay time is the one issued " + issue["issued"])
            continue
        tool = TOOLS.get(q["tool"])
        if not tool or r["tool"] != q["tool"]:
            say("tool", "unknown tool, or the result names another tool")
            continue
        wrong = errors(tool["arguments"], q["arguments"], "arguments")
        for e in wrong:
            say("arguments", e)
        ids = [e["evidence_id"] for e in r["evidence"]]
        if ids != ["e%d" % (q["first_evidence_id"] + i) for i in range(len(ids))]:
            say("evidence_id", "ids do not count up from first_evidence_id")
        if seen & set(ids):
            say("evidence_id", "an id is used twice in one answer")
        seen |= set(ids)
        if wrong or r["status"] == "error":
            continue
        if ("options" in r) != ("options" in tool):
            say("options", "options belong to flight_options, and it always returns them")
            continue
        asked, facts = q["arguments"], Facts(day, snap, q["tool"], q["arguments"])
        if ("flight" in asked or "aircraft_or_flight" in asked) and not facts.aircraft:
            say("arguments", "no such flight or aircraft, so the result must be an error")
            continue
        wanted = {"flight": [facts.flight["flight"]] if facts.flight else [], "aircraft": [facts.aircraft] if q["tool"] == "aircraft_exposure" else [],
                  "airport": asked.get("airports", [asked["airport"]] if "airport" in asked else [])}      # per kind of subject
        fields, found = {f["field"]: f for f in tool["fields"]}, set()
        scored = "flight" not in asked or facts.result["status"] == "scored"
        offered = lambda option: "options" in tool and facts.option_reason(option) is None
        given = {"always": True, "with_time": "time" in asked, "when_scored": scored, "before_departure": bool(scored and facts.flight and facts.now < facts.dep),
                 "with_alert": bool(facts.front.get("alert")), "with_flight": facts.flight is not None, "with_delay": offered("delay"), "with_alternate": offered("use_alternate")}    # a field is there exactly when this says so
        for e in r["evidence"]:
            f, src, name = fields.get(e["field"]), e["source"], e["evidence_id"] + " " + e["field"]
            if not f:
                say("field", name + " is not a field of this tool")
                continue
            if (e["subject"]["id"], e["field"]) in found:
                say("field", name + " is there twice")
            found.add((e["subject"]["id"], e["field"]))
            before = len(out)
            if e["unit"] != f["unit"]:
                say("unit", "%s is in %s, not %s" % (name, e["unit"], f["unit"]))
            if e["subject"]["type"] != f["subject"] or src["type"] != f["source"]:
                say("subject", name + " has the wrong kind of subject or source")
            elif e["subject"]["type"] in wanted and e["subject"]["id"] not in wanted[e["subject"]["type"]]:
                say("subject", name + " is about something the call did not ask for")
            if src.get("issue", snap["forecast_issue"]) != snap["forecast_issue"] or src.get("rule_version", snap["rule_version"]) != snap["rule_version"]:
                say("old_source", name + " comes from another forecast or rule version than the snapshot")
            if src.get("rule", RULE_OF.get(q["tool"])) != RULE_OF.get(q["tool"]):
                say("old_source", name + " comes from another sample rule than the tool's")
            if len(out) == before and not given[f["given"]]:
                say("field", name + " was not asked for, or does not apply here")
            elif len(out) == before:
                check_evidence(facts, f, e, say, name)
        other = any(f not in fields or x not in wanted.get(fields[f]["subject"], [x]) for x, f in found)    # already reported above
        for f in tool["fields"]:
            if given[f["given"]] and not other:
                for x in wanted.get(f["subject"], []):
                    if (x, f["field"]) not in found:
                        say("field", "%s is missing for %s" % (f["field"], x))
        if "options" in r:
            check_options(facts, tool["options"], r, say)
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
