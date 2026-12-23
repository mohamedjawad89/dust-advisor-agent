"""Contract and rule tests. Run: scripts/test/contracts-test.sh"""
import copy, json, pathlib, sys, tempfile, unittest
from datetime import timedelta
from fractions import Fraction as Fr

ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "contracts"), str(ROOT / "contracts/calculator")]
import acceptance, build_fixtures, check, risk

FIX = ROOT / "contracts/fixtures"
DAY = risk.load(FIX / "sample-day.json")
R20, R21 = risk.rule_file("2.0"), risk.rule_file("2.1")
GUSTS, LIMIT = risk.rule_file("1.0", "gust-front"), risk.rule_file("1.0", "exposure")
at = build_fixtures.at


def read(p):
    return json.loads(p.read_text())


def run(flight, now, rule=R20, day=DAY):
    f = next(f for f in day["flights"] if f["flight"] == flight)
    return risk.score(rule, f, risk.newest_issue(day, at(now)), at(now))


def shown(r):
    return "%.2f %s" % (risk.half_up(r["score"], 2), r["level"]) if r["status"] == "scored" else r["status"]


def made(vis=Fr(10), gust=0, dep="19:00", arr="20:00", dep_vis=None, dep_gust=None):
    """A forecast from 18:00 to 00:00 with the same weather at every step, and one flight AAA to BBB."""
    ts = list(build_fixtures.steps(at("18:00"), at("00:00")))
    row = lambda t, v, g: {"valid_time": t.isoformat(), "visibility": v, "gust": g, "dust_index": Fr(0)}
    flight = {"flight": "X", "from": "AAA", "to": "BBB", "departure": at(dep).isoformat(), "arrival": at(arr).isoformat()}
    fc = {"issued": at("18:00").isoformat(), "valid_to": at("00:00").isoformat(), "units": dict(risk.UNITS),
          "airports": {"AAA": [row(t, vis if dep_vis is None else dep_vis, gust if dep_gust is None else dep_gust) for t in ts], "BBB": [row(t, vis, gust) for t in ts]}}
    return flight, fc


class SampleStorm(unittest.TestCase):
    """Numbers typed in here and not taken from any program."""

    def test_acceptance_list(self):
        for holds, text in acceptance.points(DAY):
            self.assertTrue(holds, text)

    def test_acceptance_list_can_fail(self):
        """Each change breaks the point it is about."""
        def broken(change, *words):
            day = risk.load(FIX / "sample-day.json"); change(day)
            failed = [text for holds, text in acceptance.points(day) if not holds]
            for w in words:
                self.assertTrue(any(w in text for text in failed), (w, failed))
        clear = lambda k, field, v: lambda day: [r.update({field: v}) for fc in day["forecasts"] for r in fc["airports"][k]]
        broken(clear("JED", "visibility", Fr(1)), "15:00: no flight")
        broken(clear("RUH", "gust", Fr(12)), "gust front alert from never")
        broken(clear("RUH", "visibility", Fr(10)), "20:00: SND 214 is", "21:00: only")
        broken(clear("DMM", "visibility", Fr(10)), "Dammam forecast")
        broken(lambda day: [r.update(dust_index=Fr(1)) for r in day["observed"]["airports"]["RUH"]], "Before 19:00 no aircraft")
        broken(lambda day: [r.update(dust_index=Fr(0)) for r in day["observed"]["airports"]["RUH"]], "over the limit by 06:00: none")
        broken(lambda day: [r.update(visibility=Fr(2)) for r in day["observed"]["airports"]["KWI"]], "Jeddah, Madinah")
        broken(lambda day: [r.update(visibility=Fr(2)) for r in day["observed"]["airports"]["DOH"]], "Doha from never")

    def test_one_label_and_two_days(self):
        self.assertEqual(DAY["label"], "Sample storm modelled on Riyadh, 1 April 2015. Timing and path only; all values invented.")
        self.assertEqual((DAY["replay_from"], DAY["replay_to"]), ("2015-04-01T15:00:00+03:00", "2015-04-02T06:00:00+03:00"))
        self.assertEqual([f["issued"][5:16] for f in DAY["forecasts"]], ["04-01T15:00", "04-01T18:00", "04-01T21:00", "04-02T00:00", "04-02T03:00"])
        self.assertEqual({risk.when(f["valid_to"]) - risk.when(f["issued"]) for f in DAY["forecasts"]}, {timedelta(hours=6)})
        self.assertEqual([risk.moment(DAY, t).isoformat()[8:16] for t in ("15:00", "23:59", "00:00", "09:00")], ["01T15:00", "01T23:59", "02T00:00", "02T09:00"])

    def test_every_aircraft_is_where_its_next_flight_starts(self):
        self.assertEqual((len(DAY["airports"]), len(DAY["aircraft"]), len(DAY["flights"])), (11, 8, 14))
        for a in DAY["aircraft"]:
            place, free = a["at"], at("15:00")
            legs = sorted((f for f in DAY["flights"] if f["aircraft"] == a["aircraft"]), key=lambda f: risk.when(f["departure"]))
            self.assertTrue(legs, a)
            for f in legs:
                self.assertEqual(f["from"], place, f["flight"])
                self.assertGreaterEqual(risk.when(f["departure"]), free, f["flight"])
                place, free = f["to"], risk.when(f["arrival"]) + timedelta(minutes=45)
                self.assertLessEqual(risk.when(f["arrival"]), at("09:00"))

    def test_reference_times(self):
        """The flights that are amber or red under rule 2.0."""
        want = {"15:00": {}, "19:00": {"SND 214": "0.99 red", "SND 305": "1.00 red"}, "20:00": {"SND 214": "0.99 red", "SND 305": "1.00 red"},
                "00:00": {"SND 118": "0.40 amber", "SND 377": "1.00 red", "SND 422": "1.00 red"}, "03:00": {}}
        for now, flights in want.items():
            got = {f["flight"]: shown(run(f["flight"], now)) for f in DAY["flights"] if run(f["flight"], now).get("level") in ("amber", "red")}
            self.assertEqual(got, flights, now)

    def test_options_on_stage(self):
        ev = {e["field"]: e["value"] for e in read(FIX / "tools/options-snd214.json")["result"]["evidence"]}
        self.assertEqual((ev["aircraft"], ev["alternate"], ev["alternate_visibility"], ev["alternate_lowest_visibility_3h"], ev["alternate_below_sample_minimum_3h"]),
                         ("Aircraft 01", "Dammam (DMM)", 9.7, 1.1, True))
        self.assertEqual(self.delay("options-snd214"), "none_in_forecast_window")
        self.assertEqual(self.delay("other-options-departure-in-dust"), "none_in_forecast_window")
        self.assertEqual(self.delay("other-options-delay"), 120)          # Dammam is at 3.0 km again at 03:00

    def delay(self, name):
        r = read(FIX / "tools" / (name + ".json"))["result"]
        return r["options"][0].get("reason") or next(e["value"] for e in r["evidence"] if e["field"] == "delay")

    def test_worked_by_hand(self):
        """The sums of contracts/worked-example.md."""
        self.assertEqual(run("SND 214", "20:00")["score"], Fr("0.75") + Fr("0.2375"))
        self.assertEqual(run("SND 118", "21:00")["score"], Fr("0.75") * Fr(13, 35) + Fr("0.125"))
        self.assertEqual(run("SND 118", "21:00", R21)["score"], Fr("0.75") * Fr(43, 65) + Fr("0.125"))
        dose = lambda name, now: risk.exposure(LIMIT, DAY, name, at(now))["dose"]
        self.assertEqual(dose("Aircraft 03", "21:00"), Fr("0.06") + Fr("0.06") + Fr("0.06") + Fr("0.33") + Fr("0.25") + 4 + 2)
        self.assertEqual(dose("Aircraft 05", "21:00"), 18 * Fr("0.03") + Fr("0.25") + 5)


class GustFront(unittest.TestCase):
    def alert(self, gusts, now="19:00", change=None):
        """The alert for gusts given from `now` on, one per quarter hour."""
        fc = made()[1]
        rows = [r for r in fc["airports"]["AAA"] if risk.when(r["valid_time"]) >= at(now)]
        [r.update(gust=Fr(g)) for r, g in zip(rows, gusts)]
        if change:
            change(fc, rows)
        return risk.gust_front(GUSTS, fc, "AAA", at(now))

    def test_a_rise_of_15(self):
        self.assertFalse(self.alert([10, 24])["alert"])
        a = self.alert([10, 24, 25, 40])
        self.assertEqual((a["alert"], a["gust_now"], a["gust_expected"], a["expected_time"]), (True, 10, 25, at("19:30")))

    def test_reaching_35(self):
        self.assertEqual([self.alert([30, g])["alert"] for g in (34, 35)], [False, True])
        self.assertFalse(self.alert([35, 36, 40, 49])["alert"])                    # already there: it does not reach it again
        self.assertTrue(self.alert([35, 50])["alert"])

    def test_only_the_next_60_minutes(self):
        self.assertTrue(self.alert([10, 10, 10, 10, 40])["alert"])
        self.assertFalse(self.alert([10, 10, 10, 10, 10, 40])["alert"])
        self.assertFalse(self.alert([40, 10, 10, 10, 10])["alert"])

    def test_missing_input_is_never_no_alert(self):
        for i in range(5):
            self.assertEqual(self.alert([10] * 5, change=lambda fc, rows: rows[i].update(gust=None)), {"alert": None, "reason": "missing_input"})
        self.assertEqual(self.alert([10] * 5, change=lambda fc, rows: fc["units"].update(gust="km/h"))["reason"], "unit_mismatch")
        self.assertEqual(risk.gust_front(GUSTS, made()[1], "AAA", at("23:30"))["reason"], "missing_input")


class Exposure(unittest.TestCase):
    def dose(self, now, dust=lambda airport, t: Fr(1), flights=(("16:00", "17:00"),), change=None):
        """An aircraft that starts at AAA, with flights AAA to BBB and back."""
        rows = lambda k: [{"valid_time": t.isoformat(), "dust_index": dust(k, t)} for t in build_fixtures.steps(at("15:00"), at("06:00"))]
        ends = [("AAA", "BBB"), ("BBB", "AAA")]
        day = {"replay_from": at("15:00").isoformat(), "aircraft": [{"aircraft": "X", "at": "AAA"}], "observed": {"units": dict(risk.UNITS), "airports": {k: rows(k) for k in ("AAA", "BBB")}},
               "flights": [{"aircraft": "X", "from": ends[i % 2][0], "to": ends[i % 2][1], "departure": at(d).isoformat(), "arrival": at(a).isoformat()} for i, (d, a) in enumerate(flights)]}
        if change:
            change(day)
        return risk.exposure(LIMIT, day, "X", at(now))

    def test_ground_and_flight(self):
        got = {t: self.dose(t)["dose"] for t in ("15:00", "15:15", "15:45", "16:00", "16:45", "17:00", "17:15")}
        self.assertEqual(got, {"15:00": 0, "15:15": 1, "15:45": 3, "16:00": 6, "16:45": 6, "17:00": 8, "17:15": 9})

    def test_between_steps_uses_the_next_and_only_whole_quarters_on_the_ground(self):
        f = (("16:05", "16:50"),)
        self.assertEqual([self.dose(t, flights=f)["dose"] for t in ("16:00", "16:15", "16:45", "17:00", "17:15")], [4, 6, 6, 8, 9])

    def test_each_airport_counts_for_itself(self):
        only = lambda k: lambda airport, t: Fr(airport == k)
        self.assertEqual([self.dose("18:00", only(k))["dose"] for k in ("AAA", "BBB")], [6, 6])
        self.assertEqual(self.dose("19:00", only("AAA"), (("16:00", "17:00"), ("18:00", "18:30")))["dose"], 6 + 2 + 2)

    def test_nothing_from_after_the_replay_time(self):
        self.assertEqual(self.dose("15:30", lambda k, t: Fr(t > at("15:30")))["dose"], 0)

    def test_the_limit_itself_is_not_over(self):
        self.assertEqual([(e["dose"], e["over"]) for e in (self.dose(t, flights=()) for t in ("17:30", "17:45"))], [(10, False), (11, True)])

    def test_missing_input_is_never_zero(self):
        self.assertEqual(self.dose("16:00", change=lambda d: d["observed"]["airports"]["AAA"][2].update(dust_index=None)), {"dose": None, "reason": "missing_input"})
        self.assertEqual(self.dose("16:00", change=lambda d: d["observed"]["units"].update(dust_index="percent")), {"dose": None, "reason": "unit_mismatch"})


class Rule(unittest.TestCase):
    def test_versions_differ_only_in_visibility_start(self):
        a, b = read(ROOT / "rules/dust-risk-2.0.json"), read(ROOT / "rules/dust-risk-2.1.json")
        self.assertEqual((a["visibility"].pop("starts_below_km"), b["visibility"].pop("starts_below_km")), (5.0, 8.0))
        for k in ("version", "change", "text"):
            a.pop(k), b.pop(k)
        self.assertEqual(a, b)

    def test_exact_thresholds(self):
        s = lambda **k: risk.score(R20, *made(**k), at("18:00"))
        for total, below, above in ((Fr("0.3"), "green", "amber"), (Fr("0.6"), "amber", "red")):
            vis = 5 - Fr(7, 2) * (total - Fr("0.25")) / Fr("0.75")           # with gusts at their limit, 0.25
            self.assertEqual((s(vis=vis, gust=35)["score"], s(vis=vis, gust=35)["level"]), (total, above))
            self.assertEqual(s(vis=vis + Fr(1, 10 ** 6), gust=35)["level"], below)

    def test_limits(self):
        s = lambda **k: risk.score(R20, *made(**k), at("18:00"))["score"]
        self.assertEqual((s(vis=Fr(5), gust=15), s(vis=Fr(20))), (0, 0))
        self.assertEqual((s(vis=Fr("1.5"), gust=35), s(vis=Fr(0), gust=90)), (1, 1))

    def test_equal_ends_name_the_arrival(self):
        self.assertEqual(risk.score(R20, *made(vis=Fr(2), gust=20), at("18:00"))["worst"]["name"], "arrival")
        self.assertEqual(risk.score(R20, *made(vis=Fr(2), gust=20, dep_gust=21), at("18:00"))["worst"]["name"], "departure")

    def test_parts_add_up(self):
        for rule in (R20, R21):
            for f in DAY["flights"]:
                for now in build_fixtures.TIMES:
                    r = run(f["flight"], now, rule)
                    if r["status"] == "scored":
                        self.assertEqual(sum(r["parts"].values()), r["score"])

    def test_forecast_end(self):
        self.assertEqual(risk.score(R20, *made(arr="00:00"), at("18:00"))["status"], "scored")
        f, fc = made(arr="00:00"); f["arrival"] = at("00:01").isoformat()
        self.assertEqual(risk.score(R20, f, fc, at("18:00")), {"status": "not_scored", "reason": "arrival_beyond_forecast"})

    def test_between_steps_uses_the_next(self):
        f, fc = made(arr="19:46")
        for r in fc["airports"]["BBB"]:
            r["visibility"] = Fr(1) if r["valid_time"] == at("20:00").isoformat() else Fr(10)
        self.assertEqual(risk.score(R20, f, fc, at("18:00"))["worst"]["V"], 1)
        f["arrival"] = at("19:45").isoformat()
        self.assertEqual(risk.score(R20, f, fc, at("18:00"))["worst"]["V"], 0)

    def test_a_new_forecast_counts_from_its_issue_time(self):
        self.assertEqual(risk.newest_issue(DAY, at("23:45"))["issued"], at("21:00").isoformat())
        self.assertEqual(risk.newest_issue(DAY, at("00:00"))["issued"], at("00:00").isoformat())

    def test_take_off_and_landing(self):
        f, fc = made(dep_vis=Fr(1), dep_gust=35)
        self.assertEqual(risk.score(R20, f, fc, at("18:45"))["worst"]["name"], "departure")
        self.assertEqual(risk.score(R20, f, fc, at("19:00"))["score"], 0)
        self.assertEqual(risk.score(R20, f, fc, at("19:45"))["status"], "scored")
        self.assertEqual(risk.score(R20, f, fc, at("20:00")), {"status": "landed"})

    def test_missing_input_is_never_green(self):
        def cut(change):
            f, fc = made(); change(fc)
            self.assertEqual(risk.score(R20, f, fc, at("18:00")), {"status": "not_scored", "reason": "missing_input"})
        cut(lambda fc: [r.update(visibility=None) for r in fc["airports"]["BBB"]])
        cut(lambda fc: [r.pop("gust") for r in fc["airports"]["AAA"]])
        cut(lambda fc: fc["airports"].pop("BBB"))
        self.assertEqual(risk.score(R20, made()[0], None, at("18:00"))["status"], "not_scored")

    def test_wrong_unit_is_not_converted(self):
        for field, unit in (("visibility", "m"), ("gust", "km/h")):
            f, fc = made(); fc["units"][field] = unit
            self.assertEqual(risk.score(R20, f, fc, at("18:00")), {"status": "not_scored", "reason": "unit_mismatch"})

    def test_worse_weather_never_lowers_a_score(self):
        for rule in (R20, R21):
            s = lambda v, g, **k: risk.score(rule, *made(vis=Fr(v, 10), gust=g, **k), at("18:00"))["score"]
            for v in range(0, 101, 5):
                for g in range(0, 61, 5):
                    here = s(v, g)
                    self.assertTrue(s(max(0, v - 5), g) >= here and s(v, g + 5) >= here)
                    self.assertGreaterEqual(s(100, 0, dep_vis=Fr(max(0, v - 5), 10), dep_gust=g), s(100, 0, dep_vis=Fr(v, 10), dep_gust=g))


KIND = {"dust-risk": "riskRule", "gust-front": "gustFrontRule", "exposure": "exposureRule"}


class Contract(unittest.TestCase):
    def test_files_fit_their_schema(self):
        for p in sorted((ROOT / "rules").glob("*.json")):
            self.assertEqual(check.definition(KIND[p.name.rsplit("-", 1)[0]], read(p)), [], p.name)
        self.assertEqual(check.definition("sampleDay", read(FIX / "sample-day.json")), [])

    def test_one_answer_with_all_nine_tools(self):
        calls = sorted((read(p) for p in (FIX / "tools").glob("*.json") if not p.name.startswith("other-")), key=lambda c: c["request"]["first_evidence_id"])
        self.assertEqual(sorted(c["request"]["tool"] for c in calls), sorted(check.TOOLS))
        self.assertEqual(check.check_calls(calls), [])

    def test_other_examples(self):
        for p in (FIX / "tools").glob("other-*.json"):
            self.assertEqual(check.check_calls([read(p)]), [], p.name)

    def test_every_reason_for_an_option(self):
        seen = {o["reason"] for p in (FIX / "tools").glob("*options*.json") for o in read(p)["result"]["options"] if "reason" in o}
        self.assertEqual(seen, set(check.SCHEMA["$defs"]["option"]["properties"]["reason"]["enum"]))

    def test_a_flight_in_the_air_keeps_its_alternate(self):
        r = read(FIX / "tools/other-options-in-the-air.json")["result"]
        self.assertEqual([(o["option"], o["available"], o.get("reason")) for o in r["options"]], [("delay", False, "already_departed"), ("use_alternate", True, None), ("hold", True, None)])
        ev = {e["evidence_id"]: e["field"] for e in r["evidence"]}
        self.assertEqual([ev[i] for i in r["options"][1]["evidence_ids"]], ["alternate", "alternate_visibility", "alternate_lowest_visibility_3h", "alternate_below_sample_minimum_3h", "arrival_visibility", "arrival_below_sample_minimum"])
        reasons = lambda day, name, now: [o.get("reason") for o in build_fixtures.ex_options(day, name, now=now)["result"]["options"]]
        day = read(FIX / "sample-day.json")
        self.assertEqual(reasons(day, "SND 305", "21:00"), ["already_departed", "arrival_not_affected", "arrival_not_affected"])
        next(f for f in day["flights"] if f["flight"] == "SND 214")["alternate"] = None
        self.assertEqual(reasons(day, "SND 214", "21:00"), ["already_departed", "no_sample_alternate", None])

    def test_an_alternate_the_forecast_cannot_follow_for_three_hours(self):
        """At 20:00 the forecast ends at 00:00, one hour after the diverted arrival."""
        def told(change):
            day = read(FIX / "sample-day.json"); change(day["forecasts"][1]["airports"]["DMM"])
            exact = json.loads(json.dumps(day), parse_float=Fr, parse_int=Fr)
            call = build_fixtures.ex_options(day, "SND 214")
            self.assertEqual(check.check_calls([call], exact), [])
            return {e["field"]: (e["value"], e.get("missing_reason")) for e in call["result"]["evidence"] if e["field"].startswith("alternate_")}
        got = told(lambda rows: [r.update(visibility=6.0) for r in rows])
        self.assertEqual(got, {"alternate_visibility": (6.0, None), "alternate_lowest_visibility_3h": (None, "not_in_window"), "alternate_below_sample_minimum_3h": (None, "not_in_window")})
        got = told(lambda rows: [r.update(visibility=1.4 if r is rows[-2] else 6.0) for r in rows])
        self.assertEqual((got["alternate_lowest_visibility_3h"], got["alternate_below_sample_minimum_3h"]), ((1.4, None), (True, None)))

    def test_a_gap_in_the_alternate_forecast_is_no_complete_window(self):
        """In the air at 21:00 the forecast covers 23:00 to 02:00. Without one reading of it, neither a lowest value nor "not below" may pass."""
        exact = lambda day: json.loads(json.dumps(day), parse_float=Fr, parse_int=Fr)
        names = ("alternate_visibility", "alternate_lowest_visibility_3h", "alternate_below_sample_minimum_3h")
        def day_with(gap=None, low=None, absent=False):
            day = read(FIX / "sample-day.json"); rows = next(f for f in day["forecasts"] if f["issued"] == at("21:00").isoformat())["airports"]["DMM"]
            for r in rows:
                r["visibility"] = 1.4 if low and r["valid_time"] == at(low).isoformat() else 6.0
                if gap and r["valid_time"] == at(gap).isoformat():
                    r["visibility"] = None
            if absent:
                rows[:] = [r for r in rows if r["visibility"] is not None]
            return day
        def told(call):
            ev = {e["field"]: e for e in call["result"]["evidence"]}
            return [ev[n].get("missing_reason", ev[n]["value"]) for n in names]
        make = lambda day: build_fixtures.ex_options(day, "SND 214", now="21:00")
        whole, fall = make(day_with()), make(day_with(low="00:30"))
        self.assertEqual((told(whole), told(fall)), ([6.0, 6.0, False], [6.0, 1.4, True]))
        for absent in (False, True):
            for gap in ("23:00", "00:00", "02:00"):
                first = "missing_input" if gap == "23:00" else 6.0
                for low, was, want in ((None, whole, [first, "missing_input", "missing_input"]), ("00:30", fall, [first, "missing_input", True])):
                    day = day_with(gap, low, absent)
                    self.assertNotEqual(check.check_calls([was], exact(day)), [], "%s %s %s" % (gap, low, absent))
                    call = make(day)
                    self.assertEqual((told(call), check.check_calls([call], exact(day))), (want, []), "%s %s %s" % (gap, low, absent))
                    next(e for e in call["result"]["evidence"] if e["field"] == names[1])["missing_reason"] = "not_in_window"
                    self.assertNotEqual(check.check_calls([call], exact(day)), [], "the wrong reason")
            for gap in ("22:45", "02:15"):
                self.assertEqual(check.check_calls([whole], exact(day_with(gap, absent=absent))), [], "outside the window")

    def test_alerts_and_doses_at_every_step(self):
        day, t = read(FIX / "sample-day.json"), at("15:00")
        while t <= at("06:00"):
            now = t.strftime("%H:%M")
            calls = [build_fixtures.ex_front(day, a["code"], now=now) for a in day["airports"]] + \
                    [build_fixtures.ex_exposure(day, n, now=now) for n in [a["aircraft"] for a in day["aircraft"]] + ["SND 214"]]
            for call in calls:
                self.assertEqual(check.check_calls([call], DAY), [], "%s %s" % (call["request"]["arguments"], now))
            t += risk.STEP

    def test_the_checker_uses_the_alternate_window_of_the_contract(self):
        """In the air at 21:00: diverted arrival 23:00, looked at until 02:00."""
        r = read(FIX / "tools/other-options-in-the-air.json")["result"]
        t = {e["field"]: e["valid_time"] for e in r["evidence"]}
        self.assertEqual((t["alternate_visibility"], t["alternate_below_sample_minimum_3h"]), (at("23:00").isoformat(), at("02:00").isoformat()))

    def test_options_of_every_flight_at_every_step(self):
        day, t = read(FIX / "sample-day.json"), at("15:00")
        while t <= at("06:00"):
            for f in day["flights"]:
                for make in (build_fixtures.ex_options, build_fixtures.ex_risk):
                    call = make(day, f["flight"], now=t.strftime("%H:%M"))
                    self.assertEqual(check.check_calls([call], DAY), [], "%s %s" % (f["flight"], t))
            t += risk.STEP

    def test_broken_examples_are_rejected_for_their_reason(self):
        files = sorted((FIX / "invalid").glob("*.json"))
        self.assertGreaterEqual(len(files), 64)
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
                facts, subject = check.Facts(DAY, snap, tool["name"], args), next((e["subject"] for e in evidence if e["subject"]["type"] == f["subject"]), None)
                subjects = [e["subject"] for e in evidence]
                if subject is None:                                  # a call by aircraft names no flight
                    subject = {"type": "flight", "id": "SND 214"}
                src = {"type": f["source"]}
                src.update({"issue": snap["forecast_issue"]} if f["source"] in ("forecast", "rule") else {}, **({"rule_version": snap["rule_version"]} if f["source"] == "rule" else {}))
                if f["source"] == "sample_rule":
                    src["rule"] = check.RULE_OF[tool["name"]]
                    src.update({"issue": snap["forecast_issue"]} if tool["name"] == "gust_front_alert" else {})
                e = {"evidence_id": "e%d" % (good["request"]["first_evidence_id"] + len(evidence)), "subject": subject, "field": f["field"], "unit": f["unit"], "source": src, "valid_time": None}
                if "airport" in f and facts.airport(f["airport"]):
                    e["airport"] = facts.airport(f["airport"])
                made_up = {"flag": True, "text": "x", "time": at("21:00").isoformat(), "index": 0.5, "score": 0.5}.get(f["unit"], 99)
                forms = [dict(e, value=None, missing_reason=r) for r in ("landed", "not_in_window", "no_sample_data", "arrival_beyond_forecast")] + [dict(e, value=made_up)]
                if f["time"] != "asked":                             # the value the sample day would give, as far as it has one
                    t, v = facts.expect(f, dict(e, value=None))
                    if v is not None:
                        v = v.isoformat() if hasattr(v, "isoformat") else v if isinstance(v, (bool, int, str)) else float(risk.half_up(v, 4))
                        forms.append(dict(e, value=v, valid_time=t and t.isoformat()))
                for x in forms:
                    call = copy.deepcopy(good)
                    call["result"]["evidence"].append(x)
                    want = ("field", "was not asked for, or does not apply here") if subject in subjects else ("subject", "is about something the call did not ask for")
                    self.assertEqual(check.check_calls([call], DAY), [(want[0], "call 1: %s %s %s" % (x["evidence_id"], f["field"], want[1]))], p.name)
                    tried[tool["name"]] = tried.get(tool["name"], 0) + 1
        self.assertEqual(set(tried), {"visibility_forecast", "flight_risk_score", "flight_options", "gust_front_alert", "aircraft_exposure"})    # the other tools always return all their fields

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
        pairs = [(KIND[p.name.rsplit("-", 1)[0]], read(p)) for p in (ROOT / "rules").glob("*.json")] + [("sampleDay", read(FIX / "sample-day.json"))]
        for p in list((FIX / "tools").glob("*.json")) + list((FIX / "invalid").glob("*.json")):
            d = read(p)
            pairs += [(n, c[k]) for c in d.get("calls", [d]) for n, k in (("toolRequest", "request"), ("toolResult", "result"))]
        for name, v in pairs:
            self.assertEqual(not check.definition(name, v), theirs(name, v))


if __name__ == "__main__":
    unittest.main()
