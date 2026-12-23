# Dust advisor

A demo: an assistant for airline dispatchers that shows its evidence. A sample dust storm reaches Riyadh in the evening, a written rule scores takeoffs and landings, and the dispatcher asks why a flight is red.

Sample storm modelled on Riyadh, 1 April 2015. Timing and path only; all values invented. The airline (Sandline Air), aircraft, flights, reports and forecasts are invented too. Only airport names, codes and positions are real. It is not a safety system and not for real flight decisions.

What exists so far:

| Folder | What it holds |
|---|---|
| `rules/` | The risk rule, versions 2.0 and 2.1, and the sample rules for the gust front alert and for dust exposure |
| `contracts/` | The snapshot, tool and evidence contract, with examples and a calculator |
| `scenario/` | The sample manual. The sample storm itself is in `contracts/fixtures/` |
| `apps/tools/` | The tool server: nine read-only tools that apply the rules |
| `apps/advisor/` | The advisor service: the replay clock, the view of one moment, the assistant with the check of its answers, its limits, and who may do what, and its page: the dashboard and the assistant |
| `install.sh`, `gitops/`, `scripts/` | The installer for OpenShift. So far: operators, the dashboard, model registry and MLflow parts of OpenShift AI, the images of the two services, the services themselves behind an OpenShift sign-in, the two groups of people, a guide behind an OpenShift sign-in, and OpenShift AI's model gateway with what that needs (Connectivity Link, a database, monitoring of user workloads). It puts up to two models behind that gateway and makes the gateway key, which works for 30 days. **Not run on a cluster yet** |
| `showroom/` | The guide for the presenter: before the demo, the 16 minutes step by step, five slides, and what to say. Not run on a cluster yet |
| `scripts/test/` | Offline tests |
| `scripts/test/model-kit/` | A fake model provider with eighteen cases, for work without an account |

Start with `contracts/README.md`. Test with `scripts/test/contracts-test.sh` and `scripts/test/model-kit-test.sh` (Python 3.9 or later and openssl, no network). `scripts/test/apps-test.sh` builds and tests the two services (Java 21 and Maven; the first build downloads libraries). `apps/README.md` says how they work.
`scripts/test/install-test.sh` checks the installer without a cluster (Python with PyYAML, helm). `scripts/test/trial-test.sh` checks the made-up model service that a trial of the model gateway on a cluster uses (`scripts/test/trial/`); that trial has not been run. `scripts/test/script-references-test.sh` checks that every script that is called or named exists. `scripts/registry-record.py` writes the record of the model in the model registry (model, version, the provider's host name); `scripts/test/registry_record_test.py` tests it against a fake registry. It is not part of the install yet.

Before the cluster, with the key of the model service: fill in `PROVIDER_ENDPOINT`, `PROVIDER_KEY` and `PROVIDER_MODEL` (and, for a second model, the three `PROVIDER_FALLBACK_` settings) in `install.env`, then run `scripts/model-check.sh`. It asks each model whether it is offered, for one tool call and for one answer, at most six requests per model (four when the model does it by itself), and prints only the ids of the models on offer, the names of our own tools and fields, fixed words, HTTP statuses, token counts and seconds: no key, no address, no reply text. If the model does not call the tool, or calls it with wrong arguments, two requests look closer, and one or two more ask for the answer after a call that worked. Those lines are observations that narrow the cause and do not prove it; the top of `scripts/model_check.py` says what each word means. `scripts/test/model-check-test.sh` tests it against the model kit.

Before every push: `scripts/test/public-test.py`. It looks through all files and the whole history for keys, tokens, addresses and local paths, and for commits by anybody but the expected author.

Rights on the cluster: the installer's own account is cluster admin while its steps run, and is meant to lose that at the end. If the last step does not take it away, a CronJob in the cluster does: it looks every five minutes and removes the right when the work is over or the right is older than four hours. It can only do that while the cluster runs it and lets it read. To check: `oc get clusterrolebinding | grep dust-installer-`. The controller of OpenShift GitOps (Argo CD) becomes cluster admin and stays it. Use a cluster of your own for this demo.

Before every demo: `scripts/status.sh` says what works, what does not and what to do. `scripts/status.sh --call` also calls every model once, which costs a few tokens.

New gateway key, for example before a demo: `./install.sh --step model-key`. It makes a key, tests it with one short call, switches to it, and only then revokes the old one. The next run finishes one that was cut short. The advisor restarts and must call a model with the new key itself. As long as it cannot, the old key is not revoked and the step says so. Small Jobs do this with rights on the three Secrets of the key; none of them is cluster admin.

Licence: Apache 2.0, see `LICENSE`. `NOTICES` lists copied code.
