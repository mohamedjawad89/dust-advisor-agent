# Contract, version 2

| File | What it is |
|---|---|
| `advisor.schema.json` | JSON Schema for a tool request, a tool result, the three kinds of rule file and the sample storm |
| `tools.json` | The nine read-only tools: what the model is given, and every field a result may carry, with its unit |
| `check.py` | Checks tool calls against both, and against the rules below |
| `acceptance.py` | Checks that the sample storm tells the story of the demo, one line per point |
| `fixtures/sample-day.json` | Airports, aircraft, flights, reports and the five forecasts, 15:00 to 06:00 |
| `fixtures/expected-scores.json` | Every flight at seven replay times under both rule versions, every gust front alert and every aircraft's dose |
| `fixtures/tools/` | Example calls. The nine without `other-` belong to one answer at 20:00 |
| `fixtures/invalid/` | Calls that must be rejected, each with the reason |
| `calculator/risk.py` | The three rules, written a second time for checking. Any service must match its results |
| `calculator/build_fixtures.py` | Builds `fixtures/` |
| `worked-example.md` | Two flights and one aircraft worked by hand |

The rules are in `rules/`: `dust-risk-2.0.json` is the active one, `dust-risk-2.1.json` a stricter trial version for comparison, `gust-front-1.0.json` and `exposure-1.0.json` the two others. The snapshot names the version of the dust risk rule only; the other two have one version each.

## The snapshot

One answer uses one frozen snapshot: scenario, replay time, forecast issue, rule version, session epoch and request id. The backend makes it when the question starts and sends it with every tool call. The model writes only `arguments`; it never sees or sets the snapshot. The backend therefore removes the snapshot from a result before the model gets it.

Tool calls of one answer run one after another. Evidence ids count up through them. A new answer, or a change of provider, starts again at `e1`.

`check.py` enforces what a schema cannot say. It compares calls with the sample storm, so it covers the sample scenario only:

* a result repeats the snapshot of its request, and all calls of one answer share it;
* the pinned forecast is the newest one at the replay time;
* every value has a field of that tool, in its unit, about the flight, aircraft or airport asked for;
* a result has exactly the fields its call asks for. None is left out, and none is added, not even as missing;
* every value has the airport, the time and the number that the sample storm gives for that field;
* evidence ids count up from `first_evidence_id` and are never used twice in one answer;
* each option cites its own evidence, and is offered or refused as the rules below say.

A running service must also check what one file cannot show: the first result against the backend's own snapshot, and the `session_epoch` once more before the answer is shown. Its error code is `stale_session`.

## Evidence

Each value has an id, a subject, a field, a unit, a valid time and a source. A value about a flight that was read at an airport also names that `airport`. A missing value is `null` with a `missing_reason`, never zero, and the reason must be the true one. In its text the model writes `{{e12}}` where a value belongs.

`tools.json` says for each field which time it has (`time`), where it is read (`airport`), when it is there, and only then (`given`) and how the backend prints it (`decimals`). Times print as HH:MM. The time is `null` only for values without one, such as a schedule entry.

Comparisons such as "below the sample minimum" are fields of their own, so the model does not have to compare. When a printed score sits on a threshold, `level` decides, because it comes from the unrounded score.

## Options

All three options are always listed, in the order delay, alternate, hold. One that is not available gives the first reason that applies:

1. `landed` or `not_scored`, for all three.
2. Delay: `already_departed`, then `none_in_forecast_window` or `delay_not_needed`.
3. Alternate and hold: `arrival_not_affected`, when the planned arrival has 3 km or more.
4. Alternate: `no_sample_alternate`.

`use_alternate` means planning with the alternate before departure and diverting to it in the air. So a flight in the air can still use its alternate or hold.

## Gust front alert and dust exposure

* **Alert.** `gust_front_alert` reads the pinned forecast only. `expected_time` and `gust_expected` are there only when `alert` is true. A missing input gives no answer with its reason, never "no alert".
* **Dose.** `aircraft_exposure` reads the reports up to the replay time. Asked by flight, it also names the aircraft of that flight. `over_sample_limit` is a field of its own: more than 10 units.
* Both are sample rules. Their values have the source type `sample_rule` and name the rule file. On a screen: "Gust front alert (sample rule)" and "Sample dust limit", never a wind shear warning, never a maintenance check.

## Points the rule text leaves open, and what is decided

1. **Take-off and landing.** A flight is in the air from its departure minute and landed from its arrival minute. A landed flight has no score.
2. **Dust index** has two decimals.
3. **A wrong unit** gives "Not scored" with the reason `unit_mismatch`. Nothing is converted.
4. **Dates and label.** The storm runs from 15:00 on 1 April 2015 to 06:00 on 2 April. All times are Riyadh time, Dubai and Doha included. A screen shows "1 Apr" or "2 Apr" with the time, always beside the `label` of the sample storm.
5. **Times in arguments** are HH:MM. From 15:00 on they are on the first day, before that on the second.
6. **"From now"** in the forecast tools means from the replay time to the end of the pinned forecast.
7. **Delay option.** The shortest delay, in quarter hours, after which forecast visibility is 3 km or more at both the new departure and the new arrival. The new arrival must lie inside the forecast.
8. **Alternate and connections** exist for SND 214 only. Other flights answer `no_sample_data` or `no_sample_alternate`.
9. **Visibility at the alternate** is a value about the flight, read at the diverted arrival: the planned arrival plus 45 minutes. A sentence may name the alternate airport only with that flight's `alternate...` fields.
10. **The three hours after it.** The window starts at the diverted arrival and includes both ends. A forecast that ends inside the window can show that the alternate falls below the minimum, but not that it stays above. In that second case both fields are missing with `not_in_window`.
    `alternate_lowest_visibility_3h` is the lowest of the readings that the forecast has inside the window, with its time. When the forecast ends early it is not the lowest of the whole three hours, so a screen or an answer gives the value with its time, or says "forecast", and never "the lowest in three hours".
    A reading that is null or absent hides the lowest value (`missing_input`). The flag is then `true` if another reading is below the minimum, else missing with the same reason.
11. **A gust that "reaches" 35 kt** is below 35 kt now. Where the gust is already that high the front has arrived, and only a rise of 15 kt raises the alert again. The step now is not part of the next 60 minutes; the step 60 minutes ahead is.
12. **Dose on the ground.** Only whole quarter hours on the ground count, each with the dust index at its end. A departure or arrival between two steps uses the next step, and counts once the replay has reached that step.

## Limits

The calculator shares no code with a service, but the example tool results are built with it. `check.py` compares scores, alerts and doses with the calculator too. So the examples show the form of a result, and `expected-scores.json` is the check on the numbers. `worked-example.md` checks the calculator itself.

The positions of Bahrain, Kuwait and Doha were written from memory. A person must check them before the demo is shown.
