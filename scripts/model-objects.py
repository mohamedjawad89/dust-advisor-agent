#!/usr/bin/env python3
"""Prints the objects that put the models behind the gateway, for `oc apply -f -`. The settings come from the environment:
MAIN_HOST, _PORT, _PATH, _MODEL and _ID, and the same with SECOND_ when there is a second model. No key is among them.
_ID stands for the address. Provider and Secret carry it, so a new address never meets the key of an old one.

Callers use the names dust-main and dust-second. The gateway puts in the provider's own model name and the provider key.
"""
import json, os, sys

NS = "models-as-a-service"
CLIENT = "system:serviceaccount:dust-model:dust-model-client"   # this one account, not its namespace
TOKENS_A_DAY = 7100000   # for each model. The questions of a day can use at most 7,040,000


def make(kind, name, spec, group="maas.opendatahub.io", notes=None):
    meta = {"name": name, "namespace": NS, "labels": {"app.kubernetes.io/managed-by": "dust-install"}}
    if os.environ.get("TRIAL") == "yes":   # only scripts/test/trial/trial.sh sets it, to know its own objects again
        notes = {**(notes or {}), "dust/trial": "yes"}
    return {"apiVersion": group + "/v1alpha1", "kind": kind, "metadata": {**meta, **({"annotations": notes} if notes else {})}, "spec": spec}


def objects(env):
    names = [n for n in ("main", "second") if env.get(n.upper() + "_HOST")]
    if not names or names[0] != "main":
        return []
    out, inference = [], "inference.opendatahub.io"
    for n in names:
        host, port, path, model, at = (env[n.upper() + "_" + k] for k in ("HOST", "PORT", "PATH", "MODEL", "ID"))
        provider = "dust-%s-%s" % (n, at)
        out += [make("ExternalProvider", provider, {"provider": "openai", "endpoint": host, "auth": {"type": "apikey", "secretRef": {"name": "maas-upstream-%s-%s" % (n, at)}}}, inference),
                make("ExternalModel", "dust-" + n, {"externalProviderRefs": [{"ref": {"name": provider}, "targetModel": model, "apiFormat": "openai-chat", "path": path, "weight": 100}]},
                     inference, {"maas.opendatahub.io/port": port}),
                make("MaaSModelRef", "dust-" + n, {"modelRef": {"kind": "ExternalModel", "name": "dust-" + n}})]
    refs = [{"name": "dust-" + n, "namespace": NS} for n in names]
    return out + [make("MaaSAuthPolicy", "dust", {"subjects": {"users": [CLIENT]}, "modelRefs": refs}),
                  make("MaaSSubscription", "dust", {"owner": {"users": [CLIENT]}, "priority": 10,
                                                    "modelRefs": [{**r, "tokenRateLimits": [{"limit": TOKENS_A_DAY, "window": "24h"}]} for r in refs]})]


if __name__ == "__main__":
    json.dump({"apiVersion": "v1", "kind": "List", "items": objects(os.environ)}, sys.stdout)
