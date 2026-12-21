# Sourced. The advisor gets the tokens of people from the pod of the sign-in proxy, and a network policy knows that pod only
# by its namespace and its labels. So nobody but cluster admins, the cluster and this installer may make such a pod, change it,
# open a shell in it, send its traffic elsewhere or read the Secrets.
OUR_POLICIES="advisor deny-all model-key sign-in tools"
other_policies() {   # prints the network policies in dust-app that are not ours: one more could let somebody in. 1: cannot be read
  local all n
  all="$(oc get networkpolicies.networking.k8s.io -n dust-app -o jsonpath='{range .items[*]}{.metadata.name}{"\n"}{end}' 2>/dev/null)" || return 1
  for n in $all; do case " $OUR_POLICIES " in *" $n "*) ;; *) printf '%s ' "$n";; esac; done
}
THERE="pods,deployments.apps,replicasets.apps,statefulsets.apps,daemonsets.apps,replicationcontrollers,jobs.batch,cronjobs.batch,services,endpoints,endpointslices.discovery.k8s.io,routes.route.openshift.io,networkpolicies.networking.k8s.io,configmaps,secrets,serviceaccounts,roles.rbac.authorization.k8s.io,rolebindings.rbac.authorization.k8s.io"
MAYBE="deploymentconfigs.apps.openshift.io buildconfigs.build.openshift.io builds.build.openshift.io"   # only where the cluster has them
who_can() {   # stdin: the objects this step makes (YAML). Prints who else could get around the policies, one line for each.
  # The cluster lists everybody who holds each right, however it was given; scripts/rights.py says who of them is trusted.
  # The cluster keeps nothing of the questions. 1: no clear answer
  local kinds known k there admins me questions said
  known="$(oc api-resources -o name)" && [ -n "$known" ] || return 1
  kinds="$THERE"
  for k in $MAYBE; do ! grep -qxF "$k" <<<"$known" || kinds="$kinds,$k"; done
  there="$(oc get "$kinds" -n dust-app -o jsonpath='{range .items[*]}{.kind}/{.metadata.name}{"\n"}{end}')" || return 1
  admins="$(oc get clusterrolebindings.rbac.authorization.k8s.io -o jsonpath='{range .items[?(@.roleRef.name=="cluster-admin")]}{range .subjects[*]}{.kind}/{.namespace}/{.name}{"\n"}{end}{end}')" || return 1
  me="$(oc whoami)" && [ -n "$me" ] || return 1
  questions="$(python3 scripts/rights.py questions "$there" "$admins" "$me")" || return 1
  said="$(oc create -n dust-app -f - -o json <<<"$questions" 2>/dev/null)" || return 1
  python3 scripts/rights.py judge "$admins" "$me" 3<<<"$questions" <<<"$said"
}
