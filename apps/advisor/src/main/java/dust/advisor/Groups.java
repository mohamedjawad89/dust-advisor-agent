package dust.advisor;

import java.io.IOException;
import java.nio.charset.StandardCharsets;
import java.security.MessageDigest;
import java.security.NoSuchAlgorithmException;
import java.time.Duration;
import java.util.HashSet;
import java.util.HexFormat;
import java.util.LinkedHashMap;
import java.util.Map;
import java.util.Set;
import java.util.function.LongSupplier;

import org.jboss.logging.Logger;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.node.JsonNodeFactory;
import com.fasterxml.jackson.databind.node.ObjectNode;

import jakarta.enterprise.context.ApplicationScoped;
import jakarta.inject.Inject;

/**
 * Whose token it is, and who is in the two groups. Both come from the cluster, so no header decides about a name. What it said
 * counts for ten seconds. While it does not answer, the last answer counts for five minutes, and then nobody gets in: a
 * person who is taken out of a group keeps the way in for ten seconds, or for five minutes while the cluster is silent.
 */
@ApplicationScoped
class Groups {
    /** The answer to a question to the cluster, or null when there is no such thing. body is null for reading. */
    interface Api {
        JsonNode ask(String path, JsonNode body) throws IOException, InterruptedException;
    }

    /** What the cluster said, and when it was asked. */
    private record Said<T>(T what, long at) {
    }

    private record Members(Set<String> viewers, Set<String> presenters) {
    }

    private static final Logger LOG = Logger.getLogger(Groups.class);
    private static final long FRESH = Duration.ofSeconds(10).toNanos(), USABLE = Duration.ofMinutes(5).toNanos(), PAUSE = Duration.ofSeconds(2).toNanos();
    private static final int MOST = 1000;
    private final Api cluster;
    private final LongSupplier clock;
    /** The key is the digest of what the proxy sent, which itself is not kept. The oldest come first. */
    private final Map<String, Said<String>> names = new LinkedHashMap<>();
    private Said<Members> members;
    private long failed;

    @Inject
    Groups(Api cluster) {
        this(cluster, System::nanoTime);
    }

    Groups(Api cluster, LongSupplier clock) {
        this.cluster = cluster;
        this.clock = clock;
        failed = clock.getAsLong() - PAUSE;
    }

    /** The person with this token, or Refused. */
    synchronized Caller caller(String token) {
        String key = digest(token), name = name(key, token);
        Members m = members();
        boolean presenter = m.presenters.contains(name);
        if (!presenter && !m.viewers.contains(name)) {
            throw new Refused(403, "not_in_group", "You are signed in, but not in a group that may use this demo.");
        }
        return new Caller(name, presenter);
    }

    private String name(String key, String token) {
        Said<String> last = names.get(key);
        if (fresh(last)) {
            return last.what;
        }
        if (mayAsk()) {
            long at = clock.getAsLong();
            try {
                String name = review(token);
                names.remove(key);
                if (name == null) {
                    throw new Refused(401, "not_signed_in", "Sign in first.");
                }
                names.values().removeIf(s -> !usable(s));
                if (names.size() >= MOST) {
                    names.remove(names.keySet().iterator().next());
                }
                names.put(key, new Said<>(name, at));
                return name;
            } catch (IOException | IllegalStateException | IllegalArgumentException e) {
                silent(e);
            } catch (InterruptedException e) {
                Thread.currentThread().interrupt();
            }
        }
        return orRefuse(last);
    }

    private Members members() {
        if (fresh(members)) {
            return members.what;
        }
        if (mayAsk()) {
            long at = clock.getAsLong();
            try {
                members = new Said<>(new Members(read("dust-viewers"), read("dust-presenters")), at);
                return members.what;
            } catch (IOException | IllegalStateException | IllegalArgumentException e) {
                silent(e);
            } catch (InterruptedException e) {
                Thread.currentThread().interrupt();
            }
        }
        return orRefuse(members);
    }

    private boolean fresh(Said<?> s) {
        return s != null && clock.getAsLong() - s.at < FRESH;
    }

    private boolean usable(Said<?> s) {
        return s != null && clock.getAsLong() - s.at < USABLE;
    }

    private boolean mayAsk() {
        return clock.getAsLong() - failed >= PAUSE;
    }

    /** After a failure nothing is asked for two seconds, so that a slow cluster does not hold up every request. */
    private void silent(Exception e) {
        failed = clock.getAsLong();
        LOG.warnf("the cluster cannot be asked who may use this: %s", e instanceof Cluster.Unreadable ? e.getMessage() : e.getClass().getSimpleName());   // other texts could hold a token
    }

    private <T> T orRefuse(Said<T> last) {
        if (usable(last)) {
            return last.what;
        }
        throw new Refused(503, "groups_unavailable", "It cannot be checked who may use this demo. Try again in a moment.");
    }

    /** The name of the account with this token, or null when the cluster does not take the token. */
    private String review(String token) throws IOException, InterruptedException {
        ObjectNode q = JsonNodeFactory.instance.objectNode().put("apiVersion", "authentication.k8s.io/v1").put("kind", "TokenReview");
        q.putObject("spec").put("token", token);
        JsonNode r = cluster.ask("/apis/authentication.k8s.io/v1/tokenreviews", q);
        if (r == null || !r.path("kind").asText().equals("TokenReview") || !r.path("status").isObject()) {
            throw new Cluster.Unreadable("no clear answer about a token");
        }
        JsonNode name = r.path("status").path("user").path("username");
        return r.path("status").path("authenticated").asBoolean() && name.isTextual() && !name.textValue().isBlank() ? name.textValue() : null;
    }

    private Set<String> read(String group) throws IOException, InterruptedException {
        JsonNode d = cluster.ask("/apis/user.openshift.io/v1/groups/" + group, null);
        Set<String> found = new HashSet<>();
        if (d == null) {
            return found;   // no group lets nobody in
        }
        if (!d.path("kind").asText().equals("Group") || !d.path("metadata").path("name").asText().equals(group)) {
            throw new Cluster.Unreadable("no clear answer about a group");
        }
        d.path("users").forEach(u -> found.add(u.asText()));
        return found;
    }

    private static String digest(String token) {
        try {
            return HexFormat.of().formatHex(MessageDigest.getInstance("SHA-256").digest(token.getBytes(StandardCharsets.UTF_8)));
        } catch (NoSuchAlgorithmException e) {
            throw new IllegalStateException(e);
        }
    }
}
