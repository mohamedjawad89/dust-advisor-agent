# Sourced. answers asks the advisor service, from inside its own pod, for its view of the present moment. For that it calls
# the tool server anew each time, so an answer shows that both work now and that the network between them is open. The
# replay clock would not show it: the advisor keeps that from its first call. Port 8082 is for
# questions from inside the pod: it needs no sign-in and tells nothing but this. It looks once and changes nothing.
# 0: it answers. 1: it does not, or says that it has no data. 2: it cannot be asked, or takes longer than 15 seconds.
answers() {
  local first
  first="$(oc exec deployment/advisor -n dust-app -c advisor -- timeout 15 bash -c \
    'exec 3<>/dev/tcp/127.0.0.1/8082 || { echo closed; exit 0; }; printf "GET /data HTTP/1.0\r\n\r\n" >&3; read -r line <&3; echo "${line:-nothing}"' </dev/null 2>/dev/null)" || return 2
  case "$first" in "HTTP/1."[01]" 200"*) return 0;; "") return 2;; *) return 1;; esac
}
