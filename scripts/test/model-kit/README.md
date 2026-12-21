# Offline model kit

A fake model provider, for building and testing the assistant without an account or a network. It speaks OpenAI-style chat completions over HTTPS, without streaming, on 127.0.0.1. The keys are synthetic. Keys and certificate are made for one run and removed afterwards.

**The exchanges are written by hand, not recorded.** They show the form of a conversation and its failures. They say nothing about how a real Granite model or provider behaves; only the live test can. When a real provider is chosen, compare its error bodies, tool call format and headers with these files.

| Case | What happens | Expected |
|---|---|---|
| `normal` | Two tool calls, then an answer | Answer from the first provider |
| `timeout` | The first provider never answers | Answer from the second |
| `rate-limited` | 429 with `Retry-After` | Second, with no repeat on the first |
| `slow-body` | 200 at once, then the text takes a minute to arrive | Second, when the limit is over |
| `bad-key` | 401, with the key repeated in the error text | Second; first marked not ready; key not passed on |
| `forbidden` | 403 | Second; first marked not ready |
| `redirect` | 307 to another origin (same address, another port) | Second; first marked not ready; the other origin gets no request; the log names the status, not the new address |
| `malformed-reply` | 200, with a tool call that names no function | Second, with no correction round: there is no call to correct |
| `invalid-tool-call` | An argument the tool does not have, then a correct call | First provider, after one correction |
| `invalid-tool-call-twice` | Broken JSON, then an unknown tool | Second provider, starting again |
| `both-down` | 503, and a closed port | Assistant unavailable |

## Use it

```
scripts/test/model-kit/run_case.py                       # every case, limits shortened ten times
scripts/test/model-kit/run_case.py --in-memory           # no port, simulated clock, the real limits
scripts/test/model-kit/run_case.py timeout --full-time   # the real limits in real time
scripts/test/model-kit/fake_endpoint.py normal           # serve a case for the application
scripts/test/model-kit-test.sh                           # the tests
scripts/test/model-kit-test.sh InMemory Deadline         # only tests that need no port and no openssl
```

`fake_endpoint.py` prints the path of a private file with the settings under their `install.env` names, and the path of the certificate the application must trust. A case plays once; start it again for the next run. On Ctrl-C it prints the requests it saw: which provider, which key by name, the status, and why a request was refused.

## What it refuses

A request the case does not expect gets a 400 with the reason, and the case fails. Each provider checks:

- the path, the model from the settings, no streaming, and exactly the tools of `contracts/tools.json` with their arguments
- the question, word for word, as the first message after any system messages. Extra context belongs in a system message
- at the first request, the question alone. The second provider starts again and gets nothing from the first
- after that, the conversation so far: the same call ids, names and arguments, and one tool message for each
- for a valid call, a JSON object whose `evidence` holds the values of that call, numbered from e1 in the order of the calls
- for a call round with an invalid call, a JSON object with an `error` for every call, and no evidence
- no part of the snapshot and no key anywhere in the request

A refused request does not use up the reply, so a correct one can follow.

## Limits and output

The question has one deadline of 30 seconds, and the check of the answer is inside it. The first provider gets up to 18 of them and the second up to 10, for all their requests together and to the last byte. Four model rounds and eight tool calls are shared by both providers. Calls that would go over eight are not run.

Nothing here prints a key, an address of a redirect or text from a provider. If a key still appears in the output of the tests, `model-kit-test.sh` withholds that output and fails. Only the 401 reply of `bad-key` repeats the key, inside the connection.

`run_case.py` holds a small test client that follows the failure rules. It is not the application. With `--in-memory` it hands the same requests to the same provider code without a port. The tool results come from `contracts/fixtures/tools`.
