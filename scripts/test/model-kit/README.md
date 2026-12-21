# Offline model kit

A fake model provider, for building and testing the assistant without an account or a network. It speaks OpenAI-style chat completions over HTTPS, without streaming, on 127.0.0.1. The keys are synthetic. The certificate is made for one run and removed afterwards.

**The exchanges are written by hand, not recorded.** They show the form of a conversation and its failures. They say nothing about how a real Granite model or provider behaves; only the live test can. When a real provider is chosen, compare its error bodies, tool call format and headers with these files.

| Case | What happens | Expected |
|---|---|---|
| `normal` | Two tool calls, then an answer | Answer from the first provider |
| `timeout` | The first provider never answers | Answer from the second |
| `rate-limited` | 429 with `Retry-After` | Second, with no repeat on the first |
| `bad-key` | 401, with the key repeated in the error text | Second; first marked not ready; key not passed on |
| `redirect` | 307 to another host | Second; the other host gets no request |
| `invalid-tool-call` | An argument the tool does not have, then a correct call | First provider, after one correction |
| `invalid-tool-call-twice` | Broken JSON, then an unknown tool | Second provider, starting again |
| `both-down` | 503, and a closed port | Assistant unavailable |

## Use it

```
scripts/test/model-kit/run_case.py                       # every case, limits shortened ten times
scripts/test/model-kit/run_case.py timeout --full-time   # the real 18 and 10 seconds
scripts/test/model-kit/fake_endpoint.py normal           # serve a case for the application
scripts/test/model-kit-test.sh                           # the tests
```

`fake_endpoint.py` prints the settings under their `install.env` names, and the certificate the application must trust. A case plays once; start it again for the next run. On Ctrl-C it prints the requests it saw: which provider, which key by name, and the status.

A request the case does not expect gets a 400 with the reason: streaming, a missing tool list, a tool call without its tool message, or any part of the snapshot, which the model must not see.

`run_case.py` holds a small test client that follows the failure rules. It is not the application. The tool results come from `contracts/fixtures/tools`.
