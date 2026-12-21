# Sourced. The API of the cluster is not a pod, so a network policy can name its servers only by their addresses. These are
# read when the policies are written. When they change later, our pods do not reach the API any more: status.sh says so, and
# the steps secrets and demo write the new ones.
api_servers() {   # prints the addresses as ranges of one, a line for each, sorted. 1: they cannot be read, or there are none
  oc get endpointslices.discovery.k8s.io -n default -l kubernetes.io/service-name=kubernetes -o json 2>/dev/null | python3 -c '
import ipaddress, json, sys
found = set()
for s in json.load(sys.stdin)["items"]:
    if [p["port"] for p in s["ports"]] != [6443]:
        sys.exit(1)   # the policies name this port
    for e in s["endpoints"]:
        for a in e["addresses"]:
            a = ipaddress.ip_address(a)
            found.add("%s/%d" % (a, a.max_prefixlen))
if not found:
    sys.exit(1)
print("\n".join(sorted(found)))' 2>/dev/null
}
with_api_servers() {   # reads objects and prints them with the addresses in place of "@API_SERVERS@"
  local text all one list=""
  text="$(cat)" && all="$(api_servers)" || return 1
  for one in $all; do list="$list${list:+, }{ipBlock: {cidr: \"$one\"}}"; done
  printf '%s\n' "${text//\"@API_SERVERS@\"/[$list]}"
}
