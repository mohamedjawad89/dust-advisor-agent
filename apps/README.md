# The two services

| Service | Port | What it does |
|---|---|---|
| `tools/` | 8081 | Answers the seven tools of `contracts/tools.json`. It has no clock, no session and no model. |
| `advisor/` | 8080 | Holds the one replay clock and calls the tools. The assistant and the sign-in are not built yet. |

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
