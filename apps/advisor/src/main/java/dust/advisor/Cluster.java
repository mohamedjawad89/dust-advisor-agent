package dust.advisor;

import java.io.IOException;
import java.net.URI;
import java.net.http.HttpClient;
import java.net.http.HttpRequest;
import java.net.http.HttpResponse;
import java.net.http.HttpTimeoutException;
import java.nio.file.Files;
import java.nio.file.Path;
import java.time.Duration;
import java.util.Optional;

import org.eclipse.microprofile.config.inject.ConfigProperty;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;

import jakarta.enterprise.context.ApplicationScoped;

/** The cluster's own API, asked with the service account of the pod. No error text repeats what was sent or answered. */
@ApplicationScoped
class Cluster implements Groups.Api {
    @ConfigProperty(name = "dust.cluster.url")
    String url;
    @ConfigProperty(name = "dust.cluster.token-file")
    String tokenFile;
    @ConfigProperty(name = "dust.cluster.ca-file")
    String caFile;
    private final ObjectMapper json;
    private HttpClient http;

    Cluster(ObjectMapper json) {
        this.json = json;
    }

    /** Sends body, or only reads when it is null. The answer is null when there is no such thing. */
    @Override
    public synchronized JsonNode ask(String path, JsonNode body) throws IOException, InterruptedException {
        if (http == null) {
            http = Models.client(Optional.of(caFile));
        }
        String pass = Files.readString(Path.of(tokenFile)).strip();   // each time, because the cluster replaces it
        HttpRequest.Builder q = HttpRequest.newBuilder(URI.create(url + path)).timeout(Duration.ofSeconds(3)).header("Authorization", "Bearer " + pass);
        if (body != null) {
            q.header("Content-Type", "application/json").POST(HttpRequest.BodyPublishers.ofByteArray(json.writeValueAsBytes(body)));
        }
        HttpResponse<byte[]> r;
        try {
            r = http.send(q.build(), HttpResponse.BodyHandlers.ofByteArray());
        } catch (HttpTimeoutException e) {
            throw e;
        } catch (IOException e) {
            // Often a connection that was kept open and that the other side has just closed. Java asks again by itself only when
            // it reads. These questions change nothing, so asking once more is always safe.
            r = http.send(q.build(), HttpResponse.BodyHandlers.ofByteArray());
        }
        if (r.statusCode() == 404 && body == null) {
            return null;
        }
        if (r.statusCode() != 200 && r.statusCode() != 201) {
            throw new Unreadable("status " + r.statusCode());
        }
        return json.readTree(r.body());
    }

    /** Its text is a fixed one, so it may be logged. */
    static final class Unreadable extends IOException {
        private static final long serialVersionUID = 1;

        Unreadable(String what) {
            super(what);
        }
    }
}
