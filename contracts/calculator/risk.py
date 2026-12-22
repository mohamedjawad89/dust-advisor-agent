#!/usr/bin/env python3
"""Calculator of the three sample rules, for checking other implementations: dust risk, gust front alert, dust exposure.

It is written from the text of the rules and shares no code with the service. It works in exact fractions, so a
score that lies exactly on a threshold is decided correctly. Python 3.9 or later, standard library only.

  contracts/calculator/risk.py --at 20:00                       every flight, rule 2.0, the alerts and the aircraft
  contracts/calculator/risk.py --at 22:00 --rule 2.1 --flight "SND 118" --explain
"""
import argparse, json, pathlib
from datetime import datetime, timedelta
from fractions import Fraction

ROOT = pathlib.Path(__file__).resolve().parents[2]
STEP = timedelta(minutes=15)
UNITS = {"visibility": "km", "gust": "kt", "dust_index": "index"}


def load(path):
    """JSON with exact numbers: 0.3 is 3/10, not the nearest binary float."""
    return json.loads(pathlib.Path(path).read_text(), parse_float=Fraction, parse_int=Fraction)


def rule_file(version, rule="dust-risk"):
    return load(ROOT / "rules" / ("%s-%s.json" % (rule, version)))


def when(text):
    return datetime.fromisoformat(text)


def moment(day, hhmm):
    """HH:MM in the scenario. The replay crosses midnight: a time before its start is on the second day."""
    t = when("%sT%s:00%s" % (day["date"], hhmm, day["utc_offset"]))
    return t if t >= when(day["replay_from"]) else t + timedelta(days=1)


def clamp(x):
    return max(Fraction(0), min(Fraction(1), x))


def next_step(t):
    """The forecast step at t, or the next one when t lies between two steps."""
    floor = t.replace(minute=t.minute - t.minute % 15, second=0, microsecond=0)
    return floor if floor == t else floor + STEP


def newest_issue(day, now):
    issued = [f for f in day["forecasts"] if when(f["issued"]) <= now]
    return max(issued, key=lambda f: when(f["issued"])) if issued else None


class NotScored(Exception):
    pass


def read(forecast, row, field):
    """One input. A missing value or a unit other than the contract's stops the scoring; nothing is converted."""
    if forecast["units"].get(field) != UNITS[field]:
        raise NotScored("unit_mismatch")
    if row is None or row.get(field) is None:
        raise NotScored("missing_input")
    return Fraction(row[field])


def end_parts(rule, forecast, airport, t):
    step = next_step(t)
    row = next((r for r in forecast["airports"].get(airport, []) if when(r["valid_time"]) == step), None)
    vis, gust = read(forecast, row, "visibility"), read(forecast, row, "gust")
    v, g = rule["visibility"], rule["gust"]
    V = clamp((v["starts_below_km"] - vis) / (v["starts_below_km"] - v["full_at_km"]))
    G = clamp((gust - g["starts_above_kt"]) / (g["full_at_kt"] - g["starts_above_kt"]))
    return {"airport": airport, "valid_time": step, "visibility": vis, "gust": gust, "V": V, "G": G,
            "end": v["weight"] * V + g["weight"] * G}


def score(rule, flight, forecast, now):
    """The result for one flight at replay time `now`. Status is scored, not_scored or landed."""
    dep, arr = when(flight["departure"]), when(flight["arrival"])
    if now >= arr:
        return {"status": "landed"}
    try:
        if forecast is None:
            raise NotScored("missing_input")
        if arr > when(forecast["valid_to"]):
            raise NotScored("arrival_beyond_forecast")
        ends = [dict(end_parts(rule, forecast, flight["to"], arr), name="arrival")]
        if now < dep:                                                   # after take-off only the arrival counts
            ends.append(dict(end_parts(rule, forecast, flight["from"], dep), name="departure"))
        worst = max(ends, key=lambda e: e["end"])                       # equal ends: the arrival is named
    except NotScored as e:
        return {"status": "not_scored", "reason": str(e)}
    parts = {"visibility": rule["visibility"]["weight"] * worst["V"], "gust": rule["gust"]["weight"] * worst["G"]}
    total = sum(parts.values())                                         # the end score of the worse end
    lv = rule["levels"]
    level = "red" if total >= lv["red_from"] else "amber" if total >= lv["amber_from"] else "green"
    return {"status": "scored", "score": total, "level": level, "parts": parts, "worst": worst, "ends": ends}


def gust_front(rule, forecast, airport, now):
    """The sample gust front alert of one airport: alert, the gust now, and the first step that raises it."""
    rows = {when(r["valid_time"]): r for r in forecast["airports"].get(airport, [])}
    try:
        base, ahead, t = read(forecast, rows.get(now), "gust"), [], now + STEP
        while t <= now + timedelta(minutes=int(rule["look_ahead_minutes"])):
            ahead.append((t, read(forecast, rows.get(t), "gust")))
            t += STEP
    except NotScored as e:
        return {"alert": None, "reason": str(e)}
    hit = next(((t, g) for t, g in ahead if g >= base + rule["rise_kt"] or base < rule["reaches_kt"] <= g), None)
    return {"alert": hit is not None, "gust_now": base, "expected_time": hit and hit[0], "gust_expected": hit and hit[1]}


def exposure(rule, day, name, now):
    """The sample dust units of one aircraft, from the observed values between the start of the replay and `now`."""
    place = next(a["at"] for a in day["aircraft"] if a["aircraft"] == name)
    legs = sorted((when(f["departure"]), when(f["arrival"]), f["from"], f["to"]) for f in day["flights"] if f["aircraft"] == name)
    seen = {k: {when(r["valid_time"]): r for r in rows} for k, rows in day["observed"]["airports"].items()}
    units, start, dose = day["observed"], when(day["replay_from"]), Fraction(0)
    dust = lambda airport, t: read(units, seen[airport].get(t), "dust_index")
    try:
        for dep, arr, a, b in legs:                                     # one departure and one arrival per flight
            for t, airport in ((next_step(dep), a), (next_step(arr), b)):
                dose += rule["take_off_or_landing_factor"] * dust(airport, t) if t <= now else 0
        stays, since = [], start                                        # (airport, from, to) on the ground
        for dep, arr, a, b in legs:
            stays.append((place, since, dep))
            place, since = b, arr
        stays.append((place, since, now))
        for airport, first, last in stays:
            t = start + STEP
            while t <= min(last, now):
                dose += dust(airport, t) if t - STEP >= first else 0    # only a whole quarter hour on the ground
                t += STEP
    except NotScored as e:
        return {"dose": None, "reason": str(e)}
    return {"dose": dose, "over": dose > rule["sample_limit"]}


def half_up(x, places):
    """Decimal rounding of an exact fraction, half away from zero, as a float for printing."""
    n = Fraction(x) * 10 ** places
    return float(Fraction((n + Fraction(1, 2)).__floor__(), 10 ** places))


def main():
    p = argparse.ArgumentParser(description="Score the sample flights with a risk rule version.")
    p.add_argument("--day", default=str(ROOT / "contracts/fixtures/sample-day.json"))
    p.add_argument("--at", required=True, help="replay time, HH:MM")
    p.add_argument("--rule", default="2.0")
    p.add_argument("--flight")
    p.add_argument("--explain", action="store_true", help="show the inputs and each part")
    a = p.parse_args()
    day, rule = load(a.day), rule_file(a.rule)
    now = moment(day, a.at)
    fc = newest_issue(day, now)
    print("As of %s, forecast issued %s, rule %s. Sample data." % (a.at, fc["issued"][11:16] if fc else "none", a.rule))
    for f in day["flights"]:
        if a.flight and f["flight"] != a.flight:
            continue
        r = score(rule, f, fc, now)
        text = {"landed": "Landed", "not_scored": "Not scored (%s)" % r.get("reason")}.get(r["status"])
        print("%s %s-%s  %s" % (f["flight"], f["from"], f["to"], text or "%.2f %s" % (half_up(r["score"], 2), r["level"])))
        if a.explain and r["status"] == "scored":
            for e in r["ends"]:
                print("  %-9s %s at %s: visibility %.1f km, gust %d kt, V %.4f, G %.4f, end %.4f" % (
                    e["name"], e["airport"], e["valid_time"].strftime("%H:%M"), e["visibility"], e["gust"], e["V"], e["G"], e["end"]))
            print("  parts     " + ", ".join("%s %.4f" % (k, v) for k, v in r["parts"].items()) + "; score %.4f" % r["score"])
    if a.flight:
        return
    gusts, dose = rule_file("1.0", "gust-front"), rule_file("1.0", "exposure")
    for x in day["airports"]:
        g = gust_front(gusts, fc, x["code"], now)
        if g["alert"]:
            print("Gust front alert (sample rule) %s: %d kt at %s, now %d kt" % (x["code"], g["gust_expected"], g["expected_time"].strftime("%H:%M"), g["gust_now"]))
    for x in day["aircraft"]:
        e = exposure(dose, day, x["aircraft"], now)
        print("%s  %.2f sample dust units%s" % (x["aircraft"], e["dose"], ", over the sample limit" if e["over"] else ""))


if __name__ == "__main__":
    main()
