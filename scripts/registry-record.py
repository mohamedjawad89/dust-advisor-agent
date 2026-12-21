#!/usr/bin/env python3
"""Records the model behind the assistant in the model registry: one registered model, one version, and the host name of
the model service on that version. No key and no address beyond the host name. Safe to repeat: a second run changes nothing,
and a new host name replaces the old one.

Usage: registry-record.py REGISTRY_URL TOKEN_FILE MODEL VERSION PROVIDER_HOST [CA_FILE]
  REGISTRY_URL  the REST address of the registry, ending in /api/model_registry/v1alpha3 (https, or http on 127.0.0.1 for tests)
  TOKEN_FILE    a file with the bearer token of an account that may use the registry
  PROVIDER_HOST a host name only, set at install time, never in Git

It prints fixed sentences only: never the token, and never what the registry answers.
Written from the Kubeflow Model Registry REST API v1alpha3; not yet run against the registry of OpenShift AI."""
import json, re, ssl, sys, urllib.error, urllib.parse, urllib.request

DESCRIPTION = "The model behind the assistant of the dust advisor demo. A record only: it does not control what is deployed."
HOST = re.compile(r"^(?=.{1,253}$)([A-Za-z0-9]([A-Za-z0-9-]{0,61}[A-Za-z0-9])?)(\.[A-Za-z0-9]([A-Za-z0-9-]{0,61}[A-Za-z0-9])?)*$")
NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/-]{0,127}$")
ID = re.compile(r"^[A-Za-z0-9_-]{1,64}$")   # what an id from the registry may be before it goes into a path or a query
UNKNOWN = "the registry answered in an unknown form"


class Failed(Exception):
    pass


def main(argv):
    if len(argv) not in (6, 7):
        print(__doc__.split("\n\n")[1], file=sys.stderr)
        return 2
    url, token_file, model, version, host = argv[1:6]
    ca = argv[6] if len(argv) == 7 else None
    parts = urllib.parse.urlsplit(url)
    if not (parts.scheme == "https" or (parts.scheme == "http" and parts.hostname == "127.0.0.1")) or not parts.path.endswith("/api/model_registry/v1alpha3"):
        print("the registry address must be https and end in /api/model_registry/v1alpha3", file=sys.stderr)
        return 2
    if not HOST.match(host):
        print("the provider host must be a host name only, without scheme, port or path", file=sys.stderr)
        return 2
    if not NAME.match(model) or not NAME.match(version):
        print("the model name or version has characters that are not allowed", file=sys.stderr)
        return 2
    try:
        with open(token_file) as f:
            bearer = f.read().strip()
    except OSError:
        print("the token file cannot be read", file=sys.stderr)
        return 1
    context = ssl.create_default_context(cafile=ca) if parts.scheme == "https" else None
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), urllib.request.HTTPSHandler(context=context), NoRedirect())

    def call(op, path, body=None, missing_ok=False):
        """op is a fixed name such as "GET /model_version": the only thing an error says about the call."""
        method = op.split(" ")[0]
        request = urllib.request.Request(url + path, method=method, data=None if body is None else json.dumps(body).encode(),
                                         headers={"Authorization": "Bearer " + bearer, "Accept": "application/json", "Content-Type": "application/json"})
        try:
            with opener.open(request, timeout=20) as r:
                return json.load(r)
        except urllib.error.HTTPError as e:
            if missing_ok and e.code == 404:
                return None
            raise Failed("the registry answered %d to %s" % (e.code, op))
        except (urllib.error.URLError, OSError, ValueError):
            raise Failed("the registry cannot be reached or did not answer with JSON")

    q = urllib.parse.quote

    def ident(value):
        value = str(value)
        if not ID.match(value):
            raise Failed(UNKNOWN)
        return value

    want = {"provider_host": {"metadataType": "MetadataStringValue", "string_value": host}}
    try:
        registered = call("GET /registered_model", "/registered_model?name=" + q(model, safe=""), missing_ok=True)
        if registered is None:
            registered = call("POST /registered_models", "/registered_models", {"name": model, "description": DESCRIPTION})
            print("registered model %s: made" % model)
        else:
            print("registered model %s: already there" % model)
        rid = ident(registered["id"])
        found = call("GET /model_version", "/model_version?name=%s&parentResourceId=%s" % (q(version, safe=""), rid), missing_ok=True)
        if found is None:
            call("POST /model_versions", "/model_versions", {"name": version, "registeredModelId": rid, "customProperties": want})
            print("version %s: made, with the provider host" % version)
        elif (found.get("customProperties") or {}).get("provider_host", {}).get("string_value") != host:
            properties = dict(found.get("customProperties") or {}, **want)
            call("PATCH /model_versions", "/model_versions/" + ident(found["id"]), {"customProperties": properties})
            print("version %s: provider host changed" % version)
        else:
            print("version %s: already there, nothing changed" % version)
    except (Failed, KeyError, TypeError, AttributeError) as e:
        print("the record is not complete: %s" % (e if isinstance(e, Failed) else UNKNOWN), file=sys.stderr)
        return 1
    return 0


class NoRedirect(urllib.request.HTTPRedirectHandler):
    """A redirect would carry the token elsewhere: it is an error."""

    def redirect_request(self, *a, **k):
        return None


if __name__ == "__main__":
    sys.exit(main(sys.argv))
