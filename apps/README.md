# The two services

| Service | Port | What it does |
|---|---|---|
| `tools/` | 8081 | Answers the seven tools of `contracts/tools.json`. It has no clock, no session and no model. |
| `advisor/` | 8080 | Holds the one replay clock and calls the tools. The sign-in is not built yet. |

Both listen on this machine only. The advisor has no sign-in yet, so do not open it to others. In the cluster (`gitops/apps/demo.yaml`) the tool server listens to the advisor alone, by network policy, and the advisor to its own pod alone.

## Run

    cd apps && mvn package
    java -jar tools/target/quarkus-app/quarkus-run.jar
    java -jar advisor/target/quarkus-app/quarkus-run.jar     # in a second terminal

## Tool server

- `POST /call` takes a `toolRequest` and returns a `toolResult`, both of `contracts/advisor.schema.json`. A body that is not a tool request gets HTTP 400. A wrong flight, airport, argument or snapshot gets a result with status `error` and no values.
- `GET /scenario` gives the schedule, airports, forecast issues and rule versions, without any forecast.
- The snapshot in the request decides everything, so two callers cannot get each other's moment. A snapshot must name the newest forecast at its replay time.
- The rule is calculated with exact fractions. A missing value or a wrong unit gives "not scored", never a zero. A quarter hour without a forecast row counts as missing too: then there is no lowest or highest value, and no statement that visibility never goes below the sample minimum.
- The data comes from `rules/`, `scenario/`, `contracts/tools.json` and `contracts/fixtures/sample-day.json`. The build packs them; there is no second copy.

## Advisor

| Call | For |
|---|---|
| `GET /api/session` | The live clock, its "as of" line and the scenario |
| `GET /api/view` | All tool results for one moment. `?at=11:00&rule=1.1` fixes the time and rule; the clock stays where it is |
| `POST /api/clock` with `{"session_epoch": n, "time": "11:00"}` | Presenter: move on, by quarter hours, only forward |
| `POST /api/reset` with `{"session_epoch": n}` | Presenter: back to 06:00 with a new epoch |

- An answer takes its snapshot once and sends it with every tool call. A move of the clock does not change it.
- A reset raises the epoch. An answer that was running is refused with HTTP 409 `stale_session`. So is a click made before the reset.
- The clock is in memory: run one copy. A restart starts at 06:00 with a new epoch, taken from the machine's clock in milliseconds. It is higher than the old one unless that clock was set back in between.
- The active rule version is the setting `dust.rule-version` (`DUST_RULE_VERSION`).

## The assistant

| Call | For |
|---|---|
| `POST /api/ask` with `{"question": "...", "flight": "SND 214"}` | One question about the present moment. `flight` only when one is selected |
| `GET /api/assistant` | Whether it can be asked, and what the last call to each model showed |

`outcome` says what became of a question:

- `answer`: checked. `text` holds the parts, and each value has its `evidence_id`.
- `withheld`: the check refused the text twice, or no turn was left. No text is given.
- `outside`: the model says that the question is not about the demo. The page shows a fixed sentence.
- `unavailable`: no model gave a usable answer. `failed` has a fixed word for each.

`calls` holds the tool calls with their results, as in the contract. A reset in the meantime gives HTTP 409, and a tool server that does not answer gives 503.

- Every question stands alone. The first model gets up to 18 seconds, the second up to 10, together 30, with the tools and the check inside. Both share four rounds, eight tool calls and one retry after a refused answer.
- The first model is asked again at the next question, also when it was not ready: then it can recover by itself.
- A request to a model is never repeated and no redirect is followed. Certificates are always checked.
- `ADVISOR_ENDPOINT`, `ADVISOR_KEY`, `ADVISOR_MODEL` and `ADVISOR_MODEL_LABEL` (the name on the screen) set the model, `ADVISOR_FALLBACK_*` a second one, and `ADVISOR_CA_FILE` the authorities to trust.
- It has only talked to the fake provider in `scripts/test/model-kit/`, never to a real model.
- Not there yet: limits for each user, recorded answers, the sign-in.

## The check of an answer

`AnswerCheck` reads the text of the model before anybody sees it. The model writes `{{e12}}` where a value belongs, and the backend puts in the value, its rounding and its unit. The text is refused when it

- holds a digit, a number word, a unit or a sign of arithmetic of its own. Flight names of the schedule and list marks may stay
- cites nothing, something unknown or a missing value
- uses a value about another flight or airport than the sentence is about. A sentence that names none is about the only one named before. With several flights in one sentence, a value belongs to the last one named before it. One value or level for two flights at once is refused
- says "below" or "not below the sample minimum" where no tool result says so for that value, or compares in any other way
- gives a level that the flight does not have, or calls a flight safe or cleared.

Before that, every tool result is checked against `contracts/advisor.schema.json`: its form, its snapshot, and for each value the source with its forecast time and rule version. A result that fails is refused with HTTP 502, for the screen as well.

It is stricter than needed, so good sentences are refused too. And it works on words, not on meaning: a wrong explanation with the right values passes, and so does a comparison in words it does not know. It reads plain English only.
