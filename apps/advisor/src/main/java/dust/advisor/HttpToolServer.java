package dust.advisor;

import java.io.IOException;
import java.net.URI;
import java.net.http.HttpClient;
import java.net.http.HttpRequest;
import java.net.http.HttpResponse;
import java.time.Duration;

import org.jboss.logging.Logger;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;

final class HttpToolServer implements ToolServer {
    private static final Logger LOG = Logger.getLogger(HttpToolServer.class);
    private final HttpClient http = HttpClient.newBuilder().version(HttpClient.Version.HTTP_1_1).connectTimeout(Duration.ofSeconds(2))
            .followRedirects(HttpClient.Redirect.NEVER).build();
    private final ObjectMapper json;
    private final String url;

    HttpToolServer(ObjectMapper json, String url) {
        this.json = json;
        this.url = url.replaceAll("/+$", "");
    }

    @Override
    public JsonNode scenario() {
        return send(HttpRequest.newBuilder(URI.create(url + "/scenario")).GET());
    }

    @Override
    public JsonNode call(JsonNode request) {
        return send(HttpRequest.newBuilder(URI.create(url + "/call")).header("Content-Type", "application/json")
                .POST(HttpRequest.BodyPublishers.ofString(request.toString())));
    }

    private JsonNode send(HttpRequest.Builder request) {
        try {
            HttpResponse<String> r = http.send(request.timeout(Duration.ofSeconds(5)).build(), HttpResponse.BodyHandlers.ofString());
            if (r.statusCode() == 200) {
                return json.readTree(r.body());
            }
            LOG.warnf("tool server: HTTP %d", r.statusCode());
        } catch (IOException e) {
            LOG.warnf("tool server: %s", e.getClass().getSimpleName());
        } catch (InterruptedException e) {
            Thread.currentThread().interrupt();
        }
        throw new Refused(503, "tools_unavailable", "The tool server does not answer.");
    }
}
