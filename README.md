# Dust advisor

A demo: an assistant for airline dispatchers that shows its evidence. A sample dust storm drifts over Riyadh, a written rule scores the flights, and the dispatcher asks why a flight is red.

Everything is invented sample data: the airline (Sandline Air), flights, storm, reports and forecasts. Only airport names, codes and positions are real. It is not a safety system and not for real flight decisions.

What exists so far:

| Folder | What it holds |
|---|---|
| `rules/` | The risk rule, versions 1.0 and 1.1 |
| `contracts/` | The snapshot, tool and evidence contract, with examples and a calculator |
| `scenario/` | The sample manual. The sample day itself is in `contracts/fixtures/` |
| `apps/tools/` | The tool server: seven read-only tools that apply the rule |
| `apps/advisor/` | The advisor service. So far: the replay clock, the frozen snapshot and the view of one moment |
| `install.sh`, `gitops/`, `scripts/` | The installer for OpenShift. So far: operators, the dashboard, model registry and MLflow parts of OpenShift AI, and its model gateway with what that needs (Connectivity Link, a database, monitoring of user workloads). The models and the gateway key are not there yet. **Not run on a cluster yet** |
| `scripts/test/` | Offline tests |
| `scripts/test/model-kit/` | A fake model provider with seventeen cases, for work without an account |

Start with `contracts/README.md`. Test with `scripts/test/contracts-test.sh` and `scripts/test/model-kit-test.sh` (Python 3.9 or later and openssl, no network). `scripts/test/apps-test.sh` builds and tests the two services (Java 21 and Maven; the first build downloads libraries). `apps/README.md` says how they work.
`scripts/test/install-test.sh` checks the installer without a cluster (Python with PyYAML, helm).

Rights on the cluster: the installer's own account is cluster admin while its steps run, and is meant to lose that at the end. If the last step does not take it away, a CronJob in the cluster does: it looks every five minutes and removes the right when the work is over or the right is older than four hours. It can only do that while the cluster runs it and lets it read. To check: `oc get clusterrolebinding | grep dust-installer-`. The controller of OpenShift GitOps (Argo CD) becomes cluster admin and stays it. Use a cluster of your own for this demo.

Licence: Apache 2.0, see `LICENSE`. `NOTICES` lists copied code.
