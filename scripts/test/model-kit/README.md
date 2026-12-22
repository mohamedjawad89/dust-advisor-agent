# Offline model kit

A fake model provider, for building and testing the assistant without an account or a network. It speaks OpenAI-style chat completions over HTTPS, without streaming, on 127.0.0.1. The keys are synthetic. Keys and certificate are made for one run and removed afterwards.

**The exchanges are written by hand, not recorded.** They show the form of a conversation and its failures. They say nothing about how a real Granite model or provider behaves; only the live test can. When a real provider is chosen, compare its error bodies, tool call format and headers with these files.

| Case | What happens | Expected |
|---|---|---|
| `normal` | Two tool calls, then an answer | Answer from the first provider |
| `alternate` | A question about the alternate: options, gust front alert and dust exposure in one round | Answer from the first provider |
| `timeout` | The first provider never answers | Answer from the second |
| `rate-limited` | 429 with `Retry-After` | Second, with no repeat on the first |
| `slow-body` | 200 at once, then the text takes a minute to arrive | Second, when the limit is over |
| `bad-key` | 401, with the key repeated in the error text | Second; first marked not ready; key not passed on |
| `forbidden` | 403 | Second; first marked not ready |
| `redirect` | 307 to another origin (same address, another port) | Second; first marked not ready; the other origin gets no request; the log names the status, not the new address |
| `unknown-model` | 404, the model name is not offered | Second; first marked not ready. A 400 that says so counts the same |
| `malformed-reply` | 200, with a tool call that names no function (an empty name counts too) | Second, with no correction round: there is no call to correct. First stays ready |
| `invalid-tool-call` | An argument the tool does not have, then a correct call | First provider, after one correction |
| `invalid-tool-call-twice` | Broken JSON, then an unknown tool | Second provider, starting again |
| `rejected-answer` | The first answer types a number instead of a reference, the second is right | First provider, after one retry with the reason |
| `both-down` | 503, and a closed port | Assistant unavailable |
| `shared-key-refused` | One address and one key; the key is refused for both models | Unavailable; both marked not ready |
| `model-key-refused` | One address and one key; only the first model is refused, with the key of the service behind the gateway in the error text. The second model replies under another name | Second; first marked not ready; that key not passed on; the other name is not an error |
| `no-second-model` | 503, and no second model is set | Unavailable, the same as when both fail |
| `fails-in-last-round` | Three rounds of tool calls, then 503 in the fourth | Unavailable: no round is left, so the second model is not asked |

"First" and "second" are the two models. In the last four cases they share one address and one key, as behind a gateway, and are told apart only by the model name in the request. `--shared` plays any other case that way, except `both-down`, which needs two addresses.

## Use it

```
scripts/test/model-kit/run_case.py                       # every case, limits shortened ten times
scripts/test/model-kit/run_case.py --in-memory           # no port, simulated clock, the real limits
scripts/test/model-kit/run_case.py timeout --full-time   # the real limits in real time
scripts/test/model-kit/run_case.py --shared              # one address and one key for both models
scripts/test/model-kit/fake_endpoint.py normal           # serve a case for the application, also with --shared
scripts/test/model-kit-test.sh                           # the tests
scripts/test/model-kit-test.sh InMemory Deadline         # only tests that need no port and no openssl
```

`fake_endpoint.py` prints the path of a private file with the application's settings, not the install.env names (`ADVISOR_*` and `ADVISOR_FALLBACK_*`; there are none for a second model when the case has none), and the path of the certificate the application must trust. A case plays once; start it again for the next run. On Ctrl-C it prints the requests it saw: which provider, which key by name, the status, and why a request was refused.

## What it refuses

A request the case does not expect gets a 400 with the reason, and the case fails. Each provider checks:

- the path, the model from the settings, no streaming, and exactly the tools of `contracts/tools.json`: names, descriptions word for word, and arguments. Only `strict` may be added
- the question, word for word, as the first message after any system messages. Extra context belongs in a system message, which must not repeat the question. It may hold only values the backend has checked, and the kit cannot see whether it did
- at the first request, the question alone. The second provider starts again and gets nothing from the first. Earlier questions are not sent: every question stands alone
- after that, the conversation so far: the same call ids, names and arguments, and one tool message for each
- after an answer the check rejected: that answer as an assistant message, then one user message with the reason
- for a valid call, a JSON object whose `evidence` holds the values of that call, numbered from e1 in the order of the calls
- for a call round with an invalid call, a JSON object with an `error` for every call, and no evidence
- no key anywhere in the request, and no field of the snapshot: not in a system message, a tool message or a field of its own, also not nested or as JSON text. Two exceptions: the rule version in the `source` of a value in `evidence`, where the contract has it, and an error that gives the bare name of an argument it refuses, without a value. The kit finds the names of the fields, and the sample scenario id, request id and full times. In a tool result, full times are allowed, because results hold them. A JSON object that gives a name twice is refused. It cannot recognise "20:00" or "version 2.0" in a sentence

A refused request does not use up the reply, so a correct one can follow.

## Limits and output

The question has one deadline of 30 seconds, and the check of the answer is inside it. The first provider gets up to 18 of them and the second up to 10, for all their requests together and to the last byte. Four model rounds and eight tool calls are shared by both providers. The retry after a rejected answer is one of the four. Calls that would go over eight are not run.

The kit checks every request to a model, also one that it answers with 401, and that the first model is done before the second one is asked.

Nothing here prints a key, an address of a redirect or text from a provider. If a key still appears in the output of the tests, `model-kit-test.sh` withholds that output and fails. Only the 401 replies of `bad-key`, `shared-key-refused` and `model-key-refused` repeat a key, inside the connection.

`run_case.py` holds a small test client that follows the failure rules. It is not the application, and its check of an answer is a small part of the real one. There is one retry per question, whichever provider answers. An answer rejected again, or with no round or time left, is withheld: the tool results stay, and the second provider is not asked. When the retry request itself fails, the usual provider rules apply. With `--in-memory` it hands the same requests to the same provider code without a port. The tool results come from `contracts/fixtures/tools`.
