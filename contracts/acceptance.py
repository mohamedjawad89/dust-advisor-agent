#!/usr/bin/env python3
"""Checks that the sample storm tells the story the demo needs. One line per point, with the numbers it rests on.

  contracts/acceptance.py        exit 1 when a point does not hold

Python 3.9 or later, standard library only. The values come from fixtures/sample-day.json and calculator/risk.py.
"""
import pathlib, sys
from datetime import timedelta

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import check
from check import risk

COMPARE_AT, COMPARED = "21:00", "SND 118"                         # the flight that shows rule 2.0 beside 2.1 on stage


def points(day):
    """(holds, text) for each point."""
    at = lambda hhmm: risk.moment(day, hhmm)
    hm = lambda t: t.strftime("%H:%M") if t else "never"
    rules = {v: risk.rule_file(v) for v in ("2.0", "2.1")}
    minimum, gusts, limit = rules["2.0"]["sample_minimum_km"], risk.rule_file("1.0", "gust-front"), risk.rule_file("1.0", "exposure")
    score = lambda f, t, v="2.0": risk.score(rules[v], f, risk.newest_issue(day, t), t)
    flight = lambda name: next(f for f in day["flights"] if f["flight"] == name)
    seen = {k: [(risk.when(r["valid_time"]), r["visibility"], r["gust"]) for r in rows] for k, rows in day["observed"]["airports"].items()}
    first = lambda k, km: next((t for t, v, _ in seen[k] if v < km), None)
    steps = [t for t, _, _ in seen["RUH"]]
    options = lambda f, t, v: [check.Facts(day, {"replay_time": t.isoformat(), "rule_version": v}, "flight_options", {"flight": f["flight"]}).option_reason(o)
                               for o in ("delay", "use_alternate", "hold")]
    out = []

    levels = [score(f, at("15:00")).get("level") for f in day["flights"]]
    out.append((not {"amber", "red"} & set(levels), "15:00: no flight amber or red (%d green, %d not scored)" % (levels.count("green"), levels.count(None))))

    alert = next((t for t in steps if risk.gust_front(gusts, risk.newest_issue(day, t), "RUH", t)["alert"]), None)
    dust = first("RUH", 5)
    out.append((bool(alert and dust and dust - alert >= timedelta(minutes=30)), "Riyadh: gust front alert from %s, visibility below 5 km from %s" % (hm(alert), hm(dust))))

    r = score(flight("SND 214"), at("20:00"))
    out.append((r.get("level") == "red", "20:00: SND 214 is %s under rule 2.0 (%s)" % (r.get("level", r["status"]), "%.2f" % r["score"] if "score" in r else "no score")))

    f, t = flight(COMPARED), at(COMPARE_AT)
    a, b = (score(f, t, v).get("level") for v in rules)
    changed = [x["flight"] for x in day["flights"] if score(x, t).get("level") != score(x, t, "2.1").get("level")]
    same = options(f, t, "2.0") == options(f, t, "2.1")
    out.append((changed == [COMPARED] and same, "%s: only %s changes, %s under 2.0 and %s under 2.1; its options are %s" % (COMPARE_AT, ", ".join(changed) or "no flight", a, b, "the same" if same else "different")))

    facts = check.Facts(day, {"replay_time": at("20:00").isoformat(), "rule_version": "2.0"}, "flight_options", {"flight": "SND 214"})
    there = facts.arr + timedelta(minutes=int(day["diversion_minutes"]))
    v, (low, when, below, _, _) = facts.forecast("DMM", there), facts.alternate_window("DMM")
    out.append((facts.flight["alternate"] == "DMM" and v is not None and v > 3 and below is True,
                "20:00: Dammam forecast %.1f km at the diverted arrival %s, then %s km at %s" % (v, hm(there), low and "%.1f" % low, hm(when))))

    dose = lambda t: {x["aircraft"]: risk.exposure(limit, day, x["aircraft"], t) for x in day["aircraft"]}
    early = [k for t in steps if t < at("19:00") for k, e in dose(t).items() if e["over"]]
    out.append((not early, "Before 19:00 no aircraft is over the sample dust limit"))
    parked = [x["aircraft"] for x in day["aircraft"] if at_riyadh(day, x, at("19:00"), at("04:00"))]
    end = dose(at("06:00"))
    over = [k for k in parked if end[k]["over"]]
    out.append((len(parked) >= 2 and bool(over), "Parked at Riyadh from 19:00 to 04:00: %s; over the limit by 06:00: %s" % (", ".join(parked) or "none", ", ".join(over) or "none")))

    wrong = [(f["flight"], hm(t)) for t in steps for f in day["flights"]
             if score(f, t)["status"] == "scored" and risk.when(f["arrival"]) > risk.when(risk.newest_issue(day, t)["valid_to"])]
    out.append((not wrong, "No flight is scored while its arrival lies beyond the newest forecast"))

    front = next((t for t, _, g in seen["RUH"] if g >= gusts["reaches_kt"]), None)
    out.append((front == at("19:00") and first("RUH", minimum) == at("20:00"), "Riyadh: gust front at %s, below the minimum from %s" % (hm(front), hm(first("RUH", minimum)))))
    path = {k: first(k, minimum) for k in ("DMM", "BAH", "DOH")}
    want = {"DMM": "00:30", "BAH": "02:00", "DOH": "05:30"}
    out.append((all(path[k] and abs(path[k] - at(want[k])) <= timedelta(minutes=15) for k in path), "Below the minimum: Dammam from %s, Bahrain from %s, Doha from %s" % tuple(hm(path[k]) for k in ("DMM", "BAH", "DOH"))))
    clear = {k: min(v for _, v, _ in seen[k]) for k in ("JED", "MED", "AHB", "TUU", "KWI")}
    out.append((min(clear.values()) > 3, "Jeddah, Madinah, Abha, Tabuk and Kuwait stay above 3 km (lowest %.1f)" % min(clear.values())))
    return out


def at_riyadh(day, aircraft, start, end):
    """Whether an aircraft stands at Riyadh for the whole time."""
    place = aircraft["at"]
    for f in sorted((f for f in day["flights"] if f["aircraft"] == aircraft["aircraft"]), key=lambda f: risk.when(f["departure"])):
        if risk.when(f["arrival"]) <= start:
            place = f["to"]
        elif risk.when(f["departure"]) < end:
            return False
    return place == "RUH"


def main():
    found = points(check.sample_day())
    for holds, text in found:
        print("%s %s" % ("ok  " if holds else "FAIL", text))
    return 0 if all(holds for holds, _ in found) else 1


if __name__ == "__main__":
    sys.exit(main())
