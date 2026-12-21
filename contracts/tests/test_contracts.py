"""Contract and rule tests. Run: scripts/test/contracts-test.sh"""
import copy, json, pathlib, sys, tempfile, unittest
from datetime import timedelta
from fractions import Fraction as Fr

ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "contracts"), str(ROOT / "contracts/calculator")]
import build_fixtures, check, risk

FIX = ROOT / "contracts/fixtures"
DAY = risk.load(FIX / "sample-day.json")
R10, R11 = risk.rule_file("1.0"), risk.rule_file("1.1")
at = build_fixtures.at


def read(p):
    return json.loads(p.read_text())


def run(flight, now, rule=R10, day=DAY):
    f = next(f for f in day["flights"] if f["flight"] == flight)
    return risk.score(rule, f, risk.newest_issue(day, at(now)), at(now))


def shown(r):
    return "%.2f %s" % (risk.half_up(r["score"], 2), r["level"]) if r["status"] == "scored" else r["status"]


def made(vis=Fr(10), gust=0, dust=Fr(0), dep="10:00", arr="11:00", dep_vis=None, dep_gust=None):
    """A forecast from 09:00 to 15:00 with the same weather at every step, and one flight AAA to BBB."""
    ts = list(build_fixtures.steps(at("09:00"), at("15:00")))
    row = lambda t, v, g: {"valid_time": t.isoformat(), "visibility": v, "gust": g, "dust_index": dust}
    flight = {"flight": "X", "from": "AAA", "to": "BBB", "departure": at(dep).isoformat(), "arrival": at(arr).isoformat()}
    fc = {"issued": at("09:00").isoformat(), "valid_to": at("15:00").isoformat(), "units": dict(risk.UNITS),
          "airports": {"AAA": [row(t, vis if dep_vis is None else dep_vis, gust if dep_gust is None else dep_gust) for t in ts], "BBB": [row(t, vis, gust) for t in ts]},
          "routes": {"X": [{"valid_time": t.isoformat(), "dust_index": dust} for t in ts if risk.next_step(at(dep)) <= t <= risk.next_step(at(arr))]}}
    return flight, fc


class DraftResults(unittest.TestCase):
    """The numbers the design was drafted with, typed in here and not taken from any program."""

    def test_calm_morning(self):
        rs = [run(f["flight"], "06:00") for f in DAY["flights"]]
        self.assertEqual(sum(r["status"] == "not_scored" for r in rs), 9)
        self.assertEqual({r["level"] for r in rs if r["status"] == "scored"}, {"green"})

    def test_from_nine_to_eleven(self):
        want = {"SND 214": "0.98 red", "SND 305": "1.00 red", "SND 118": "0.42 amber"}
        for now in ("09:00", "10:00", "11:00"):
            for f in DAY["flights"]:
                r = run(f["flight"], now)
                if f["flight"] in want:
                    self.assertEqual(shown(r), want[f["flight"]], now)
                else:
                    self.assertIn(r.get("level", "none"), ("green", "none"), f["flight"])

    def test_rule_1_1(self):
        self.assertEqual(shown(run("SND 118", "11:00", R11)), "0.64 red")
        self.assertEqual(shown(run("SND 214", "11:00", R11)), "0.98 red")

    def test_landing_and_delay(self):
        row = lambda rows, t: next(r for r in rows if r["valid_time"] == at(t).isoformat())
        self.assertEqual(row(DAY["forecasts"][1]["airports"]["RUH"], "13:15")["visibility"], Fr("1.3"))
        self.assertEqual(row(DAY["observed"]["airports"]["RUH"], "13:15")["visibility"], Fr("1.4"))
        ev = {e["field"]: e["value"] for e in read(FIX / "tools/options-snd214.json")["result"]["evidence"]}
        self.assertEqual((ev["delay"], ev["new_arrival"][11:16]), (75, "14:30"))
        self.assertGreater(ev["new_arrival_visibility"], 3)
        self.assertEqual(self.delay("other-options-snd305-11.00"), "none_in_forecast_window")
        self.assertEqual(self.delay("other-options-snd305-12.00"), 120)

    def delay(self, name):
        r = read(FIX / "tools" / (name + ".json"))["result"]
        return r["options"][0].get("reason") or next(e["value"] for e in r["evidence"] if e["field"] == "delay")

    def test_worked_by_hand(self):
        """The two sums of contracts/worked-example.md."""
        self.assertEqual(run("SND 214", "11:00")["score"], Fr("0.675") + Fr("0.21375") + Fr("0.091"))
        self.assertEqual(run("SND 118", "11:00")["score"], Fr("0.675") * Fr(11, 35) + Fr("0.225") * Fr(13, 20) + Fr("0.065"))
        self.assertEqual(run("SND 118", "11:00", R11)["score"], Fr("0.675") * Fr(41, 65) + Fr("0.225") * Fr(13, 20) + Fr("0.065"))


class Rule(unittest.TestCase):
    def test_versions_differ_only_in_visibility_start(self):
        a, b = read(ROOT / "rules/dust-risk-1.0.json"), read(ROOT / "rules/dust-risk-1.1.json")
        self.assertEqual((a["visibility"].pop("starts_below_km"), b["visibility"].pop("starts_below_km")), (5.0, 8.0))
        for k in ("version", "change", "text"):
            a.pop(k), b.pop(k)
        self.assertEqual(a, b)

    def test_exact_thresholds(self):
        s = lambda **k: risk.score(R10, *made(**k), at("09:00"))
        self.assertEqual((s(gust=35, dust=Fr("0.75"))["score"], s(gust=35, dust=Fr("0.75"))["level"]), (Fr("0.3"), "amber"))
        self.assertEqual(s(gust=35, dust=Fr("0.749999"))["level"], "green")
        vis = 5 - Fr(7, 2) * Fr(5, 9)                                    # 0.675 V = 0.375, with 0.225 for gusts
        self.assertEqual((s(vis=vis, gust=35)["score"], s(vis=vis, gust=35)["level"]), (Fr("0.6"), "red"))
        self.assertEqual(s(vis=vis + Fr(1, 10 ** 6), gust=35)["level"], "amber")

    def test_limits(self):
        s = lambda **k: risk.score(R10, *made(**k), at("09:00"))["score"]
        self.assertEqual((s(vis=Fr(5), gust=15), s(vis=Fr(20))), (0, 0))
        self.assertEqual((s(vis=Fr("1.5"), gust=35, dust=Fr(1)), s(vis=Fr(0), gust=90, dust=Fr(1))), (1, 1))

    def test_parts_add_up(self):
        for rule in (R10, R11):
            for f in DAY["flights"]:
                for now in ("06:00", "09:00", "11:00", "12:00", "14:15", "15:00"):
                    r = run(f["flight"], now, rule)
                    if r["status"] == "scored":
                        self.assertEqual(sum(r["parts"].values()), r["score"])

    def test_forecast_end(self):
        self.assertEqual(risk.score(R10, *made(arr="15:00"), at("09:00"))["status"], "scored")
        f, fc = made(arr="15:00"); f["arrival"] = at("15:01").isoformat()
        self.assertEqual(risk.score(R10, f, fc, at("09:00")), {"status": "not_scored", "reason": "arrival_beyond_forecast"})

    def test_between_steps_uses_the_next(self):
        f, fc = made(arr="10:46")
        for r in fc["airports"]["BBB"]:
            r["visibility"] = Fr(1) if r["valid_time"] == at("11:00").isoformat() else Fr(10)
        self.assertEqual(risk.score(R10, f, fc, at("09:00"))["worst"]["V"], 1)
        f["arrival"] = at("10:45").isoformat()
        self.assertEqual(risk.score(R10, f, fc, at("09:00"))["worst"]["V"], 0)

    def test_a_new_forecast_counts_from_its_issue_time(self):
        self.assertEqual(risk.newest_issue(DAY, at("08:45"))["issued"], at("06:00").isoformat())
        self.assertEqual(risk.newest_issue(DAY, at("09:00"))["issued"], at("09:00").isoformat())

    def test_take_off_and_landing(self):
        f, fc = made(dep_vis=Fr(1), dep_gust=35)
        self.assertEqual(risk.score(R10, f, fc, at("09:45"))["worst"]["name"], "departure")
        self.assertEqual(risk.score(R10, f, fc, at("10:00"))["score"], 0)
        self.assertEqual(risk.score(R10, f, fc, at("10:45"))["status"], "scored")
        self.assertEqual(risk.score(R10, f, fc, at("11:00")), {"status": "landed"})

    def test_only_the_track_ahead_counts(self):
        f, fc = made()
        fc["routes"]["X"][1]["dust_index"] = Fr(1)                       # the step at 10:15
        self.assertEqual(risk.score(R10, f, fc, at("10:00"))["route_dust"], 1)
        self.assertEqual(risk.score(R10, f, fc, at("10:15"))["route_dust"], 0)

    def test_missing_input_is_never_green(self):
        def cut(change):
            f, fc = made(); change(fc)
            self.assertEqual(risk.score(R10, f, fc, at("09:00")), {"status": "not_scored", "reason": "missing_input"})
        cut(lambda fc: [r.update(visibility=None) for r in fc["airports"]["BBB"]])
        cut(lambda fc: [r.pop("gust") for r in fc["airports"]["AAA"]])
        cut(lambda fc: fc["airports"].pop("BBB"))
        cut(lambda fc: fc["routes"].pop("X"))
        cut(lambda fc: fc["routes"]["X"].pop(2))
        cut(lambda fc: fc["routes"]["X"][2].update(dust_index=None))
        self.assertEqual(risk.score(R10, made()[0], None, at("09:00"))["status"], "not_scored")

    def test_wrong_unit_is_not_converted(self):
        for field, unit in (("visibility", "m"), ("gust", "km/h"), ("dust_index", "percent")):
            f, fc = made(); fc["units"][field] = unit
            self.assertEqual(risk.score(R10, f, fc, at("09:00")), {"status": "not_scored", "reason": "unit_mismatch"})

    def test_worse_weather_never_lowers_a_score(self):
        for rule in (R10, R11):
            s = lambda v, g, d, **k: risk.score(rule, *made(vis=Fr(v, 10), gust=g, dust=Fr(d, 10), **k), at("09:00"))["score"]
            for v in range(0, 101, 5):
                for g in range(0, 61, 5):
                    for d in (0, 5, 10):
                        here = s(v, g, d)
                        self.assertTrue(s(max(0, v - 5), g, d) >= here and s(v, g + 5, d) >= here and s(v, g, min(10, d + 5)) >= here)
                    self.assertGreaterEqual(s(100, 0, 0, dep_vis=Fr(max(0, v - 5), 10), dep_gust=g), s(100, 0, 0, dep_vis=Fr(v, 10), dep_gust=g))


class Contract(unittest.TestCase):
    def test_files_fit_their_schema(self):
        for p in sorted((ROOT / "rules").glob("*.json")):
            self.assertEqual(check.definition("riskRule", read(p)), [], p.name)
        self.assertEqual(check.definition("sampleDay", read(FIX / "sample-day.json")), [])

    def test_one_answer_with_all_seven_tools(self):
        calls = sorted((read(p) for p in (FIX / "tools").glob("*.json") if not p.name.startswith("other-")), key=lambda c: c["request"]["first_evidence_id"])
        self.assertEqual(sorted(c["request"]["tool"] for c in calls), sorted(check.TOOLS))
        self.assertEqual(check.check_calls(calls), [])

    def test_other_examples(self):
        for p in (FIX / "tools").glob("other-*.json"):
            self.assertEqual(check.check_calls([read(p)]), [], p.name)

    def test_every_reason_for_an_option(self):
        """The sample day has no dusty arrival without an alternate, so that one uses a changed day."""
        seen = {o["reason"] for p in (FIX / "tools").glob("*options*.json") for o in read(p)["result"]["options"] if "reason" in o}
        day, exact = read(FIX / "sample-day.json"), risk.load(FIX / "sample-day.json")
        for d in (day, exact):
            next(f for f in d["flights"] if f["flight"] == "SND 214")["alternate"] = None
        call = build_fixtures.ex_options(day, "SND 214")
        self.assertEqual(check.check_calls([call], exact), [])
        self.assertEqual([o.get("reason") for o in call["result"]["options"]], [None, "no_sample_alternate", None])
        self.assertEqual(seen | {"no_sample_alternate"}, set(check.SCHEMA["$defs"]["option"]["properties"]["reason"]["enum"]))

    def test_a_flight_in_the_air_keeps_its_alternate(self):
        r = read(FIX / "tools/other-options-in-the-air.json")["result"]
        self.assertEqual([(o["option"], o["available"], o.get("reason")) for o in r["options"]], [("delay", False, "already_departed"), ("use_alternate", True, None), ("hold", True, None)])
        ev = {e["evidence_id"]: e["field"] for e in r["evidence"]}
        self.assertEqual([ev[i] for i in r["options"][1]["evidence_ids"]], ["alternate", "alternate_visibility", "arrival_visibility", "arrival_below_sample_minimum"])
        reasons = lambda day, name, now: [o.get("reason") for o in build_fixtures.ex_options(day, name, now=now)["result"]["options"]]
        day = read(FIX / "sample-day.json")
        self.assertEqual(reasons(day, "SND 305", "13:00"), ["already_departed", "arrival_not_affected", "arrival_not_affected"])
        next(f for f in day["flights"] if f["flight"] == "SND 214")["alternate"] = None
        self.assertEqual(reasons(day, "SND 214", "12:00"), ["already_departed", "no_sample_alternate", None])

    def test_options_of_every_flight_at_every_step(self):
        day, t = read(FIX / "sample-day.json"), at("06:00")
        while t <= at("18:00"):
            for f in day["flights"]:
                for make in (build_fixtures.ex_options, build_fixtures.ex_risk):
                    call = make(day, f["flight"], now=t.strftime("%H:%M"))
                    self.assertEqual(check.check_calls([call], DAY), [], "%s %s" % (f["flight"], t))
            t += risk.STEP

    def test_broken_examples_are_rejected_for_their_reason(self):
        files = sorted((FIX / "invalid").glob("*.json"))
        self.assertGreaterEqual(len(files), 52)
        for p in files:
            d = read(p)
            found = check.check_calls(d["calls"])
            self.assertEqual({c for c, _ in found}, {d["expect"]}, p.name)
            if p.stem == "unknown-field":
                self.assertTrue(any("is not a field of this tool" in text for _, text in found))

    def test_a_value_that_does_not_belong_in_the_result_is_rejected(self):
        """Every example of every tool, with each field it does not have added: missing, made up, or as the sample day has it."""
        tried = {}
        for p in sorted((FIX / "tools").glob("*.json")):
            good = read(p)
            tool, evidence = check.TOOLS[good["request"]["tool"]], good["result"]["evidence"]
            for f in tool["fields"]:
                if not evidence or f["field"] in {e["field"] for e in evidence}:
                    continue
                snap, args = good["request"]["snapshot"], good["request"]["arguments"]
                facts, subject = check.Facts(DAY, snap, tool["name"], args), evidence[0]["subject"]
                src = {"type": f["source"]}
                src.update({"issue": snap["forecast_issue"]} if f["source"] in ("forecast", "rule") else {}, **({"rule_version": snap["rule_version"]} if f["source"] == "rule" else {}))
                e = {"evidence_id": "e%d" % (good["request"]["first_evidence_id"] + len(evidence)), "subject": subject, "field": f["field"], "unit": f["unit"], "source": src, "valid_time": None}
                if "airport" in f and facts.airport(f["airport"]):
                    e["airport"] = facts.airport(f["airport"])
                made_up = {"flag": True, "text": "x", "time": at("12:00").isoformat(), "index": 0.5, "score": 0.5}.get(f["unit"], 99)
                forms = [dict(e, value=None, missing_reason=r) for r in ("landed", "not_in_window", "no_sample_data", "arrival_beyond_forecast")] + [dict(e, value=made_up)]
                if f["time"] != "asked":                             # the value the sample day would give, as far as it has one
                    t, v = facts.expect(f, dict(e, value=None))
                    if v is not None:
                        v = v.isoformat() if hasattr(v, "isoformat") else v if isinstance(v, (bool, int, str)) else float(risk.half_up(v, 4))
                        forms.append(dict(e, value=v, valid_time=t and t.isoformat()))
                for x in forms:
                    call = copy.deepcopy(good)
                    call["result"]["evidence"].append(x)
                    self.assertEqual(check.check_calls([call]), [("field", "call 1: %s %s was not asked for, or does not apply here" % (x["evidence_id"], f["field"]))], p.name)
                    tried[tool["name"]] = tried.get(tool["name"], 0) + 1
        self.assertEqual(set(tried), {"visibility_forecast", "flight_risk_score", "flight_options"})    # the other tools always return all their fields

    def test_a_summary_without_a_time_is_complete(self):
        call = read(FIX / "tools/visibility-forecast.json")
        del call["request"]["arguments"]["time"]
        rows = call["result"]["evidence"] = [e for e in call["result"]["evidence"] if e["field"] not in ("visibility", "below_sample_minimum")]
        for i, e in enumerate(rows, call["request"]["first_evidence_id"]):
            e["evidence_id"] = "e%d" % i
        self.assertEqual((len(rows), check.check_calls([call])), (4, []))

    def test_tool_arguments_have_no_snapshot_field(self):
        snapshot = set(check.SCHEMA["$defs"]["snapshot"]["properties"])
        for t in check.TOOLS.values():
            self.assertFalse(snapshot & set(t["arguments"]["properties"]), t["name"])
            self.assertTrue(t["read_only"] and t["arguments"]["additionalProperties"] is False)

    def test_schema_reader_refuses_unknown_keywords(self):
        with self.assertRaises(ValueError):
            check.errors({"minProperties": 1}, {})

    def test_fixtures_are_current(self):
        with tempfile.TemporaryDirectory() as d:
            build_fixtures.build(d)
            new = {str(p.relative_to(d)): p.read_text() for p in pathlib.Path(d).rglob("*.json")}
        self.assertEqual(new, {str(p.relative_to(FIX)): p.read_text() for p in FIX.rglob("*.json")})

    def test_against_the_jsonschema_library(self):
        """Optional second opinion on the small schema reader in check.py."""
        try:
            import jsonschema
        except ImportError:
            self.skipTest("the jsonschema library is not installed")
        jsonschema.Draft202012Validator.check_schema(check.SCHEMA)
        for t in check.TOOLS.values():
            jsonschema.Draft202012Validator.check_schema(t["arguments"])
        theirs = lambda name, v: jsonschema.Draft202012Validator(dict(check.SCHEMA, **{"$ref": "#/$defs/" + name})).is_valid(v)
        pairs = [("riskRule", read(p)) for p in (ROOT / "rules").glob("*.json")] + [("sampleDay", read(FIX / "sample-day.json"))]
        for p in list((FIX / "tools").glob("*.json")) + list((FIX / "invalid").glob("*.json")):
            d = read(p)
            pairs += [(n, c[k]) for c in d.get("calls", [d]) for n, k in (("toolRequest", "request"), ("toolResult", "result"))]
        for name, v in pairs:
            self.assertEqual(not check.definition(name, v), theirs(name, v))


if __name__ == "__main__":
    unittest.main()
