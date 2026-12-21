# Sourced. The advisor believes what the pod of the sign-in proxy passes on, and a network policy knows that pod only by its
# namespace and its labels. So nobody but cluster admins, and this installer, may make such a pod, change it, open a shell in
# it or read the Secrets.
OUR_POLICIES="advisor deny-all model-key sign-in tools"
other_policies() {   # prints the network policies in dust-app that are not ours: one more could let somebody in. 1: cannot be read
  local all n
  all="$(oc get networkpolicies.networking.k8s.io -n dust-app -o jsonpath='{range .items[*]}{.metadata.name}{"\n"}{end}' 2>/dev/null)" || return 1
  for n in $all; do case " $OUR_POLICIES " in *" $n "*) ;; *) printf '%s ' "$n";; esac; done
}
who_can() {   # prints who else could get around the policies, one line for each. Asks the cluster, which keeps nothing of it. 1: no clear answer
  # Not asked for: the accounts deployer and builder, which OpenShift puts in every namespace. Only who may use a namespace anyway can use them.
  local questions said want
  questions="$(python3 -c '
import json
def account(ns, name):
    return "system:serviceaccount:%s:%s" % (ns, name), ["system:authenticated", "system:serviceaccounts", "system:serviceaccounts:" + ns]
who = [("anybody-with-a-login", ["system:authenticated", "system:authenticated:oauth"]), ("somebody-in-our-groups", ["system:authenticated", "system:authenticated:oauth", "dust-viewers", "dust-presenters"])]
who += [account("dust-app", n) for n in ("default", "tools", "advisor", "sign-in", "model-key")] + [account("dust-model", "dust-model-client")]
makes = [("", "pods"), ("apps", "deployments"), ("apps", "replicasets"), ("apps", "statefulsets"), ("apps", "daemonsets"), ("", "replicationcontrollers"), ("batch", "jobs"), ("batch", "cronjobs"),
         ("networking.k8s.io", "networkpolicies"), ("", "services"), ("rbac.authorization.k8s.io", "rolebindings")]
may = [(v, g, r, "") for g, r in makes for v in ("create", "patch", "update")] + [("create", "", "pods", s) for s in ("exec", "attach", "portforward")]
may += [("patch", "", "pods", "ephemeralcontainers"), ("delete", "networking.k8s.io", "networkpolicies", ""), ("create", "", "serviceaccounts", "token"), ("get", "", "secrets", "")]
print(json.dumps({"apiVersion": "v1", "kind": "List", "items": [{"apiVersion": "authorization.k8s.io/v1", "kind": "SubjectAccessReview", "spec": {"user": u, "groups": g,
      "resourceAttributes": {"namespace": "dust-app", "verb": v, "group": a, "resource": r, "subresource": s}}} for u, g in who for v, a, r, s in may]}))')" || return 1
  want="$(grep -o '"SubjectAccessReview"' <<<"$questions" | wc -l)"
  said="$(oc create -f - -o jsonpath='{.status.allowed}|{.status.evaluationError}|{.spec.user} may {.spec.resourceAttributes.verb} {.spec.resourceAttributes.resource} {.spec.resourceAttributes.subresource}{"\n"}' <<<"$questions" 2>/dev/null)" || return 1
  [ "$(grep -cE '^(true\|.*|false\|)\|' <<<"$said")" -eq "$want" ] || return 1
  sed -nE 's/^true\|[^|]*\|//p' <<<"$said"
}
