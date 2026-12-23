package dust.advisor;

/** A call the service does not carry out, with the HTTP status and a code for the screen. */
final class Refused extends RuntimeException {
    private static final long serialVersionUID = 1;
    final int status;
    final String code;

    Refused(int status, String code, String message) {
        super(message);
        this.status = status;
        this.code = code;
    }

    static Refused badRequest(String message) {
        return new Refused(400, "bad_request", message);
    }

    static Refused unavailable() {
        return new Refused(503, "tools_unavailable", "The tool server does not answer.");
    }

    static Refused stale() {
        return new Refused(409, "stale_session", "The replay was reset in the meantime.");
    }
}
