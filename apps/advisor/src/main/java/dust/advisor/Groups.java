package dust.advisor;

import java.io.IOException;
import java.net.URI;
import java.net.http.HttpClient;
import java.net.http.HttpRequest;
import java.net.http.HttpResponse;
import java.nio.file.Files;
import java.nio.file.Path;
import java.time.Duration;
import java.util.HashSet;
import java.util.Optional;
import java.util.Set;

import org.eclipse.microprofile.config.inject.ConfigProperty;
import org.jboss.logging.Logger;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;

import jakarta.enterprise.context.ApplicationScoped;

/**
 * Who is in the two groups, read from the cluster with the service account of the pod. The sign-in proxy only says who somebody
 * is. Reading the groups here means that a person who is taken out of a group loses the way in within seconds.
 */
@ApplicationScoped
class Groups {
    /** The members of both groups, and when they were read. */
    private record Members(Set<String> viewers, Set<String> presenters, long at) {
    }

    private static final Logger LOG = Logger.getLogger(Groups.class);
    private static final long FRESH = Duration.ofSeconds(10).toNanos(), USABLE = Duration.ofMinutes(5).toNanos(), PAUSE = Duration.ofSeconds(2).toNanos();
    @ConfigProperty(name = "dust.cluster.url")
    String url;
    @ConfigProperty(name = "dust.cluster.token-file")
    String tokenFile;
    @ConfigProperty(name = "dust.cluster.ca-file")
    String caFile;
    private final ObjectMapper json;
    private HttpClient http;
    private Members last;
    private long failed = System.nanoTime() - PAUSE;

    Groups(ObjectMapper json) {
        this.json = json;
    }

    /** The caller with this address from the sign-in proxy, or Refused. */
    Caller caller(String mail) {
        Members m = members();
        boolean presenter = in(m.presenters, mail);
        if (!presenter && !in(m.viewers, mail)) {
            throw new Refused(403, "not_in_group", "You are signed in, but not in a group that may use this demo.");
        }
        return new Caller(mail, presenter);
    }

    /** The proxy adds @cluster.local to a name without an @, because it wants an address. */
    static boolean in(Set<String> members, String mail) {
        return members.stream().anyMatch(name -> mail.equals(name.contains("@") ? name : name + "@cluster.local"));
    }

    /** Read again after ten seconds. While the cluster does not answer, the last ones count for five minutes. */
    private synchronized Members members() {
        long now = System.nanoTime();
        if (last != null && now - last.at < FRESH) {
            return last;
        }
        if (now - failed >= PAUSE) {
            try {
                return last = new Members(read("dust-viewers"), read("dust-presenters"), System.nanoTime());
            } catch (IOException | IllegalStateException | IllegalArgumentException e) {
                failed = System.nanoTime();
                LOG.warnf("the groups cannot be read: %s", e instanceof Unreadable ? e.getMessage() : e.getClass().getSimpleName());   // other texts could hold the token
            } catch (InterruptedException e) {
                Thread.currentThread().interrupt();
            }
        }
        if (last != null && now - last.at < USABLE) {
            return last;
        }
        throw new Refused(503, "groups_unavailable", "It cannot be checked who may use this demo. Try again in a moment.");
    }

    private Set<String> read(String group) throws IOException, InterruptedException {
        if (http == null) {
            http = Models.client(Optional.of(caFile));
        }
        String pass = Files.readString(Path.of(tokenFile)).strip();   // each time, because the cluster replaces it
        HttpRequest q = HttpRequest.newBuilder(URI.create(url + "/apis/user.openshift.io/v1/groups/" + group)).timeout(Duration.ofSeconds(3)).header("Authorization", "Bearer " + pass).build();
        HttpResponse<byte[]> r = http.send(q, HttpResponse.BodyHandlers.ofByteArray());
        Set<String> names = new HashSet<>();
        if (r.statusCode() == 404) {
            return names;   // no group lets nobody in
        }
        JsonNode d = r.statusCode() == 200 ? json.readTree(r.body()) : null;
        if (d == null || !d.path("kind").asText().equals("Group") || !d.path("metadata").path("name").asText().equals(group)) {
            throw new Unreadable(r.statusCode());
        }
        d.path("users").forEach(u -> names.add(u.asText()));
        return names;
    }

    private static final class Unreadable extends IOException {
        private static final long serialVersionUID = 1;

        Unreadable(int status) {
            super("status " + status);
        }
    }
}
