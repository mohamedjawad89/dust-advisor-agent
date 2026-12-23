package dust.advisor;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertTrue;

import java.io.IOException;
import java.net.InetAddress;
import java.net.InetSocketAddress;
import java.nio.charset.StandardCharsets;
import java.util.ArrayList;
import java.util.List;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.concurrent.Future;
import java.util.concurrent.atomic.AtomicInteger;

import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.Timeout;

import com.fasterxml.jackson.databind.ObjectMapper;
import com.sun.net.httpserver.HttpServer;

/** A whole view has ten seconds, however the tool server spends them. It is a fake one behind real HTTP on this machine. */
@Timeout(60)
class ViewLimitTest {
    private static final ObjectMapper JSON = new ObjectMapper();
    private static final int NEVER = 60_000;
    private final ToolServer good = SnapshotTest.tools(r -> {
    });
    private final AtomicInteger asked = new AtomicInteger();
    private final ExecutorService threads = Executors.newVirtualThreadPerTaskExecutor();
    private HttpServer server;
    private volatile int scenarioMillis, callMillis, bodyMillis;

    /** What a view ended with, and after how many seconds. */
    private record End(String said, double seconds) {
    }

    @BeforeEach
    void start() throws IOException {
        server = HttpServer.create(new InetSocketAddress(InetAddress.getLoopbackAddress(), 0), 0);
        server.setExecutor(threads);
        server.createContext("/", x -> {
            asked.incrementAndGet();
            boolean scenario = x.getRequestURI().getPath().equals("/scenario");
            byte[] request = x.getRequestBody().readAllBytes();
            byte[] out = (scenario ? good.scenario() : good.call(JSON.readTree(request))).toString().getBytes(StandardCharsets.UTF_8);
            try {
                Thread.sleep(scenario ? scenarioMillis : callMillis);
                x.sendResponseHeaders(200, out.length);
                x.getResponseBody().write(out, 0, 1);
                x.getResponseBody().flush();
                Thread.sleep(scenario ? 0 : bodyMillis);
                x.getResponseBody().write(out, 1, out.length - 1);
            } catch (InterruptedException e) {
                Thread.currentThread().interrupt();
            } finally {
                x.close();
            }
        });
        server.start();
    }

    @AfterEach
    void stop() {
        server.stop(0);
        threads.shutdownNow();
    }

    private Advisor advisor() {
        return new Advisor(JSON, new HttpToolServer(JSON, "http://127.0.0.1:" + server.getAddress().getPort()), "2.0", null, null, null);
    }

    private static End view(Advisor a) {
        long from = System.nanoTime();
        String said;
        try {
            said = a.view(null, null).get("calls").size() + " calls";
        } catch (Refused e) {
            said = e.status + " " + e.code;
        }
        return new End(said, (System.nanoTime() - from) / 1e9);
    }

    private static void endedAt(double seconds, End e) {
        assertEquals("503 tools_unavailable", e.said());
        assertTrue(e.seconds() > seconds - 0.3 && e.seconds() < seconds + 1.5, "ended after " + e.seconds() + " s");
    }

    @Test
    void aViewInTimeIsWhole() {
        assertEquals("10 calls", view(advisor()).said());
    }

    @Test
    void callsJustInsideTheirOwnLimitEndTheViewAtTenSeconds() throws InterruptedException {
        scenarioMillis = callMillis = 4_700;                                    // the first use asks for the schedule too
        endedAt(10, view(advisor()));
        int before = asked.get();
        assertEquals(3, before, "the schedule and two calls");
        Thread.sleep(1_000);
        assertEquals(before, asked.get(), "no call after the end");
    }

    /** The last answer is there in time, and the work on it here is not done before the end. */
    @Test
    void aViewThatIsReadyTooLateIsNotGiven() {
        AtomicInteger calls = new AtomicInteger();
        ToolServer slowAtTheEnd = SnapshotTest.tools(r -> {
            if (calls.incrementAndGet() == 10) {
                try {
                    Thread.sleep(10_200);
                } catch (InterruptedException e) {
                    Thread.currentThread().interrupt();
                }
            }
        });
        endedAt(10, view(new Advisor(JSON, slowAtTheEnd, "2.0", null, null, null)));
        assertEquals(10, calls.get(), "every call was answered");
    }

    @Test
    void anAnswerThatStopsHalfwayCountsAsNone() {
        bodyMillis = NEVER;
        endedAt(5, view(advisor()));
    }

    @Test
    void viewsThatWaitForTheScheduleTogetherAlsoEndInTime() throws Exception {
        scenarioMillis = NEVER;
        Advisor a = advisor();
        List<Future<End>> all = new ArrayList<>();
        for (int i = 0; i < 5; i++) {
            all.add(threads.submit(() -> view(a)));
        }
        for (Future<End> f : all) {
            End e = f.get();
            assertEquals("503 tools_unavailable", e.said());
            assertTrue(e.seconds() < 11.5, "ended after " + e.seconds() + " s");
        }
    }

    @Test
    void aViewThatRanOutOfTimeDoesNotSpoilTheNext() {
        Advisor a = advisor();
        callMillis = NEVER;
        endedAt(5, view(a));
        callMillis = 0;
        assertEquals("10 calls", view(a).said());
    }
}
