#!/usr/bin/env python3
"""Risk rule calculator, for checking other implementations.

It is written from the text of the rule and shares no code with the service. It works in exact fractions, so a
score that lies exactly on a threshold is decided correctly. Python 3.9 or later, standard library only.

  contracts/calculator/risk.py --at 11:00                       every flight, rule 1.0
  contracts/calculator/risk.py --at 11:00 --rule 1.1 --flight "SND 118" --explain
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


def rule_file(version):
    return load(ROOT / "rules" / ("dust-risk-%s.json" % version))


def when(text):
    return datetime.fromisoformat(text)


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
        taken_off = now >= dep
        if not taken_off:
            ends.append(dict(end_parts(rule, forecast, flight["from"], dep), name="departure"))
        worst = max(ends, key=lambda e: e["end"])                       # equal ends: the arrival is named
        rows = {when(r["valid_time"]): r for r in forecast["routes"].get(flight["flight"], [])}
        step, track = next_step(dep), []
        while step <= next_step(arr):
            if not taken_off or step > now:                             # the part of the track still ahead
                track.append((read(forecast, rows.get(step), "dust_index"), step))
            step += STEP
        if not track:
            raise NotScored("missing_input")
        R, r_step = max(track, key=lambda x: x[0])
    except NotScored as e:
        return {"status": "not_scored", "reason": str(e)}
    w = rule["score"]
    parts = {"visibility": w["end_weight"] * rule["visibility"]["weight"] * worst["V"],
             "gust": w["end_weight"] * rule["gust"]["weight"] * worst["G"],
             "route": w["route_weight"] * clamp(R)}
    total = sum(parts.values())
    lv = rule["levels"]
    level = "red" if total >= lv["red_from"] else "amber" if total >= lv["amber_from"] else "green"
    return {"status": "scored", "score": total, "level": level, "parts": parts, "worst": worst, "ends": ends,
            "route_dust": R, "route_step": r_step}


def half_up(x, places):
    """Decimal rounding of an exact fraction, half away from zero, as a float for printing."""
    n = Fraction(x) * 10 ** places
    return float(Fraction((n + Fraction(1, 2)).__floor__(), 10 ** places))


def main():
    p = argparse.ArgumentParser(description="Score the sample flights with a risk rule version.")
    p.add_argument("--day", default=str(ROOT / "contracts/fixtures/sample-day.json"))
    p.add_argument("--at", required=True, help="replay time, HH:MM")
    p.add_argument("--rule", default="1.0")
    p.add_argument("--flight")
    p.add_argument("--explain", action="store_true", help="show the inputs and each part")
    a = p.parse_args()
    day, rule = load(a.day), rule_file(a.rule)
    now = when(day["date"] + "T" + a.at + ":00" + day["utc_offset"])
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
            print("  route     highest dust index %.2f at %s" % (r["route_dust"], r["route_step"].strftime("%H:%M")))
            print("  parts     " + ", ".join("%s %.4f" % (k, v) for k, v in r["parts"].items()) + "; score %.4f" % r["score"])


if __name__ == "__main__":
    main()
