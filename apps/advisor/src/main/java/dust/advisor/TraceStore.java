package dust.advisor;

import java.io.IOException;
import java.net.URI;
import java.net.http.HttpClient;
import java.net.http.HttpRequest;
import java.net.http.HttpResponse;
import java.nio.file.Files;
import java.nio.file.Path;
import java.security.SecureRandom;
import java.time.Duration;
import java.util.HexFormat;
import java.util.Optional;
import java.util.concurrent.ArrayBlockingQueue;
import java.util.concurrent.BlockingQueue;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicLong;
import java.util.function.Consumer;

import org.jboss.logging.Logger;

import com.fasterxml.jackson.databind.ObjectMapper;
import com.fasterxml.jackson.databind.node.ArrayNode;
import com.fasterxml.jackson.databind.node.ObjectNode;

/**
 * Sends the traces to MLflow in the background, as OpenTelemetry spans over HTTP (POST /v1/traces, JSON), one span per question.
 * The span carries the trace as it is written to the log, and nothing else: the list of what may be in a trace stays in
 * {@link Trace}. A question only puts its trace into a small queue and never waits. When the queue is full, the new trace is
 * dropped and counted; when MLflow is slow, stopped or refuses, the trace is lost and counted. Answers go on either way.
 */
final class TraceStore implements Consumer<ObjectNode>, AutoCloseable {
    static final int QUEUE = 200;
    private static final Logger LOG = Logger.getLogger(TraceStore.class);
    private static final SecureRandom IDS = new SecureRandom();

    private final ObjectMapper json;
    private final URI url;
    private final String experiment;
    private final Optional<Path> tokenFile;
    private final Duration wait;
    private final HttpClient http;
    private final BlockingQueue<ObjectNode> queue;
    private final AtomicLong sent = new AtomicLong(), dropped = new AtomicLong(), lost = new AtomicLong();
    private final Thread worker;
    private volatile boolean open = true;

    /** url: the address of MLflow, without /v1/traces. tokenFile: a bearer token read for each request, if MLflow asks for one. */
    TraceStore(ObjectMapper json, String url, String experiment, Optional<Path> tokenFile, Duration wait, int size) {
        this.json = json;
        this.url = URI.create(url.replaceAll("/+$", "") + "/v1/traces");
        if (!"https".equals(this.url.getScheme()) && !"http".equals(this.url.getScheme())) {
            throw new IllegalArgumentException("the address of the trace store must start with http:// or https://");
        }
        this.experiment = experiment;
        this.tokenFile = tokenFile;
        this.wait = wait;
        this.http = HttpClient.newBuilder().connectTimeout(wait).followRedirects(HttpClient.Redirect.NEVER).build();
        this.queue = new ArrayBlockingQueue<>(size);
        this.worker = Thread.ofPlatform().daemon().name("trace-store").start(this::run);
    }

    /** Never waits. A full queue drops the new trace. */
    @Override
    public void accept(ObjectNode trace) {
        if (!queue.offer(trace)) {
            long n = dropped.incrementAndGet();
            if (n == 1 || n % 100 == 0) {
                LOG.warnf("traces dropped because the queue to the trace store is full: %d so far", n);
            }
        }
    }

    long sent() { return sent.get(); }
    long dropped() { return dropped.get(); }
    long lost() { return lost.get(); }

    private void run() {
        while (open) {
            ObjectNode trace;
            try {
                trace = queue.poll(200, TimeUnit.MILLISECONDS);
            } catch (InterruptedException e) {
                return;
            }
            if (trace == null) {
                continue;
            }
            String why = send(trace);
            if (why == null) {
                sent.incrementAndGet();
            } else {
                long n = lost.incrementAndGet();
                if (n == 1 || n % 100 == 0) {
                    LOG.warnf("a trace did not reach the trace store (%s): %d lost so far", why, n);
                }
            }
        }
    }

    /** null when MLflow took it, otherwise a fixed reason word. Never the text of MLflow's answer. */
    private String send(ObjectNode trace) {
        try {
            HttpRequest.Builder r = HttpRequest.newBuilder(url).timeout(wait).header("Content-Type", "application/json").header("x-mlflow-experiment-id", experiment)
                    .POST(HttpRequest.BodyPublishers.ofString(json.writeValueAsString(span(trace))));
            if (tokenFile.isPresent()) {
                r.header("Authorization", "Bearer " + Files.readString(tokenFile.get()).strip());
            }
            int status = http.send(r.build(), HttpResponse.BodyHandlers.discarding()).statusCode();
            return status / 100 == 2 ? null : "status " + status;
        } catch (java.net.http.HttpTimeoutException e) {
            return "timeout";
        } catch (IOException e) {
            return "no connection";
        } catch (InterruptedException e) {
            Thread.currentThread().interrupt();
            return "stopped";
        }
    }

    /** One OpenTelemetry span: the times of the question and the trace as one attribute. */
    ObjectNode span(ObjectNode trace) throws IOException {
        long start = trace.path("started").asLong(System.currentTimeMillis()), took = trace.path("took_ms").asLong(0);
        ObjectNode s = json.createObjectNode()
                .put("traceId", id(16)).put("spanId", id(8)).put("name", "question").put("kind", 2)
                .put("startTimeUnixNano", String.valueOf(start * 1_000_000L)).put("endTimeUnixNano", String.valueOf((start + took) * 1_000_000L));
        ArrayNode attributes = s.putArray("attributes");
        attributes.addObject().put("key", "dust.trace").putObject("value").put("stringValue", json.writeValueAsString(trace));
        attributes.addObject().put("key", "dust.outcome").putObject("value").put("stringValue", trace.path("outcome").asText(""));
        ObjectNode body = json.createObjectNode();
        ObjectNode resource = body.putArray("resourceSpans").addObject();
        resource.putObject("resource").putArray("attributes").addObject().put("key", "service.name").putObject("value").put("stringValue", "dust-advisor");
        resource.putArray("scopeSpans").addObject().putObject("scope").put("name", "dust.trace");
        ((ObjectNode) resource.get("scopeSpans").get(0)).putArray("spans").add(s);
        return body;
    }

    private static String id(int bytes) {
        byte[] b = new byte[bytes];
        IDS.nextBytes(b);
        return HexFormat.of().formatHex(b);
    }

    @Override
    public void close() {
        open = false;
        worker.interrupt();
    }
}
