package dust.advisor;

/** Who is asking. name is only for the limits: it is never logged and never sent on. */
record Caller(String name, boolean presenter) {
}
