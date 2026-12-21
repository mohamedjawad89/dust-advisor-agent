# Sourced. READY_STATE asks oc for the state of a model object, is_ready judges the answer: "there <phase>/<condition Ready>".
# The product says it in one way or in both. One "no" is enough for a no, whatever the other one says.
# 0: ready. 1: not ready. 2: it is there and says neither.
READY_STATE='there {.status.phase}/{.status.conditions[?(@.type=="Ready")].status}'
is_ready() {
  case "$1" in
    "there Ready/True"|"there Ready/"|"there /True") return 0;;
    "there /"|"there /Unknown") return 2;;
    *) return 1;;
  esac
}
