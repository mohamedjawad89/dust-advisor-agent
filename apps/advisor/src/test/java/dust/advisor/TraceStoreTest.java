package dust.advisor;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertThrows;
import static org.junit.jupiter.api.Assertions.assertTrue;

import java.io.IOException;
import java.net.InetSocketAddress;
import java.net.ServerSocket;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.time.Duration;
import java.util.ArrayList;
import java.util.Collections;
import java.util.List;
import java.util.Map;
import java.util.Optional;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.TimeUnit;

import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.Test;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.fasterxml.jackson.databind.node.ObjectNode;
import com.sun.net.httpserver.HttpServer;

/** The queue to MLflow, against a small local server: what is sent, and that a slow, stopped or refusing store never holds up a question. */
class TraceStoreTest {
    private final ObjectMapper json = new ObjectMapper();
    private final List<Map<String, Object>> got = Collections.synchronizedList(new ArrayList<>());
    private final CountDownLatch release = new CountDownLatch(1);
    private HttpServer server;
    private TraceStore store;

    /** status: what the server answers; slow: it waits until the end of the test. */
    private String serve(int status, boolean slow) throws IOException {
        return serve(status, slow, false);
    }

    /** stall: the server sends the headers and part of the body, then waits until the end of the test. */
    private String serve(int status, boolean slow, boolean stall) throws IOException {
        server = HttpServer.create(new InetSocketAddress("127.0.0.1", 0), 0);
        server.setExecutor(java.util.concurrent.Executors.newFixedThreadPool(4));
        server.createContext("/", x -> {
            byte[] body = x.getRequestBody().readAllBytes();
            got.add(Map.of("path", x.getRequestURI().getPath(), "experiment", String.valueOf(x.getRequestHeaders().getFirst("x-mlflow-experiment-id")),
                    "auth", String.valueOf(x.getRequestHeaders().getFirst("Authorization")), "type", String.valueOf(x.getRequestHeaders().getFirst("Content-Type")),
                    "body", new String(body, StandardCharsets.UTF_8)));
            if (slow) {
                try {
                    release.await(30, TimeUnit.SECONDS);
                } catch (InterruptedException e) {
                    Thread.currentThread().interrupt();
                }
            }
            if (stall) {
                x.sendResponseHeaders(status, 100);
                x.getResponseBody().write(new byte[10]);
                x.getResponseBody().flush();
                try {
                    release.await(30, TimeUnit.SECONDS);
                } catch (InterruptedException e) {
                    Thread.currentThread().interrupt();
                }
            } else {
                x.sendResponseHeaders(status, -1);
            }
            x.close();
        });
        server.start();
        return "http://127.0.0.1:" + server.getAddress().getPort() + "/";
    }

    private ObjectNode trace(int n) {
        ObjectNode t = json.createObjectNode().put("request_id", "r" + n).put("started", 1_797_894_188_450L).put("took_ms", 105).put("outcome", "answer");
        t.putArray("steps").addObject().put("kind", "tool").put("name", "flight_risk_score");
        return t;
    }

    private static void until(java.util.function.BooleanSupplier done) throws InterruptedException {
        long end = System.nanoTime() + TimeUnit.SECONDS.toNanos(10);
        while (!done.getAsBoolean() && System.nanoTime() < end) {
            Thread.sleep(20);
        }
        assertTrue(done.getAsBoolean(), "not in time");
    }

    @AfterEach
    void stop() {
        release.countDown();
        if (store != null) {
            store.close();
        }
        if (server != null) {
            server.stop(0);
        }
    }

    @Test
    void oneSpanWithTheTraceAndNothingElse() throws Exception {
        Path bearer = Files.createTempFile("trace-bearer", "");
        Files.writeString(bearer, "the-bearer\n");
        store = new TraceStore(json, serve(200, false), "7", Optional.of(bearer), Duration.ofSeconds(2), 10);
        store.accept(trace(1));
        until(() -> store.sent() == 1);
        Map<String, Object> r = got.get(0);
        assertEquals("/v1/traces", r.get("path"));
        assertEquals("7", r.get("experiment"));
        assertEquals("Bearer the-bearer", r.get("auth"));
        assertEquals("application/json", r.get("type"));
        JsonNode body = json.readTree((String) r.get("body"));
        JsonNode span = body.at("/resourceSpans/0/scopeSpans/0/spans/0");
        assertEquals(32, span.path("traceId").asText().length());
        assertEquals(16, span.path("spanId").asText().length());
        assertEquals("1797894188450000000", span.path("startTimeUnixNano").asText());
        assertEquals("1797894188555000000", span.path("endTimeUnixNano").asText());
        assertEquals(2, span.path("attributes").size());
        assertEquals(trace(1), json.readTree(span.at("/attributes/0/value/stringValue").asText()), "the trace as the log has it");
        assertEquals("answer", span.at("/attributes/1/value/stringValue").asText());
        List<String> keys = new ArrayList<>();
        body.at("/resourceSpans/0").fieldNames().forEachRemaining(keys::add);
        assertEquals(List.of("resource", "scopeSpans"), keys);
        Files.delete(bearer);
    }

    @Test
    void aStoppedStoreLosesTracesAndHoldsUpNothing() throws Exception {
        int port;
        try (ServerSocket s = new ServerSocket(0)) {
            port = s.getLocalPort();
        }
        store = new TraceStore(json, "http://127.0.0.1:" + port, "0", Optional.empty(), Duration.ofSeconds(1), 10);
        long start = System.nanoTime();
        for (int i = 0; i < 1000; i++) {
            store.accept(trace(i));
        }
        assertTrue(System.nanoTime() - start < TimeUnit.MILLISECONDS.toNanos(500), "a question never waits");
        until(() -> store.dropped() + store.lost() == 1000);   // each one either did not fit or did not get through
        assertEquals(0, store.sent());
    }

    @Test
    void aSlowStoreFillsTheQueueAndTheRestIsDroppedAndCounted() throws Exception {
        store = new TraceStore(json, serve(200, true), "0", Optional.empty(), Duration.ofSeconds(20), 5);
        store.accept(trace(0));
        until(() -> got.size() == 1);   // the one being sent waits in the server
        long start = System.nanoTime();
        for (int i = 1; i <= 50; i++) {
            store.accept(trace(i));
        }
        assertTrue(System.nanoTime() - start < TimeUnit.MILLISECONDS.toNanos(500), "a question never waits");
        assertEquals(45, store.dropped(), "five wait in the queue, the rest are dropped");
    }

    @Test
    void aRefusalIsCountedAsLost() throws Exception {
        store = new TraceStore(json, serve(403, false), "0", Optional.empty(), Duration.ofSeconds(2), 10);
        store.accept(trace(1));
        store.accept(trace(2));
        until(() -> store.lost() == 2);
        assertEquals(0, store.sent());
    }

    /** Everything TraceStore writes to the log, to check that no token text gets there. */
    private static List<String> logged() {
        List<String> lines = Collections.synchronizedList(new ArrayList<>());
        java.util.logging.Logger l = java.util.logging.Logger.getLogger(TraceStore.class.getName());
        l.addHandler(new java.util.logging.Handler() {
            @Override
            public void publish(java.util.logging.LogRecord r) {
                lines.add(String.valueOf(r.getMessage()) + " " + java.util.Arrays.toString(r.getParameters()) + " " + r.getThrown());
            }

            @Override
            public void flush() {
            }

            @Override
            public void close() {
            }
        });
        return lines;
    }

    @Test
    void aBrokenTokenLosesTheTraceWithoutItsTextAndTheSenderGoesOn() throws Exception {
        List<String> lines = logged();
        String mark = Long.toHexString(new java.security.SecureRandom().nextLong());
        Path bearer = Files.createTempFile("trace-bearer", "");
        Files.writeString(bearer, "first-part\n" + mark + "\n");
        store = new TraceStore(json, serve(200, false), "0", Optional.of(bearer), Duration.ofSeconds(2), 10);
        store.accept(trace(1));
        until(() -> store.lost() == 1);
        assertEquals(0, got.size(), "nothing was sent");
        Files.writeString(bearer, "fixed-" + mark + "\n");
        store.accept(trace(2));
        until(() -> store.sent() == 1);
        assertEquals("Bearer fixed-" + mark, got.get(0).get("auth"));
        store.close();
        Files.delete(bearer);
        assertTrue(lines.stream().anyMatch(l -> l.contains("token file not usable")), "the reason is logged: " + lines.size() + " lines");
        assertTrue(lines.stream().noneMatch(l -> l.contains(mark) || l.contains("first-part")), "no token text in the log");
    }

    @Test
    void aBodyThatStopsHalfWayIsBoundedByTheLimit() throws Exception {
        store = new TraceStore(json, serve(200, false, true), "0", Optional.empty(), Duration.ofSeconds(1), 10);
        long start = System.nanoTime();
        store.accept(trace(1));
        until(() -> store.lost() == 1);
        assertTrue(System.nanoTime() - start < TimeUnit.SECONDS.toNanos(4), "one limit for the whole send");
        store.accept(trace(2));
        until(() -> store.lost() == 2);   // the sender goes on after a timeout
        assertEquals(0, store.sent());
    }

    @Test
    void closingCountsTheTracesNotSent() throws Exception {
        store = new TraceStore(json, serve(200, true), "0", Optional.empty(), Duration.ofSeconds(20), 5);
        store.accept(trace(0));
        until(() -> got.size() == 1);   // the one being sent waits in the server
        for (int i = 1; i <= 3; i++) {
            store.accept(trace(i));
        }
        long start = System.nanoTime();
        store.close();
        assertTrue(System.nanoTime() - start < TimeUnit.SECONDS.toNanos(5), "closing does not wait for the store");
        assertEquals(4, store.lost(), "the one being sent and the three in the queue");
        store.accept(trace(9));
        assertEquals(1, store.dropped(), "after closing a trace is dropped and counted");
        assertEquals(0, store.sent());
    }

    @Test
    void theServiceClosesTheStore() throws Exception {
        String url = serve(200, false);
        Advisor.Traces traces = Advisor.traces(json, Optional.of(url), "0", Optional.empty());
        traces.accept(trace(1));
        until(() -> got.size() == 1);
        traces.close();
        traces.accept(trace(2));
        Thread.sleep(300);
        assertEquals(1, got.size(), "nothing is sent after closing");
    }

    @Test
    void onlyHttpAddresses() {
        assertThrows(IllegalArgumentException.class, () -> new TraceStore(json, "file:///tmp/x", "0", Optional.empty(), Duration.ofSeconds(1), 1));
    }

    @Test
    void withoutAnAddressOnlyTheLog() {
        // no queue, no thread: the consumer only writes the log line
        Advisor.traces(json, Optional.empty(), "0", Optional.empty()).accept(trace(1));
        Advisor.traces(json, Optional.of(" "), "0", Optional.empty()).accept(trace(1));
    }
}
