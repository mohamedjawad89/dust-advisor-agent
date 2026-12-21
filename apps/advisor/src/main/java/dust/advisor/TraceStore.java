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
import java.util.concurrent.CompletableFuture;
import java.util.concurrent.ExecutionException;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.TimeoutException;
import java.util.concurrent.atomic.AtomicLong;
import java.util.function.Consumer;
import java.util.regex.Pattern;

import org.jboss.logging.Logger;

import com.fasterxml.jackson.databind.ObjectMapper;
import com.fasterxml.jackson.databind.node.ArrayNode;
import com.fasterxml.jackson.databind.node.ObjectNode;

/**
 * Sends the traces to MLflow in the background, as OpenTelemetry spans over HTTP (POST /v1/traces, JSON), one span per question.
 * The span carries the trace as it is written to the log, and nothing else: the list of what may be in a trace stays in
 * {@link Trace}. A question only puts its trace into a small queue and never waits. When the queue is full, the new trace is
 * dropped and counted; when MLflow is slow, stopped or refuses, the trace is lost and counted. Answers go on either way.
 * Each send has one limit for all of it, the answer's body included. Diagnostics are fixed words: never the token, never an
 * exception's text, never what MLflow answers. When the service stops, the traces still in the queue are counted as lost.
 */
final class TraceStore implements Consumer<ObjectNode>, AutoCloseable {
    static final int QUEUE = 200;
    private static final Logger LOG = Logger.getLogger(TraceStore.class);
    private static final SecureRandom IDS = new SecureRandom();
    /** What a bearer token may hold: visible ASCII only, so it can never break or extend a header. */
    private static final Pattern BEARER = Pattern.compile("[\\x21-\\x7E]{1,8192}");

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
        if (!open || !queue.offer(trace)) {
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
            String why;
            try {
                why = send(trace);
            } catch (RuntimeException e) {
                why = "failed";   // the worker goes on with the next trace; the exception's text is not printed
            }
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

    /** null when MLflow took it, otherwise a fixed reason word. Never the text of MLflow's answer, of the token or of an exception. */
    private String send(ObjectNode trace) {
        HttpRequest request;
        try {
            HttpRequest.Builder r = HttpRequest.newBuilder(url).timeout(wait).header("Content-Type", "application/json").header("x-mlflow-experiment-id", experiment)
                    .POST(HttpRequest.BodyPublishers.ofString(json.writeValueAsString(span(trace))));
            if (tokenFile.isPresent()) {
                String bearer;
                try {
                    bearer = Files.readString(tokenFile.get()).strip();
                } catch (IOException e) {
                    return "token file cannot be read";
                }
                if (!BEARER.matcher(bearer).matches()) {
                    return "token file not usable";
                }
                r.header("Authorization", "Bearer " + bearer);
            }
            request = r.build();
        } catch (IOException | RuntimeException e) {
            return "request not made";
        }
        CompletableFuture<HttpResponse<Void>> answer = http.sendAsync(request, HttpResponse.BodyHandlers.discarding());
        try {
            int status = answer.get(wait.toMillis(), TimeUnit.MILLISECONDS).statusCode();
            return status / 100 == 2 ? null : "status " + status;
        } catch (TimeoutException e) {
            answer.cancel(true);
            return "timeout";
        } catch (ExecutionException e) {
            return e.getCause() instanceof java.net.http.HttpTimeoutException ? "timeout" : "no connection";
        } catch (InterruptedException e) {
            answer.cancel(true);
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

    /** Stops the sender. The trace being sent and the traces still in the queue are counted as lost, and the totals logged. */
    @Override
    public synchronized void close() {
        if (!open) {
            return;
        }
        open = false;
        worker.interrupt();
        try {
            worker.join(wait.toMillis() + 1000);
        } catch (InterruptedException e) {
            Thread.currentThread().interrupt();
        }
        java.util.List<ObjectNode> left = new java.util.ArrayList<>();
        queue.drainTo(left);
        if (!left.isEmpty()) {
            lost.addAndGet(left.size());
            LOG.warnf("traces not sent because the service is stopping: %d", left.size());
        }
        LOG.infof("trace store closed: %d sent, %d dropped, %d lost", sent.get(), dropped.get(), lost.get());
    }
}
