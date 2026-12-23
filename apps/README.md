# The two services

| Service | Port | What it does |
|---|---|---|
| `tools/` | 8081 | Answers the nine tools of `contracts/tools.json`. It has no clock, no session and no model. |
| `advisor/` | 8080 | Holds the one replay clock, calls the tools and the model, and checks who may do what |

Both listen on this machine only. In the cluster (`gitops/apps/demo.yaml`) the sign-in proxy has a pod of its own. By network policy only that pod reaches the advisor, over TLS, and only the advisor reaches the tool server.

## Run

    cd apps && mvn package
    java -jar tools/target/quarkus-app/quarkus-run.jar
    DUST_SIGN_IN=off java -jar advisor/target/quarkus-app/quarkus-run.jar     # in a second terminal

`DUST_SIGN_IN=off` makes everybody a presenter. It is for a machine of your own; in a cluster the advisor does not start with it, and not without TLS either.

## Tool server

- `POST /call` takes a `toolRequest` and returns a `toolResult`, both of `contracts/advisor.schema.json`. A body that is not a tool request gets HTTP 400. A wrong flight, airport, argument or snapshot gets a result with status `error` and no values.
- `GET /scenario` gives the schedule, airports, aircraft with their place at the start, forecast issues and rule versions, without any forecast.
- The snapshot in the request decides everything, so two callers cannot get each other's moment. A snapshot must name the newest forecast at its replay time.
- The gust front alert and the dust exposure are sample rules of their own (`rules/gust-front-1.0.json`, `rules/exposure-1.0.json`). The first reads the forecast of the snapshot, the second only reports up to the replay time. A time of day before 15:00 is on the second day.
- The rules are calculated with exact numbers. A missing value or a wrong unit gives "not scored", never a zero. A quarter hour without a forecast row counts as missing too: then there is no lowest or highest value, and no statement that visibility never goes below the sample minimum.
- The data comes from `rules/`, `scenario/`, `contracts/tools.json` and `contracts/fixtures/sample-day.json`. The build packs them; there is no second copy.

## Advisor

| Call | For |
|---|---|
| `GET /api/session` | The live clock, its "as of" line and the scenario |
| `GET /api/view` | All tool results for one moment. `?at=20:00&rule=2.1` fixes the time and rule; the clock stays where it is |
| `POST /api/clock` with `{"session_epoch": n, "time": "20:00"}` | Presenter: move on, by quarter hours, only forward. A time before 15:00 is on the second day |
| `POST /api/reset` with `{"session_epoch": n}` | Presenter: back to 15:00 on the first day with a new epoch |

- An answer takes its snapshot once and sends it with every tool call. A move of the clock does not change it.
- A reset raises the epoch. An answer that was running is refused with HTTP 409 `stale_session`. So is a click made before the reset.
- The clock is in memory: run one copy. A restart starts at 15:00 with a new epoch, taken from the machine's clock in milliseconds. It is higher than the old one unless that clock was set back in between.
- The active rule version is the setting `dust.rule-version` (`DUST_RULE_VERSION`).

## The page

The advisor serves the dispatcher's page at `/`, from `advisor/src/main/resources/META-INF/resources/`: the data portal (map, flights by risk, alerts, visibility, dust exposure) and the assistant, with the look of the concept mockup.

- Every number on it is a tool result from `GET /api/view`. The page only counts, sorts, and draws a plane between its two airports by the time of the schedule. `app.js` has the reading (`Dust.read`), which the tests run on real views.
- It asks only its own origin. The fonts are those of the system, and `map.js` draws a plain grid of latitude and longitude with the airports at their real positions: there is no coastline. A coastline from a source with known terms would replace one function there. The policy header (`Content-Security-Policy` in `application.properties`) allows nothing else.
- Everybody can look at another time with the slider; that fixes the view and leaves the replay alone. "Trial rule v2.1" shows the same moment scored by the stricter trial rule, for comparison (at 21:00 SND 118 turns from medium to high); "Back to the replay", Play and Reset return to the active rule and the live clock. A flight that lands after the newest forecast reads "Not scored yet". The presenter also gets Play, which moves the clock a quarter of an hour every 1.25 seconds, and Reset.
- The replay crosses midnight, so the page names the day with the time ("1 Apr 20:00") and always shows the label of the scenario beside it. The length of the slider and its marks come from the scenario.
- **GF** marks an airport with a gust front alert. It is a sample rule, and a note on the page says that it adds nothing to the warning systems of an airport.
- The exposure bars share one scale, so the white line of the sample dust limit stands at the same place in each. The page says that an aircraft passed the limit, and nothing about its state.
- A flight at medium or high risk lists its three options with the reason for each one that does not apply, as `flight_options` gives them.
- When the sign-in has ended, a request comes back as a redirect or 401, and the page shows a link to `/oauth/sign_in`.
- A value the tools did not give stays unknown: the page says "no forecast" or "no report" with the reason, draws a dashed ring where the dust forecast is missing, and a count over airports without a forecast says how many it leaves out. It never shows a missing value as zero or as "no".
- The page shows a view only if it is still the one wanted when it arrives: an answer to an older choice of time, or from before a reset, is dropped. A view that failed is asked again at the next look at the session (every 3 seconds), and its problem stays on the page until a view arrives.
- Each answer of the assistant keeps its own evidence; clicking an answer or one of its references shows that answer's evidence.
- `scripts/test/page_test.js` runs `app.js` with node in a stand-in for the browser, with answers in the order the test chooses: late, failed, across a reset, with values missing. It needs no network.

## Who may do what

The sign-in proxy passes on the token of the person, in the header `X-Forwarded-Access-Token`. `SignIn` looks at every request on the port, also at one for a path that does not exist:

- Without a token, with two, or with one that the cluster does not take: HTTP 401.
- The advisor asks the cluster whose token it is and who is in the two groups. `dust-viewers` may look and ask, `dust-presenters` may also move the clock and reset. Everybody else gets HTTP 403.
- What the cluster said counts for ten seconds. If the cluster does not answer, the last answer counts for five minutes, then nobody gets in (HTTP 503). So a person who is taken out of a group keeps the way in for up to ten seconds, or up to five minutes while the cluster is silent.
- Everything but looking and asking needs a presenter, however the path is written.
- A request that can change something, and a question, must come from the page itself: its `Origin` must be `https://` and the host that it was sent to.
- The names that the proxy sends (`X-Forwarded-User`, `X-Forwarded-Email`) are not used. The proxy changes them, so two accounts can look the same: it puts `@` and `cluster.local` behind a name without an `@`, and somebody else can have that longer name.
- A token is never logged, traced or kept: the advisor remembers only its SHA-256 digest.

Port 8082 (`dust.inside-port`) is for the scripts of the install, from inside the pod only. `GET /data` says whether data comes from the tool server. `GET /models` makes one short call to each model with the key that the advisor started with and says `ok` or a fixed word for each; `scripts/model-key.sh` asks it before it revokes an old key. The port needs no sign-in, and the proxy sends nothing there.

## The assistant

| Call | For |
|---|---|
| `POST /api/ask` with `{"question": "...", "flight": "SND 214"}` | One question about the present moment. `flight` only when one is selected |
| `GET /api/assistant` | Whether it can be asked, and what the last call to each model showed |

`outcome` says what became of a question:

- `answer`: checked. `text` holds the parts, and each value has its `evidence_id`.
- `withheld`: the check refused the text twice, or no turn was left. No text is given.
- `outside`: the model says that the question is not about the demo. The page shows a fixed sentence.
- `recorded`: no model gave a usable answer, and one from earlier is shown. The page keeps the label "Recorded answer".
- `unavailable`: no model gave a usable answer. `failed` has a fixed word for each.

`calls` holds the tool calls with their results, as in the contract. A reset in the meantime gives HTTP 409, and a tool server that does not answer within 5 seconds gives 503. A whole view has 10 seconds for all its calls together, then it gives the same 503 (`tools_unavailable`) and no part of the view. `GET /data` asks for a view, so it has the same limit.

- Every question stands alone. The first model gets up to 20 seconds, the second up to 28, together 50, with the tools and the check inside. Both share four rounds, eight tool calls and one retry after a refused answer.
- The first model is asked again at the next question, also when it was not ready: then it can recover by itself.
- A request to a model is never repeated and no redirect is followed. Certificates are always checked.
- `ADVISOR_ENDPOINT`, `ADVISOR_KEY`, `ADVISOR_MODEL` and `ADVISOR_MODEL_LABEL` (the name on the screen) set the model, `ADVISOR_FALLBACK_*` a second one, and `ADVISOR_CA_FILE` the authorities to trust.
- It has only talked to the fake provider in `scripts/test/model-kit/`, never to a real model.
- A request of more than 24,000 characters is not sent. That stands for 8,000 tokens and is an estimate, not a count: the tokens are counted at the gateway.

**Limits.** Each person: one question at a time, five a minute. All together: three at a time, 200 in 24 hours. Then the answer is HTTP 429 with `one_at_a_time`, `too_fast`, `busy` or `day_limit`. Every question that was let in counts, also one that is not about the demo. A restart starts the count again; the gateway keeps its own.

**Recorded answers** are in `advisor/src/main/resources/recorded-answers.json`. There is none yet, because no real model has been asked. An entry holds `question`, `scenario_version`, `replay_time`, `rule_version`, `model`, `model_in_reply`, `calls` (tool and arguments, in order) and `text` with the references of the model. It is shown only when the first four are the same as now, and with a selected flight only when the question names every flight and aircraft that its tools look at. Its tools are called again and its text is checked again, so it never brings a value of its own. That must fit into what is left of the 30 seconds. `ADVISOR_RECORDED_FILE` names another file.

**Trace.** One line of JSON in the log for each question that the limits let in, from the logger `dust.trace`. A model can repeat the question, or a name in it, wherever it writes, so only a fixed list gets in: the request id and snapshot, our names of the models and tools, the sample flights, airports and aircraft of a tool call, the ids of the evidence, fixed words for each result and check, times, and what came out. It holds no key, no name of a person, no question, no other argument, and no text of a model or its provider.

**Trace store.** With `DUST_TRACE_URL` set to the address of MLflow, each trace also goes there, as one OpenTelemetry span over HTTP (`POST <url>/v1/traces`, JSON, header `x-mlflow-experiment-id` from `DUST_TRACE_EXPERIMENT`, default `0`), with a bearer token read from `DUST_TRACE_TOKEN_FILE` if set. The span holds the trace line as it is, so the list above still decides what is in it. A question only puts its trace into a queue of 200 and never waits: a full queue drops the new trace, and a slow (5 seconds), stopped or refusing MLflow loses it; both are counted and logged. Without `DUST_TRACE_URL` traces go to the log only. Not yet run against the MLflow of OpenShift AI, and the network policy of the advisor does not let it reach MLflow yet: its address is known only on a cluster.

## The check of an answer

`AnswerCheck` reads the text of the model before anybody sees it. The model writes `{{e12}}` where a value belongs, and the backend puts in the value, its rounding and its unit. The text is refused when it

- holds a digit, a number word, a unit or a sign of arithmetic of its own. Flight and aircraft names of the sample and list marks may stay
- cites nothing, something unknown or a missing value
- uses a value about another flight, airport or aircraft than the sentence is about. The dust of an aircraft may be told of the flight it flies; a flight named with an aircraft that does not fly it is refused. A sentence that names none is about the only one named before. With several flights in one sentence, a value belongs to the last one named before it. One value or level for two flights at once is refused
- says "below" or "not below the sample minimum" where no tool result says so for that value, or compares in any other way
- says "over" or "not over the sample limit" where no tool result says so for that aircraft, or speaks of an alert, or of none, where the alert of that airport says something else
- speaks of wind shear, of inspections, checks or maintenance, or of an aircraft as airworthy, unairworthy or grounded
- gives a level that the flight does not have, or may deny one: a "not" or "no" anywhere before a level in the sentence is enough. Low, medium and high, the words of the page, count as green, amber and red unless they describe a forecast, as in "low visibility"
- says that a delay, the alternate or holding is available, not available, not needed or the only option where `flight_options` says something else for that flight, or was not asked. Advice such as should, must or recommend, and an order such as "divert now", is refused anywhere in an answer that speaks of options, because no tool gives any. Each flight needs a claim of its own
- calls a flight safe or cleared.

Before that, every tool result is checked against `contracts/advisor.schema.json`: its form, its snapshot, and for each value the source with its forecast time and rule version. A result that fails is refused with HTTP 502, for the screen as well.

It is stricter than needed, so good sentences are refused too. And it works on words, not on meaning: a wrong explanation with the right values passes, and so does a comparison in words it does not know. It reads plain English only.
