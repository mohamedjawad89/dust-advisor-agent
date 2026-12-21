package dust.advisor;

import java.net.URI;
import java.util.List;

import org.eclipse.microprofile.config.inject.ConfigProperty;
import org.jboss.logging.Logger;

import com.fasterxml.jackson.databind.ObjectMapper;

import io.quarkus.runtime.StartupEvent;
import io.quarkus.vertx.http.runtime.filters.Filters;
import io.vertx.core.http.HttpMethod;
import io.vertx.core.http.HttpServerRequest;
import io.vertx.ext.web.RoutingContext;
import jakarta.enterprise.context.ApplicationScoped;
import jakarta.enterprise.event.Observes;

/**
 * Before every request on the port of the sign-in proxy, also one for a path that does not exist: who is it, are they in a
 * group, and may they do this. Only the proxy in the same pod reaches the port, and it writes the header itself.
 */
@ApplicationScoped
class SignIn {
    /** The proxy always overwrites this one. X-Forwarded-User is cut at the @, so two people could share it. */
    static final String WHO = "X-Forwarded-Email", CALLER = "dust.caller";
    private static final Logger LOG = Logger.getLogger(SignIn.class);
    private final Groups groups;
    private final ObjectMapper json;
    private final boolean on;

    SignIn(Groups groups, ObjectMapper json, @ConfigProperty(name = "dust.sign-in") String setting) {
        this.groups = groups;
        this.json = json;
        on = !setting.equals("off");
    }

    /** Without sign-in everybody is a presenter. That is for a machine of one's own and never for a cluster. */
    void start(@Observes StartupEvent e) {
        if (!on) {
            if (System.getenv("KUBERNETES_SERVICE_HOST") != null) {
                throw new IllegalStateException("dust.sign-in is off, which is not allowed in a cluster");
            }
            LOG.warn("the sign-in is off: whoever reaches this port may do everything");
        }
    }

    void register(@Observes Filters filters) {
        filters.register(this::check, 1000);
    }

    private void check(RoutingContext c) {
        c.request().pause();   // a body waits until it is clear who sends it
        c.vertx().executeBlocking(() -> on ? caller(c.request()) : new Caller("local", true), false).onComplete(r -> {
            c.request().resume();
            if (r.succeeded()) {
                c.put(CALLER, r.result()).next();
                return;
            }
            Refused why = r.cause() instanceof Refused known ? known : new Refused(500, "sign_in_failed", "The sign-in could not be checked.");
            if (why != r.cause()) {
                LOG.errorf("the sign-in could not be checked: %s", r.cause().getClass().getName());
            }
            c.response().setStatusCode(why.status).putHeader("Content-Type", "application/json").putHeader("Cache-Control", "no-store")
                    .end(json.createObjectNode().put("error", why.code).put("message", why.getMessage()).toString());
        });
    }

    private Caller caller(HttpServerRequest q) {
        List<String> who = q.headers().getAll(WHO);
        if (who.size() != 1 || who.get(0).isBlank()) {
            throw new Refused(401, "not_signed_in", "Sign in first.");
        }
        Caller caller = groups.caller(who.get(0));
        if (q.method() != HttpMethod.GET && q.method() != HttpMethod.HEAD) {
            if (!sameSite(q)) {
                throw new Refused(403, "other_site", "This request does not come from the page of this demo.");
            }
            // everything that is not known to be for viewers is for presenters, however the path is written
            if (!caller.presenter() && !(q.method() == HttpMethod.POST && q.path().equals("/api/ask"))) {
                throw new Refused(403, "presenters_only", "Only presenters may move the clock or reset the replay.");
            }
        }
        return caller;
    }

    /** A browser says from which page a request comes, and another site cannot change that. */
    private static boolean sameSite(HttpServerRequest q) {
        List<String> origin = q.headers().getAll("Origin"), host = q.headers().getAll("Host");
        try {
            URI from = origin.size() == 1 ? URI.create(origin.get(0)) : null;
            return from != null && host.size() == 1 && "https".equals(from.getScheme()) && host.get(0).equalsIgnoreCase(from.getRawAuthority());
        } catch (IllegalArgumentException e) {
            return false;
        }
    }
}
