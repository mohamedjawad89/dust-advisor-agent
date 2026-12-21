package dust.advisor;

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
 * group, and may they do this. The proxy passes on the token of the person, and the cluster says whose it is. The names that
 * the proxy also sends are not used: they are changed on the way, so two accounts could look the same.
 */
@ApplicationScoped
class SignIn {
    static final String WHO = "X-Forwarded-Access-Token", CALLER = "dust.caller";
    private static final Logger LOG = Logger.getLogger(SignIn.class);
    private final Groups groups;
    private final ObjectMapper json;
    private final boolean on, plain;

    SignIn(Groups groups, ObjectMapper json, @ConfigProperty(name = "dust.sign-in") String setting, @ConfigProperty(name = "quarkus.http.insecure-requests", defaultValue = "enabled") String insecure) {
        this.groups = groups;
        this.json = json;
        on = !setting.equals("off");
        plain = !insecure.equals("disabled");
    }

    /** Without sign-in everybody is a presenter. That is for a machine of one's own, as is a port without TLS, and never for a cluster. */
    void start(@Observes StartupEvent e) {
        boolean cluster = System.getenv("KUBERNETES_SERVICE_HOST") != null;
        if (cluster && !on) {
            throw new IllegalStateException("dust.sign-in is off, which is not allowed in a cluster");
        }
        if (cluster && plain) {
            throw new IllegalStateException("quarkus.http.insecure-requests is not disabled. In a cluster the tokens of people come here, so only TLS is allowed");
        }
        if (!on) {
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
        List<String> sent = q.headers().getAll(WHO);
        if (sent.size() != 1 || sent.get(0).isBlank()) {
            throw new Refused(401, "not_signed_in", "Sign in first.");
        }
        Caller caller = groups.caller(sent.get(0));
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

    /** A browser says from which page a request comes, and another site cannot change that. The proxy keeps the name of the host. */
    private static boolean sameSite(HttpServerRequest q) {
        List<String> origin = q.headers().getAll("Origin"), host = q.headers().getAll("Host");
        return origin.size() == 1 && host.size() == 1 && !host.get(0).isBlank() && origin.get(0).equalsIgnoreCase("https://" + host.get(0));
    }
}
