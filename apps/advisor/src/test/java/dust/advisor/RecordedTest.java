package dust.advisor;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertThrows;
import static org.junit.jupiter.api.Assertions.assertTrue;

import java.time.Duration;
import java.util.ArrayList;
import java.util.List;
import java.util.concurrent.atomic.AtomicInteger;
import java.util.function.Consumer;

import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.Timeout;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.fasterxml.jackson.databind.node.ArrayNode;
import com.fasterxml.jackson.databind.node.ObjectNode;

/** A recorded answer has only the time that the models left. The tool server is a fake one, and there is no model. */
@Timeout(30)
class RecordedTest {
    private static final ObjectMapper JSON = new ObjectMapper();
    private final AtomicInteger called = new AtomicInteger();
    private final List<ObjectNode> traces = new ArrayList<>();

    private static ObjectNode recording(int calls) {
        ObjectNode all = JSON.createObjectNode(), one = all.putArray("answers").addObject().put("question", "Why?").put("scenario_version", "1").put("replay_time", "2026-04-15T06:00:00+03:00")
                .put("rule_version", "1.0").put("model", "m").put("model_in_reply", "m").put("text", "No reference.");
        ArrayNode list = one.putArray("calls");
        for (int i = 0; i < calls; i++) {
            list.addObject().put("tool", "get_airport_report").putObject("arguments").put("airport", "RUH");
        }
        return all;
    }

    private JsonNode ask(Duration total, int toolMillis, Consumer<ObjectNode> to) {
        ToolServer tools = SnapshotTest.tools(r -> {
            called.incrementAndGet();
            try {
                Thread.sleep(toolMillis);
            } catch (InterruptedException e) {
                Thread.currentThread().interrupt();
            }
        });
        Assistant none = new Assistant(JSON, List.of(), new Assistant.Limits(total, total, total));
        return new Advisor(JSON, tools, "1.0", none, new Recorded(recording(4)), to).ask(JSON.createObjectNode().put("question", "Why?"), "somebody");
    }

    @Test
    void itEndsWithTheTimeOfTheQuestion() throws InterruptedException {
        ask(Duration.ofSeconds(20), 0, traces::add);
        assertEquals(4, called.get());   // with enough time all of them run, and then the check refuses this text
        called.set(0);
        long start = System.nanoTime();
        JsonNode out = ask(Duration.ofMillis(300), 200, traces::add);
        long took = Duration.ofNanos(System.nanoTime() - start).toMillis();
        assertTrue(took >= 250 && took < 1500, took + " ms");
        assertEquals("unavailable", out.path("outcome").asText());
        assertEquals("unavailable", traces.get(1).path("outcome").asText());
        Thread.sleep(700);
        assertEquals(2, called.get());   // the second was cut off, and no other one starts
    }

    @Test
    void nothingStartsWithoutTime() {
        assertEquals("unavailable", ask(Duration.ZERO, 0, traces::add).path("outcome").asText());
        assertEquals(0, called.get());
    }

    @Test
    void aTraceThatCannotBeSentCostsNoAnswer() {
        JsonNode out = ask(Duration.ofSeconds(20), 0, t -> {
            throw new IllegalStateException("made-up");
        });
        assertEquals("unavailable", out.path("outcome").asText());
    }

    @Test
    void notMoreCallsThanAModelMayMake() {
        new Recorded(recording(Assistant.CALLS));
        assertThrows(IllegalStateException.class, () -> new Recorded(recording(Assistant.CALLS + 1)));
    }
}
