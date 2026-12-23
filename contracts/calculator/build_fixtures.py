#!/usr/bin/env python3
"""Builds contracts/fixtures: the sample day, the expected scores and the example tool calls.

The storm is a formula: one dust cloud that grows, crosses Riyadh and fades. Everything here is invented sample data.
Run it after a deliberate change; the contract test fails when the files and this script differ.

  contracts/calculator/build_fixtures.py [output directory]
"""
import json, math, pathlib, re, sys
from datetime import datetime, timedelta
from fractions import Fraction

sys.path.insert(0, str(pathlib.Path(__file__).parent))
import risk

DATE, OFFSET, START, END = "2015-04-01", "+03:00", "15:00", "06:00"      # the replay ends on the second day
LABEL = "Sample storm modelled on Riyadh, 1 April 2015. Timing and path only; all values invented."
AIRPORTS = {"RUH": ("Riyadh", 46.70, 24.96), "JED": ("Jeddah", 39.16, 21.68), "DMM": ("Dammam", 49.80, 26.47),
            "MED": ("Madinah", 39.70, 24.55), "AHB": ("Abha", 42.66, 18.24), "TUU": ("Tabuk", 36.62, 28.37),
            "ELQ": ("Qassim", 43.77, 26.30), "DXB": ("Dubai", 55.36, 25.25), "BAH": ("Bahrain", 50.63, 26.27),
            "KWI": ("Kuwait", 47.97, 29.24), "DOH": ("Doha", 51.61, 25.27)}
AIRCRAFT = {"Aircraft 01": "TUU", "Aircraft 02": "JED", "Aircraft 03": "DMM", "Aircraft 04": "AHB",       # where each is at 15:00
            "Aircraft 05": "RUH", "Aircraft 06": "AHB", "Aircraft 07": "TUU", "Aircraft 08": "ELQ"}
FLIGHTS = [("SND 214", "JED", "RUH", "20:30", "22:15", 1), ("SND 305", "RUH", "DMM", "20:45", "22:00", 3),
           ("SND 118", "MED", "RUH", "00:25", "02:01", 2), ("SND 422", "DMM", "JED", "01:00", "03:24", 7),
           ("SND 560", "RUH", "AHB", "05:15", "07:09", 6), ("SND 731", "TUU", "DMM", "17:30", "19:51", 7),
           ("SND 090", "AHB", "RUH", "16:15", "18:00", 6), ("SND 650", "JED", "DXB", "18:00", "20:54", 4),
           ("SND 233", "RUH", "JED", "04:30", "06:30", 5), ("SND 377", "ELQ", "DMM", "23:15", "00:39", 8),
           ("SND 412", "JED", "MED", "17:00", "18:00", 2), ("SND 808", "DMM", "RUH", "15:30", "16:36", 3),
           ("SND 515", "TUU", "JED", "15:15", "17:03", 1), ("SND 620", "AHB", "JED", "15:15", "16:27", 4)]
ALTERNATE, CONNECTIONS = {"SND 214": "DMM"}, {"SND 214": 23}      # the only flight with these samples
ISSUES = [("15:00", 45), ("18:00", -15), ("21:00", 15), ("00:00", 15), ("03:00", 0)]   # issue time, minutes the forecast storm is late
FORECAST_DUST = 0.97
TIMES = ("15:00", "19:00", "20:00", "21:00", "00:00", "03:00", "06:00")    # replay times of expected-scores.json
DELAY_VISIBILITY_KM, DIVERSION_MINUTES, ALTERNATE_WINDOW_MINUTES = 3.0, 45, 180

# The storm: a dust wall that moves east. It passes these longitudes at these hours after 15:00, and even in between.
WALL = [(45.0, 0.0), (46.70, 4 + 40 / 60), (49.80, 8 + 55 / 60), (50.63, 10 + 40 / 60), (51.61, 14 + 10 / 60), (54.0, 20.0)]
GUST_FRONT_AHEAD, RISE = 40 / 60, 20 / 60                         # hours: the gust front before the wall, the wall's own width


def at(hhmm):
    t = datetime.fromisoformat("%sT%s:00%s" % (DATE, hhmm, OFFSET))
    return t if hhmm >= START else t + timedelta(days=1)


def passes(lon):
    """Hours after 15:00 at which the wall passes a longitude, or None where it never comes."""
    for (x0, t0), (x1, t1) in zip(WALL, WALL[1:]):
        if x0 <= lon <= x1:
            return t0 + (t1 - t0) * (lon - x0) / (x1 - x0)
    return None


def storm(lon, lat, t):
    """(dust index, extra gust in kt) at a place, t hours after 15:00."""
    wall = passes(lon)
    if wall is None:
        return 0.03, 0.0
    beside = math.exp(-(max(0.0, 23.0 - lat, lat - 27.5) / 0.8) ** 2)       # its band is 23 to 27.5 degrees north
    since_riyadh = wall - WALL[1][1]
    strength = beside * (1 - 0.007 * max(0.0, since_riyadh))               # it weakens and gets shorter on its way
    thick = min(3.25, max(0.5, 3.25 - 0.55 * since_riyadh))
    age, front = t - wall, t - wall + GUST_FRONT_AHEAD
    dust = 0.0 if age <= 0 else min(1.0, age / RISE) * math.exp(-max(0.0, age - thick) / 8.0)
    return max(0.03, strength * dust), 26 * strength * math.exp(-front / 1.5) if front > -1e-9 else 0.0


def hours(t):
    return (t - at(START)).total_seconds() / 3600


def rounded(x, places):
    n = math.floor(x * 10 ** places + 0.5 + 1e-9)
    return n / 10 ** places if places else n


def weather(dust, gust):
    return {"visibility": rounded(max(0.4, 10 * (1 - 0.95 * dust)), 1), "gust": rounded(12 + 20 * dust + gust, 0), "dust_index": rounded(dust, 2)}


def steps(first, last):
    while first <= last:
        yield first
        first += risk.STEP


def sample_day():
    place = {k: v[1:] for k, v in AIRPORTS.items()}
    observed = {k: [dict(valid_time=t.isoformat(), **weather(*storm(*place[k], hours(t)))) for t in steps(at(START), at(END))] for k in AIRPORTS}
    forecasts = []
    for issue, late in ISSUES:
        start, end = at(issue), at(issue) + timedelta(hours=6)

        def seen(k, t):
            dust, gust = storm(*place[k], hours(t - timedelta(minutes=late)))
            return weather(FORECAST_DUST * dust, gust)
        forecasts.append({"issued": start.isoformat(), "valid_to": end.isoformat(), "storm_late_minutes": late, "units": dict(risk.UNITS),
                          "airports": {k: [dict(valid_time=t.isoformat(), **seen(k, t)) for t in steps(start, end)] for k in AIRPORTS}})
    return {"sample": True, "label": LABEL, "notice": "Invented sample data: airline, aircraft, flights, storm, reports and forecasts. Airport names, codes and positions are real.",
            "scenario_id": "sample-dust-storm", "scenario_version": "2", "date": DATE, "utc_offset": OFFSET,
            "replay_from": at(START).isoformat(), "replay_to": at(END).isoformat(), "delay_visibility_km": DELAY_VISIBILITY_KM,
            "diversion_minutes": DIVERSION_MINUTES, "alternate_window_minutes": ALTERNATE_WINDOW_MINUTES,
            "airports": [{"code": k, "name": n, "lon": lon, "lat": lat} for k, (n, lon, lat) in AIRPORTS.items()],
            "aircraft": [{"aircraft": k, "at": v} for k, v in AIRCRAFT.items()],
            "flights": [{"flight": f, "aircraft": "Aircraft %02d" % n, "from": a, "to": b, "departure": at(d).isoformat(), "arrival": at(r).isoformat(),
                         "alternate": ALTERNATE.get(f), "connections_at_risk": CONNECTIONS.get(f)} for f, a, b, d, r, n in FLIGHTS],
            "observed": {"units": dict(risk.UNITS), "airports": observed}, "forecasts": forecasts}


def expected(day):
    out = {"scenario_id": day["scenario_id"], "scenario_version": day["scenario_version"],
           "note": "Calculated by contracts/calculator/risk.py. Scores are rounded to four decimals; levels use the unrounded score.",
           "results": [], "alerts": [], "exposure": []}
    for version in ("2.0", "2.1"):
        rule = risk.rule_file(version)
        for t in TIMES:
            fc, flights = risk.newest_issue(day, at(t)), {}
            for f in day["flights"]:
                r = risk.score(rule, f, fc, at(t))
                flights[f["flight"]] = {"status": r["status"]} if r["status"] == "landed" else \
                    {"status": r["status"], "reason": r["reason"]} if r["status"] == "not_scored" else \
                    {"status": "scored", "score": risk.half_up(r["score"], 4), "level": r["level"],
                     "parts": {k: risk.half_up(v, 4) for k, v in r["parts"].items()}, "worst_end": r["worst"]["name"]}
            out["results"].append({"rule_version": version, "replay_time": at(t).isoformat(), "forecast_issue": fc["issued"], "flights": flights})
    gusts, dose = risk.rule_file("1.0", "gust-front"), risk.rule_file("1.0", "exposure")
    for t in ("18:00", *TIMES):
        fc, rows = risk.newest_issue(day, at(t)), {}
        for k in AIRPORTS:
            g = risk.gust_front(gusts, fc, k, at(t))
            rows[k] = {"alert": g["alert"], "gust_now": int(g["gust_now"]), **({"expected_time": g["expected_time"].isoformat(), "gust_expected": int(g["gust_expected"])} if g["alert"] else {})}
        out["alerts"].append({"rule": "gust-front-1.0", "replay_time": at(t).isoformat(), "forecast_issue": fc["issued"], "airports": rows})
    for t in TIMES:
        made = {k: risk.exposure(dose, day, k, at(t)) for k in AIRCRAFT}
        out["exposure"].append({"rule": "exposure-1.0", "replay_time": at(t).isoformat(),
                                "aircraft": {k: {"dust_dose": risk.half_up(e["dose"], 2), "over_sample_limit": e["over"]} for k, e in made.items()}})
    return out


class Example:
    """One example tool call: the request the backend sends and the result it must get."""
    def __init__(self, day, tool, arguments, now="20:00", rule="2.0", first=1):
        self.day, self.now, self.rule, self.first = day, at(now), risk.rule_file(rule), first
        self.fc = risk.newest_issue(day, self.now)
        self.snapshot = {"scenario_id": day["scenario_id"], "scenario_version": day["scenario_version"], "replay_time": self.now.isoformat(),
                         "forecast_issue": self.fc["issued"], "rule_version": rule, "session_epoch": 1, "request_id": "req-example-1"}
        self.request = {"snapshot": self.snapshot, "tool": tool, "first_evidence_id": first, "arguments": arguments}
        self.evidence, self.options = [], None
        self.src = {"forecast": {"type": "forecast", "issue": self.fc["issued"]}, "observed": {"type": "observed"}, "schedule": {"type": "schedule"},
                    "bookings": {"type": "sample_bookings"}, "rule": {"type": "rule", "issue": self.fc["issued"], "rule_version": rule},
                    "gust-front": {"type": "sample_rule", "rule": "gust-front-1.0", "issue": self.fc["issued"]}, "exposure": {"type": "sample_rule", "rule": "exposure-1.0"}}

    def add(self, subject, field, value, unit, valid, source, reason=None, airport=None):
        e = {"evidence_id": "e%d" % (self.first + len(self.evidence)),
             "subject": {"type": "flight" if subject.startswith("SND") else "aircraft" if subject.startswith("Aircraft") else "airport", "id": subject}, "field": field,
             "value": value, "unit": unit, "valid_time": valid.isoformat() if valid else None,
             "source": self.src[source] if isinstance(source, str) else source}
        if airport:
            e["airport"] = airport
        if value is None:
            e["missing_reason"] = reason
        self.evidence.append(e)
        return e["evidence_id"]

    def flight(self, name):
        return next(f for f in self.day["flights"] if f["flight"] == name)

    def names_aircraft(self, name):
        return self.add(name, "aircraft", self.flight(name)["aircraft"], "text", None, "schedule")

    def row(self, airport, t):
        return next((r for r in self.fc["airports"][airport] if r["valid_time"] == risk.next_step(t).isoformat()), None)

    def window(self, airport):
        return [r for r in self.fc["airports"][airport] if risk.when(r["valid_time"]) >= self.now]

    def done(self):
        result = {"snapshot": self.snapshot, "tool": self.request["tool"], "status": "ok", "evidence": self.evidence}
        if self.options is not None:
            result["options"] = self.options
        return {"request": self.request, "result": result}


def ex_report(day, airport, **k):
    x = Example(day, "get_airport_report", {"airport": airport}, **k)
    r = next(r for r in day["observed"]["airports"][airport] if r["valid_time"] == x.now.isoformat())
    x.add(airport, "visibility", r["visibility"], "km", x.now, "observed")
    x.add(airport, "gust", r["gust"], "kt", x.now, "observed")
    x.add(airport, "dust_index", r["dust_index"], "index", x.now, "observed")
    x.add(airport, "below_sample_minimum", r["visibility"] < float(x.rule["sample_minimum_km"]), "flag", x.now, "observed")
    return x.done()


def ex_dust(day, airports, time, **k):
    x = Example(day, "dust_forecast", {"airports": airports, "time": time}, **k)
    for a in airports:
        r = x.row(a, at(time)); top = max(x.window(a), key=lambda r: r["dust_index"])
        x.add(a, "dust_index", r["dust_index"], "index", risk.when(r["valid_time"]), "forecast")
        x.add(a, "highest_dust_index", top["dust_index"], "index", risk.when(top["valid_time"]), "forecast")
    return x.done()


def ex_visibility(day, airports, time=None, **k):
    x = Example(day, "visibility_forecast", dict({"airports": airports}, **({"time": time} if time else {})), **k)
    low = float(x.rule["sample_minimum_km"])
    for a in airports:
        if time:
            r = x.row(a, at(time)); t = r and risk.when(r["valid_time"])
            x.add(a, "visibility", r and r["visibility"], "km", t, "forecast", "not_in_window")
            x.add(a, "below_sample_minimum", r and r["visibility"] < low, "flag", t, "forecast", "not_in_window")
        rows = x.window(a); least = min(rows, key=lambda r: r["visibility"]); below = [risk.when(r["valid_time"]) for r in rows if r["visibility"] < low]
        x.add(a, "lowest_visibility", least["visibility"], "km", risk.when(least["valid_time"]), "forecast")
        x.add(a, "goes_below_sample_minimum", bool(below), "flag", risk.when(x.fc["valid_to"]), "forecast")
        for field, t in (("first_below_sample_minimum", below[0] if below else None), ("last_below_sample_minimum", below[-1] if below else None)):
            x.add(a, field, t.isoformat() if t else None, "time", t, "forecast", "not_in_window")
    return x.done()


def ex_risk(day, name, **k):
    x = Example(day, "flight_risk_score", {"flight": name}, **k)
    f = x.flight(name); r = risk.score(x.rule, f, x.fc, x.now)
    x.names_aircraft(name)
    x.add(name, "departure", f["departure"], "time", None, "schedule")
    x.add(name, "arrival", f["arrival"], "time", None, "schedule")
    if r["status"] != "scored":
        why = r.get("reason", "landed")
        x.add(name, "score", None, "score", None, "rule", why)
        x.add(name, "level", None, "text", None, "rule", why)
        return x.done()
    w = r["worst"]; t = w["valid_time"]
    x.add(name, "score", risk.half_up(r["score"], 4), "score", t, "rule")
    x.add(name, "level", r["level"], "text", t, "rule")
    x.add(name, "contribution_visibility", risk.half_up(r["parts"]["visibility"], 4), "score", t, "rule")
    x.add(name, "contribution_gust", risk.half_up(r["parts"]["gust"], 4), "score", t, "rule")
    x.add(name, "worst_end", w["name"], "text", t, "rule")
    x.add(name, "worst_end_visibility", float(w["visibility"]), "km", t, "forecast", airport=w["airport"])
    x.add(name, "worst_end_below_sample_minimum", w["visibility"] < x.rule["sample_minimum_km"], "flag", t, "forecast", airport=w["airport"])
    x.add(name, "worst_end_gust", int(w["gust"]), "kt", t, "forecast", airport=w["airport"])
    return x.done()


def ex_connections(day, name, **k):
    x = Example(day, "connection_check", {"flight": name}, **k)
    x.names_aircraft(name)
    x.add(name, "connections_at_risk", x.flight(name)["connections_at_risk"], "count", None, "bookings", "no_sample_data")
    return x.done()


def ex_front(day, airport, **k):
    x = Example(day, "gust_front_alert", {"airport": airport}, **k)
    now, later = x.row(airport, x.now)["gust"], [r for r in x.window(airport) if x.now < risk.when(r["valid_time"]) <= x.now + timedelta(hours=1)]
    hit = next((r for r in later if r["gust"] >= now + 15 or now < 35 <= r["gust"]), None)
    x.add(airport, "alert", hit is not None, "flag", x.now, "gust-front")
    x.add(airport, "gust_now", now, "kt", x.now, "forecast")
    if hit:
        x.add(airport, "expected_time", hit["valid_time"], "time", risk.when(hit["valid_time"]), "gust-front")
        x.add(airport, "gust_expected", hit["gust"], "kt", risk.when(hit["valid_time"]), "forecast")
    return x.done()


def ex_exposure(day, name, **k):
    x = Example(day, "aircraft_exposure", {"aircraft_or_flight": name}, **k)
    rule = risk.rule_file("1.0", "exposure")
    if name.startswith("SND"):
        x.names_aircraft(name)
        name = x.flight(name)["aircraft"]
    e = risk.exposure(rule, json.loads(json.dumps(day), parse_float=lambda s: Fraction(s)), name, x.now)
    x.add(name, "dust_dose", risk.half_up(e["dose"], 2), "dust_units", x.now, "exposure")
    x.add(name, "sample_limit", int(rule["sample_limit"]), "dust_units", None, "exposure")
    x.add(name, "over_sample_limit", e["over"], "flag", x.now, "exposure")
    return x.done()


def ex_manual(day, **k):
    x = Example(day, "search_ops_manual", {"query": "delay dust arrival"}, **k)
    x.evidence.append({"evidence_id": "e%d" % x.first, "subject": {"type": "manual", "id": "4.2"}, "field": "section_text",
                       "value": "Sample manual. When the destination forecast is below the sample minimum at the arrival time, consider a delay first.",
                       "unit": "text", "valid_time": None, "source": {"type": "manual", "section": "4.2"}})
    return x.done()


def ex_options(day, name, **k):
    x = Example(day, "flight_options", {"flight": name}, **k)
    f = x.flight(name); dep, arr = risk.when(f["departure"]), risk.when(f["arrival"])
    status, minimum, enough = risk.score(x.rule, f, x.fc, x.now), float(x.rule["sample_minimum_km"]), day["delay_visibility_km"]
    vis = lambda airport, t: (x.row(airport, t) or {}).get("visibility")
    ids = {}

    def put(field, value, unit, valid, airport=None, source="forecast", reason=None):
        ids[field] = x.add(name, field, value, unit, valid, source, reason, airport)

    x.names_aircraft(name)
    if status["status"] != "scored":                                  # nothing to offer, and the reason
        why = status["status"]
        put("arrival_visibility", None, "km", None, f["to"], reason=status.get("reason", why))
        reasons = dict.fromkeys(("delay", "use_alternate", "hold"), why)
    else:
        flying, reasons = x.now >= dep, {}
        if not flying:
            v = vis(f["from"], dep)
            put("departure_visibility", v, "km", risk.next_step(dep), f["from"])
            put("departure_below_sample_minimum", v < minimum, "flag", risk.next_step(dep), f["from"])
        v = vis(f["to"], arr)
        put("arrival_visibility", v, "km", risk.next_step(arr), f["to"])
        put("arrival_below_sample_minimum", v < minimum, "flag", risk.next_step(arr), f["to"])
        ahead = [timedelta(minutes=15 * n) for n in range(25)]
        late = next((d for d in ahead if min(vis(f["from"], dep + d) or 0, vis(f["to"], arr + d) or 0) >= enough), None)
        if flying:
            reasons["delay"] = "already_departed"                    # the alternate stays open: divert to it
        elif late is None:
            reasons["delay"] = "none_in_forecast_window"
        elif not late:
            reasons["delay"] = "delay_not_needed"
        else:
            put("delay", int(late.total_seconds() // 60), "min", None)
            put("new_departure", (dep + late).isoformat(), "time", None)
            put("new_arrival", (arr + late).isoformat(), "time", None)
            put("new_departure_visibility", vis(f["from"], dep + late), "km", risk.next_step(dep + late), f["from"])
            put("new_arrival_visibility", vis(f["to"], arr + late), "km", risk.next_step(arr + late), f["to"])
        if v >= enough:
            reasons["hold"] = "arrival_not_affected"
            reasons.setdefault("use_alternate", "arrival_not_affected")
        elif "use_alternate" not in reasons:
            alt = f["alternate"]
            if alt:
                put("alternate", "%s (%s)" % (AIRPORTS[alt][0], alt), "text", None, alt, "schedule")
                there = risk.next_step(arr + timedelta(minutes=day["diversion_minutes"])); last = there + timedelta(minutes=day["alternate_window_minutes"])
                end = min(last, risk.when(x.fc["valid_to"]))
                steps = [there + n * risk.STEP for n in range((end - there) // risk.STEP + 1)]
                seen = {t: vis(alt, t) for t in steps}; known = {t: v for t, v in seen.items() if v is not None}
                falls = any(v < minimum for v in known.values())
                # a gap hides the lowest value; without a fall, so does a forecast that ends too early to say it stays above
                why = "missing_input" if len(known) < len(seen) else "not_in_window" if not seen or last > end and not falls else None
                least = None if why else min(known, key=known.get)
                here = seen.get(there)
                put("alternate_visibility", here, "km", there if here is not None else None, alt, reason="missing_input" if seen else "not_in_window")
                put("alternate_lowest_visibility_3h", least and known[least], "km", least, alt, reason=why)
                put("alternate_below_sample_minimum_3h", True if falls else None if why else False, "flag", end if falls or not why else None, alt, reason=why)
            else:
                reasons["use_alternate"] = "no_sample_alternate"
    departure, arrival = (["%s_visibility" % e, "%s_below_sample_minimum" % e] for e in ("departure", "arrival"))
    cite = {"delay": (["delay", "new_departure", "new_arrival", "new_departure_visibility", "new_arrival_visibility"], departure + arrival),
            "use_alternate": (["alternate", "alternate_visibility", "alternate_lowest_visibility_3h", "alternate_below_sample_minimum_3h"] + arrival, arrival), "hold": (arrival, arrival)}
    x.options = []
    for option, (offered, refused) in cite.items():
        o = {"option": option, "available": option not in reasons, "label": "Illustrative option, not a dispatch clearance",
             "evidence_ids": [ids[i] for i in (refused if option in reasons else offered) if i in ids]}
        if option in reasons:
            o["reason"] = reasons[option]
        x.options.append(o)
    return x.done()


def ex_error(day, name, **k):
    x = Example(day, "flight_risk_score", {"flight": name}, **k).done()
    x["result"].update(status="error", evidence=[], error={"code": "unknown_flight", "message": "No flight %s in the sample schedule." % name})
    return x


def examples(day):
    out = {}
    first = 1
    for key, make in (("airport-report", lambda n: ex_report(day, "RUH", first=n)), ("dust-forecast", lambda n: ex_dust(day, ["RUH"], "22:15", first=n)),
                      ("visibility-forecast", lambda n: ex_visibility(day, ["RUH"], "22:15", first=n)), ("risk-snd214", lambda n: ex_risk(day, "SND 214", first=n)),
                      ("connections-snd214", lambda n: ex_connections(day, "SND 214", first=n)), ("manual", lambda n: ex_manual(day, first=n)),
                      ("options-snd214", lambda n: ex_options(day, "SND 214", first=n)), ("gust-front-dmm", lambda n: ex_front(day, "DMM", first=n)),
                      ("exposure-snd214", lambda n: ex_exposure(day, "SND 214", first=n))):
        out[key] = make(first); first += len(out[key]["result"]["evidence"])
    # one answer uses the nine above together; the rest are answers of their own
    out["other-visibility-all-airports"] = ex_visibility(day, list(AIRPORTS))
    out["other-visibility-after-midnight"] = ex_visibility(day, ["DMM"], "00:30", now="21:00")
    out["other-risk-snd118-rule-2.0"] = ex_risk(day, "SND 118", now="21:00")
    out["other-risk-snd118-rule-2.1"] = ex_risk(day, "SND 118", now="21:00", rule="2.1")
    out["other-risk-departure"] = ex_risk(day, "SND 305")
    out["other-risk-not-scored"] = ex_risk(day, "SND 233")
    out["other-connections-no-data"] = ex_connections(day, "SND 305")
    out["other-options-departure-in-dust"] = ex_options(day, "SND 305")
    out["other-options-delay"] = ex_options(day, "SND 422", now="00:00")
    out["other-options-no-delay-needed"] = ex_options(day, "SND 118", now="21:00")
    out["other-options-no-alternate"] = ex_options(day, "SND 377", now="21:00")
    out["other-options-in-the-air"] = ex_options(day, "SND 214", now="21:00")
    out["other-options-landed"] = ex_options(day, "SND 412")
    out["other-options-not-scored"] = ex_options(day, "SND 233")
    out["other-visibility-beyond-forecast"] = ex_visibility(day, ["RUH"], "01:00")
    out["other-gust-front-on"] = ex_front(day, "RUH", now="18:00")
    out["other-exposure-over-the-limit"] = ex_exposure(day, "Aircraft 05", now="00:00")
    out["other-error-unknown-flight"] = ex_error(day, "SND 999")
    return out


def broken(calls):
    """Examples that must be rejected: the code check.py reports, the reason, and the calls."""
    out = {}

    def case(name, expect, why, change, keys=("risk-snd214",)):
        c = [json.loads(json.dumps(calls[k])) for k in keys]     # plain copies, nothing shared
        change(*c)
        out[name] = (expect, why, c)

    ev = lambda c, field: next(e for e in c["result"]["evidence"] if e["field"] == field)

    def drop(c, field):
        """Leaves one value out and keeps the ids in order, also where the options cite them."""
        gone, old = ev(c, field), [e["evidence_id"] for e in c["result"]["evidence"]]
        c["result"]["evidence"].remove(gone)
        old.remove(gone["evidence_id"])
        new = {o: "e%d" % i for i, o in enumerate(old, c["request"]["first_evidence_id"])}
        [e.update(evidence_id=new[e["evidence_id"]]) for e in c["result"]["evidence"]]
        [o.update(evidence_ids=[new[i] for i in o["evidence_ids"] if i in new]) for o in c["result"].get("options", [])]
    case("missing-unit", "schema", "A value without a unit.", lambda c: ev(c, "worst_end_gust").pop("unit"))
    case("missing-without-reason", "schema", "A missing value gives no reason.", lambda c: ev(c, "score").update(value=None))
    case("value-with-missing-reason", "schema", "Zero stands in for a missing value.", lambda c: ev(c, "score").update(value=0, missing_reason="missing_input"))
    case("dust-index-above-one", "schema", "A dust index outside 0 to 1, for example a percentage.", lambda c: ev(c, "highest_dust_index").update(value=91), ("dust-forecast",))
    case("replay-time-off-step", "schema", "The replay time is not on a 15-minute step.",
         lambda c: [c[k]["snapshot"].update(replay_time="2015-04-01T20:07:00+03:00") for k in ("request", "result")])
    case("option-without-label", "schema", "An option without its label could read as a clearance.", lambda c: c["result"]["options"][0].pop("label"), ("options-snd214",))
    case("four-options", "schema", "More than three options.", lambda c: c["result"]["options"].append(dict(c["result"]["options"][0])), ("options-snd214",))
    case("error-with-evidence", "schema", "A failed call must not carry values.", lambda c: c["result"].update(status="error", error={"code": "invalid_arguments", "message": "x"}))
    case("wrong-unit", "unit", "The right number in the wrong unit.", lambda c: ev(c, "worst_end_visibility").update(unit="index", value=0.9))
    case("wrong-subject", "subject", "A value of another flight.", lambda c: ev(c, "score").update(subject={"type": "flight", "id": "SND 118"}))
    case("older-forecast", "old_source", "A value from an older forecast.", lambda c: ev(c, "worst_end_visibility")["source"].update(issue="2015-04-01T15:00:00+03:00"))
    case("other-rule-version", "old_source", "A score from another rule version.", lambda c: ev(c, "score")["source"].update(rule_version="2.1"))
    case("report-from-the-future", "time", "An observed value from after the replay time.", lambda c: ev(c, "visibility").update(valid_time="2015-04-01T22:15:00+03:00"), ("airport-report",))
    case("forecast-from-the-future", "forecast_issue", "The snapshot pins a forecast that is not issued yet.",
         lambda c: ([c[k]["snapshot"].update(forecast_issue="2015-04-01T21:00:00+03:00") for k in ("request", "result")],
                    [e["source"].update(issue="2015-04-01T21:00:00+03:00") for e in c["result"]["evidence"] if "issue" in e["source"]]))
    case("older-forecast-in-the-whole-call", "forecast_issue", "Every issue field agrees on 15:00, but at 20:00 the newest forecast is from 18:00.",
         lambda c: ([c[k]["snapshot"].update(forecast_issue="2015-04-01T15:00:00+03:00") for k in ("request", "result")],
                    [e["source"].update(issue="2015-04-01T15:00:00+03:00") for e in c["result"]["evidence"] if "issue" in e["source"]]))
    vis, opt, late = ("visibility-forecast",), ("options-snd214",), ("other-options-delay",)
    case("reading-beyond-the-forecast", "time", "Asked for 22:15, answered for 02:00, after the forecast ends.", lambda c: ev(c, "visibility").update(valid_time="2015-04-02T02:00:00+03:00"), vis)
    case("reading-at-another-time", "time", "Asked for 22:15, answered for 22:30, inside the forecast.", lambda c: ev(c, "visibility").update(valid_time="2015-04-01T22:30:00+03:00"), vis)
    case("reading-without-time", "time", "A forecast reading without its time.", lambda c: ev(c, "visibility").update(valid_time=None), vis)
    case("report-without-time", "time", "A report without its time.", lambda c: ev(c, "visibility").update(valid_time=None), ("airport-report",))
    case("report-that-is-old", "time", "A report from 19:45 when there is one from 20:00.", lambda c: ev(c, "visibility").update(valid_time="2015-04-01T19:45:00+03:00"), ("airport-report",))
    case("summary-outside-its-window", "time", "The lowest visibility is dated before the replay time.", lambda c: ev(c, "lowest_visibility").update(valid_time="2015-04-01T19:00:00+03:00"), vis)
    case("schedule-with-a-forecast-time", "time", "A value without a time of its own must say so.", lambda c: ev(c, "arrival").update(valid_time="2015-04-01T22:15:00+03:00"))
    case("other-value", "value", "The right field, airport and time with another number.", lambda c: ev(c, "visibility").update(value=2.3), vis)
    case("missing-although-known", "value", "A known value is reported as missing.", lambda c: ev(c, "visibility").update(value=None, missing_reason="missing_input"), vis)
    case("wrong-missing-reason", "value", "Not scored because the arrival is beyond the forecast, but the reason says landed.", lambda c: ev(c, "score").update(missing_reason="landed"), ("other-risk-not-scored",))
    case("planned-departure-left-out", "field", "The options do not show visibility at the planned departure.",
         lambda c: drop(c, "departure_visibility"), opt)
    case("field-left-out", "field", "The result leaves out whether visibility goes below the minimum.",
         lambda c: drop(c, "goes_below_sample_minimum"), vis)
    case("reading-not-asked-for", "field", "The call asks for no time, and the result still gives a value for one: 99 km, without a time.",
         lambda c: (c["request"]["arguments"].pop("time"), ev(c, "visibility").update(value=99, valid_time=None)), vis)

    def extra(c, field, value, unit, source, **more):
        """One more value at the end of a result."""
        c["result"]["evidence"].append(dict({"evidence_id": "e%d" % (c["request"]["first_evidence_id"] + len(c["result"]["evidence"])), "subject": dict(c["result"]["evidence"][0]["subject"]),
                                             "field": field, "value": value, "unit": unit, "valid_time": None, "source": dict({"type": source}, **more.pop("src", {}))}, **more))
    issue = {"issue": "2015-04-01T21:00:00+03:00"}
    case("delay-after-departure", "field", "In the air a delay is not offered, but the result still says 75 minutes.",
         lambda c: extra(c, "delay", 75, "min", "forecast", src=issue), ("other-options-in-the-air",))
    case("departure-after-departure", "field", "In the air the departure is behind, but the result still has its field.",
         lambda c: extra(c, "departure_visibility", None, "km", "forecast", src=issue, airport="JED", missing_reason="landed"), ("other-options-in-the-air",))
    case("contribution-without-a-score", "field", "The flight has no score, but the result still lists a contribution.",
         lambda c: extra(c, "contribution_gust", None, "score", "rule", src={"issue": "2015-04-01T18:00:00+03:00", "rule_version": "2.0"}, missing_reason="arrival_beyond_forecast"), ("other-risk-not-scored",))
    case("count-missing-for-another-reason", "value", "There is no sample count for this flight, but the reason says landed.",
         lambda c: ev(c, "connections_at_risk").update(missing_reason="landed"), ("other-connections-no-data",))
    ids = lambda c, *names: [ev(c, n)["evidence_id"] for n in names]
    case("delay-with-hold-evidence", "options", "The delay cites only what the hold cites.", lambda c: c["result"]["options"][0].update(evidence_ids=list(c["result"]["options"][2]["evidence_ids"])), late)
    case("delay-without-new-departure", "options", "The delay does not cite visibility at the new departure.",
         lambda c: c["result"]["options"][0]["evidence_ids"].remove(ids(c, "new_departure_visibility")[0]), late)
    case("hold-with-alternate-evidence", "options", "The hold also cites the alternate.", lambda c: c["result"]["options"][2]["evidence_ids"].extend(ids(c, "alternate")), opt)
    case("alternate-at-another-airport", "airport", "Visibility at the alternate was read at Qassim, not Dammam.", lambda c: ev(c, "alternate_visibility").update(airport="ELQ"), opt)
    case("arrival-read-at-departure", "airport", "Visibility at arrival was read at the departure airport.", lambda c: ev(c, "arrival_visibility").update(airport="JED"), opt)
    case("reading-without-airport", "airport", "Visibility at the new departure does not say where.", lambda c: ev(c, "new_departure_visibility").pop("airport"), late)
    case("departure-visibility-of-arrival", "value", "The departure field carries the number of the arrival.", lambda c: ev(c, "departure_visibility").update(value=ev(c, "arrival_visibility")["value"]), opt)
    case("departure-flag-wrong", "value", "The departure is reported below the sample minimum, and is not.", lambda c: ev(c, "departure_below_sample_minimum").update(value=True), opt)
    case("new-departure-at-old-time", "time", "Visibility at the new departure is dated to the planned one.", lambda c: ev(c, "new_departure_visibility").update(valid_time="2015-04-02T01:00:00+03:00"), late)
    case("delay-too-short", "value", "A delay after which visibility is still below 3 km.", lambda c: ev(c, "delay").update(value=ev(c, "delay")["value"] - 15), late)
    case("delay-of-zero", "options", "Departure in dust: the arrival is clear, but a delay is not simply unneeded.",
         lambda c: c["result"]["options"][0].update(reason="delay_not_needed"), ("other-options-departure-in-dust",))
    case("hold-although-arrival-clear", "options", "A hold is offered although the arrival has 3 km or more.",
         lambda c: (c["result"]["options"][2].pop("reason"), c["result"]["options"][2].update(available=True)), ("other-options-departure-in-dust",))
    case("alternate-refused-in-the-air", "options", "A flight in the air can still divert, but its alternate is refused.",
         lambda c: c["result"]["options"][1].update(available=False, reason="already_departed", evidence_ids=ids(c, "arrival_visibility", "arrival_below_sample_minimum")), ("other-options-in-the-air",))
    case("option-left-out", "options", "Only two of the three options.", lambda c: c["result"]["options"].pop(), opt)
    case("alternate-read-at-planned-arrival", "time", "Visibility at the alternate is dated to the planned arrival, not to the diverted one.", lambda c: ev(c, "alternate_visibility").update(valid_time="2015-04-01T22:15:00+03:00"), opt)
    case("alternate-risk-hidden", "value", "The alternate falls below the minimum within three hours, and the result says no.", lambda c: ev(c, "alternate_below_sample_minimum_3h").update(value=False), opt)
    case("alternate-risk-not-cited", "options", "The alternate is offered without its forecast for the three hours after.",
         lambda c: c["result"]["options"][1]["evidence_ids"].remove(ids(c, "alternate_below_sample_minimum_3h")[0]), opt)
    case("aircraft-left-out", "field", "The result does not name the aircraft of the flight.", lambda c: drop(c, "aircraft"))
    case("other-aircraft-of-flight", "value", "The flight is tied to another aircraft.", lambda c: ev(c, "aircraft").update(value="Aircraft 05"))
    front, dose = ("other-gust-front-on",), ("other-exposure-over-the-limit",)
    case("alert-hidden", "value", "The gust front is coming, and the result says no alert.", lambda c: ev(c, "alert").update(value=False), front)
    case("alert-without-a-front", "field", "No alert, but the result still gives an expected time.",
         lambda c: extra(c, "expected_time", "2015-04-01T20:15:00+03:00", "time", "sample_rule", src={"rule": "gust-front-1.0", "issue": "2015-04-01T18:00:00+03:00"}, valid_time="2015-04-01T20:15:00+03:00"), ("gust-front-dmm",))
    case("alert-from-the-exposure-rule", "old_source", "The alert names another sample rule.", lambda c: ev(c, "alert")["source"].update(rule="exposure-1.0"), front)
    case("alert-without-its-forecast", "schema", "The alert does not say which forecast it comes from.", lambda c: ev(c, "alert")["source"].pop("issue"), front)
    case("dose-of-another-aircraft", "subject", "The dose of an aircraft that was not asked for.", lambda c: ev(c, "dust_dose").update(subject={"type": "aircraft", "id": "Aircraft 04"}), dose)
    case("dose-wrong", "value", "Another dose than the reports give.", lambda c: ev(c, "dust_dose").update(value=9.5), dose)
    case("limit-hidden", "value", "The aircraft is over the sample limit, and the result says no.", lambda c: ev(c, "over_sample_limit").update(value=False), dose)
    case("snapshot-set-by-model", "arguments", "The model tries to set the replay time.", lambda c: c["request"]["arguments"].update(replay_time="2015-04-02T00:00:00+03:00"))
    case("unknown-tool", "tool", "A tool that does not exist.", lambda c: [c[k].update(tool="cancel_flight") for k in ("request", "result")])
    case("unknown-field", "field", "A field the tool does not have.", lambda c: ev(c, "score").update(field="accuracy"))
    case("result-of-other-snapshot", "result_snapshot", "The result was made after a reset.", lambda c: c["result"]["snapshot"].update(session_epoch=2))
    case("repeated-evidence-id", "evidence_id", "Two calls of one answer both start at e1.",
         lambda a, b: [c["request"].update(first_evidence_id=1) or [e.update(evidence_id="e%d" % i) for i, e in enumerate(c["result"]["evidence"], 1)] for c in (a, b)], ("airport-report", "risk-snd214"))
    case("mixed-snapshots", "mixed_snapshots", "A reset happened between two calls of one answer.",
         lambda a, b: [b[k]["snapshot"].update(session_epoch=2) for k in ("request", "result")], ("airport-report", "risk-snd214"))
    return out


def build(out):
    out = pathlib.Path(out); [(out / d).mkdir(parents=True, exist_ok=True) for d in ("tools", "invalid")]
    day = sample_day()
    (out / "sample-day.json").write_text(compact(json.dumps(day, indent=1)) + "\n")
    exact = risk.load(out / "sample-day.json")
    (out / "expected-scores.json").write_text(json.dumps(expected(exact), indent=1) + "\n")
    calls = examples(day)
    for name, x in calls.items():
        (out / "tools" / (name + ".json")).write_text(json.dumps(x, indent=1) + "\n")
    for name, (expect, why, changed) in broken(calls).items():
        (out / "invalid" / (name + ".json")).write_text(json.dumps({"why": why, "expect": expect, "calls": changed}, indent=1) + "\n")


def compact(text):
    """One line per table row keeps the file readable."""
    return re.sub(r"\{\s*(\"valid_time\"[^{}]*?)\s*\}", lambda m: "{" + re.sub(r"\s*\n\s*", " ", m.group(1)) + "}", text)


if __name__ == "__main__":
    build(sys.argv[1] if len(sys.argv) > 1 else risk.ROOT / "contracts/fixtures")
