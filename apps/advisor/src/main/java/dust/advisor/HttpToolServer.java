package dust.advisor;

import java.io.IOException;
import java.net.URI;
import java.net.http.HttpClient;
import java.net.http.HttpRequest;
import java.net.http.HttpResponse;
import java.time.Duration;
import java.util.concurrent.CompletableFuture;
import java.util.concurrent.ExecutionException;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.TimeoutException;

import org.jboss.logging.Logger;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;

final class HttpToolServer implements ToolServer {
    private static final Logger LOG = Logger.getLogger(HttpToolServer.class);
    private static final Duration ONE_CALL = Duration.ofSeconds(5);
    private final HttpClient http;
    private final ObjectMapper json;
    private final String url;
    private final Long end;   // of System.nanoTime(), or null: only the limit of one call

    HttpToolServer(ObjectMapper json, String url) {
        this(HttpClient.newBuilder().version(HttpClient.Version.HTTP_1_1).connectTimeout(Duration.ofSeconds(2))
                .followRedirects(HttpClient.Redirect.NEVER).build(), json, url.replaceAll("/+$", ""), null);
    }

    private HttpToolServer(HttpClient http, ObjectMapper json, String url, Long end) {
        this.http = http;
        this.json = json;
        this.url = url;
        this.end = end;
    }

    @Override
    public ToolServer until(long end) {
        return new HttpToolServer(http, json, url, end);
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
        long start = System.nanoTime();
        long time = end == null ? ONE_CALL.toNanos() : Math.min(ONE_CALL.toNanos(), end - start);
        if (time <= 0) {
            LOG.warn("tool server: no time left for another call");
            throw Refused.unavailable();
        }
        // waits here and not with the timeout of the request, which may end with the headers and leave the body without a limit
        CompletableFuture<HttpResponse<String>> running = http.sendAsync(request.build(), HttpResponse.BodyHandlers.ofString());
        try {
            HttpResponse<String> r = running.get(time - (System.nanoTime() - start), TimeUnit.NANOSECONDS);
            if (r.statusCode() == 200) {
                return json.readTree(r.body());
            }
            LOG.warnf("tool server: HTTP %d", r.statusCode());
        } catch (TimeoutException e) {
            LOG.warnf("tool server: no answer in %d ms", TimeUnit.NANOSECONDS.toMillis(time));
        } catch (ExecutionException e) {
            LOG.warnf("tool server: %s", e.getCause().getClass().getSimpleName());
        } catch (IOException e) {
            LOG.warnf("tool server: %s", e.getClass().getSimpleName());
        } catch (InterruptedException e) {
            Thread.currentThread().interrupt();
        } finally {
            running.cancel(true);   // ends a call that nobody waits for any more
        }
        throw Refused.unavailable();
    }
}
