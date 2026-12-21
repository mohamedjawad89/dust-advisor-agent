# Sourced. answers asks the advisor service, from inside its own pod, for the replay clock. It has that only from the tool
# server, so an answer shows that both work and that the network between them is open.
# 0: it answers. 1: it does not, or says that it has no data. 2: it cannot be asked.
answers() {
  local first
  first="$(oc exec deployment/advisor -n dust-app -c advisor -- timeout 15 bash -c \
    'exec 3<>/dev/tcp/127.0.0.1/8080 || { echo closed; exit 0; }; printf "GET /api/session HTTP/1.0\r\n\r\n" >&3; read -r line <&3; echo "${line:-nothing}"' </dev/null 2>/dev/null)" || return 2
  case "$first" in "HTTP/1."[01]" 200"*) return 0;; "") return 2;; *) return 1;; esac
}
