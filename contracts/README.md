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

One answer uses one frozen snapshot: scenario, replay time, forecast issue, rule version, session epoch and request id. The backend makes it when the question starts and sends it with every tool call. The model writes only `arguments`; it never sees or sets the snapshot.

`check.py` enforces what a schema cannot say:

* a result repeats the snapshot of its request, and all calls of one answer share it;
* no forecast issued, and no report made, after the replay time;
* every value has a field of that tool, in its unit, about the flight or airport asked for;
* forecast and rule values come from the pinned issue and version;
* evidence ids count up from `first_evidence_id` and are never used twice in one answer;
* an option names only evidence in its own result.

A stale `session_epoch` can only be seen by a running service. Its error code is `stale_session`.

## Evidence

Each value has an id, a subject, a field, a unit, a valid time and a source. A missing value is `null` with a `missing_reason`, never zero. In its text the model writes `{{e12}}` where a value belongs. `decimals` in `tools.json` says how the backend prints it; times print as HH:MM.

Comparisons such as "below the sample minimum" are fields of their own, so the model does not have to compare. When a printed score sits on a threshold, `level` decides, because it comes from the unrounded score.

## Points the rule text leaves open, and what is used here

1. **Route dust.** The planned track is a straight line at even speed. Each minute of it takes the dust at that place from the next forecast step. The forecast file keeps the highest value per quarter hour.
2. **Track ahead.** For a flight in the air, only the quarter hours after the replay time count.
3. **Take-off and landing.** A flight is in the air from its departure minute and landed from its arrival minute. A landed flight has no score.
4. **Dust index** has two decimals.
5. **A wrong unit** gives "Not scored" with the reason `unit_mismatch`. Nothing is converted.
6. **Dates.** The sample day is 15 April 2026. All times are Riyadh time, Dubai included.
7. **"From now"** in the forecast tools means from the replay time to the end of the pinned forecast.
8. **Delay option.** It looks at visibility at the arrival airport only: the first step at or above 3 km, from the arrival step on.
9. **Alternate and connections** exist for SND 214 only. Other flights answer `no_sample_data` or `no_sample_alternate`.
10. **Visibility at the alternate** is a value about the flight, because a sentence about a flight may only use evidence about that flight or its own two airports.

## Limits

The calculator shares no code with a service, but the example tool results are built with it. So the examples show the form of a result, and `expected-scores.json` is the check on the numbers. `worked-example.md` checks the calculator itself.
