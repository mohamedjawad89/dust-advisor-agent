# Contract, version 1

| File | What it is |
|---|---|
| `advisor.schema.json` | JSON Schema for a tool request, a tool result, a rule file and the sample day |
| `tools.json` | The seven read-only tools: what the model is given, and every field a result may carry, with its unit |
| `check.py` | Checks tool calls against both, and against the rules below |
| `fixtures/sample-day.json` | Schedule, reports and the four forecasts |
| `fixtures/expected-scores.json` | Every flight at seven replay times under both rule versions |
| `fixtures/tools/` | Example calls. The seven without `other-` belong to one answer at 11:00 |
| `fixtures/invalid/` | Calls that must be rejected, each with the reason |
| `calculator/risk.py` | The rule, written a second time for checking. Any service must match its results |
| `calculator/build_fixtures.py` | Builds `fixtures/` |
| `worked-example.md` | Two flights scored by hand |

## The snapshot

One answer uses one frozen snapshot: scenario, replay time, forecast issue, rule version, session epoch and request id. The backend makes it when the question starts and sends it with every tool call. The model writes only `arguments`; it never sees or sets the snapshot. The backend therefore removes the snapshot from a result before the model gets it.

Tool calls of one answer run one after another. Evidence ids count up through them. A new answer, or a change of provider, starts again at `e1`.

`check.py` enforces what a schema cannot say. It compares calls with the sample day, so it covers the sample scenario only:

* a result repeats the snapshot of its request, and all calls of one answer share it;
* the pinned forecast is the newest one at the replay time;
* every value has a field of that tool, in its unit, about the flight or airport asked for;
* a result has exactly the fields its call asks for. None is left out, and none is added, not even as missing;
* every value has the airport, the time and the number that the sample day gives for that field;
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

## Points the rule text leaves open, and what is decided

1. **Route dust.** The planned track is a straight line at even speed. Each minute of it takes the dust at that place from the next forecast step. The forecast file keeps the highest value per quarter hour.
2. **Track ahead.** For a flight in the air, only the quarter hours after the replay time count.
3. **Take-off and landing.** A flight is in the air from its departure minute and landed from its arrival minute. A landed flight has no score.
4. **Dust index** has two decimals.
5. **A wrong unit** gives "Not scored" with the reason `unit_mismatch`. Nothing is converted.
6. **Dates.** The sample day is 15 April 2026. All times are Riyadh time, Dubai included. A screen shows "Sample day" and the time, never the date.
7. **"From now"** in the forecast tools means from the replay time to the end of the pinned forecast.
8. **Delay option.** The shortest delay, in quarter hours, after which forecast visibility is 3 km or more at both the new departure and the new arrival. The new arrival must lie inside the forecast.
9. **Alternate and connections** exist for SND 214 only. Other flights answer `no_sample_data` or `no_sample_alternate`.
10. **Visibility at the alternate** is a value about the flight. A sentence may name the alternate airport only with that flight's `alternate` or `alternate_visibility`.

## Limits

The calculator shares no code with a service, but the example tool results are built with it. `check.py` compares scores with the calculator too. So the examples show the form of a result, and `expected-scores.json` is the check on the numbers. `worked-example.md` checks the calculator itself.
