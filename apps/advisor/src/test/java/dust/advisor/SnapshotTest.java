package dust.advisor;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertNotEquals;
import static org.junit.jupiter.api.Assertions.assertThrows;
import static org.junit.jupiter.api.Assertions.assertTrue;

import java.util.ArrayList;
import java.util.HashSet;
import java.util.List;
import java.util.Set;
import java.util.concurrent.Callable;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.concurrent.Future;
import java.util.function.Consumer;

import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.Timeout;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.fasterxml.jackson.databind.node.ArrayNode;
import com.fasterxml.jackson.databind.node.ObjectNode;

/** One answer keeps one snapshot, whatever the presenter does meanwhile. The tool server here is a fake one. */
@Timeout(30)
class SnapshotTest {
    private static final ObjectMapper JSON = new ObjectMapper();
    private static final String SCENARIO = """
            {"scenario_id": "s", "scenario_version": "2", "replay_from": "2015-04-01T15:00:00+03:00", "replay_to": "2015-04-02T06:00:00+03:00",
             "forecast_issues": ["2015-04-01T15:00:00+03:00", "2015-04-01T18:00:00+03:00", "2015-04-01T21:00:00+03:00", "2015-04-02T00:00:00+03:00", "2015-04-02T03:00:00+03:00"],
             "rule_versions": ["2.0", "2.1"], "flights": [{"flight": "SND 214"}], "airports": [{"code": "RUH"}, {"code": "JED"}], "aircraft": [{"aircraft": "Aircraft 01"}]}""";

    /** Answers every call with one value and the snapshot it was sent. The change is made on the result before it goes back. */
    static ToolServer tools(Consumer<ObjectNode> change) {
        return new ToolServer() {
            @Override
            public JsonNode scenario() {
                return read(SCENARIO);
            }

            @Override
            public JsonNode call(JsonNode q) {
                ObjectNode r = JSON.createObjectNode();
                r.set("snapshot", q.get("snapshot").deepCopy());
                r.set("tool", q.get("tool"));
                r.put("status", "ok").putArray("evidence").add(value(q));
                change.accept(r);
                return r;
            }

            @Override
            public ToolServer until(long end) {
                return this;
            }
        };
    }

    /** The first field of the tool, about the flight, airport or aircraft asked for. */
    private static ObjectNode value(JsonNode q) {
        for (JsonNode t : Evidence.TOOLS) {
            if (t.get("name").equals(q.get("tool"))) {
                JsonNode f = t.at(q.get("tool").asText().equals("aircraft_exposure") ? "/fields/1" : "/fields/0"), a = q.get("arguments");
                ObjectNode e = JSON.createObjectNode().put("evidence_id", "e" + q.get("first_evidence_id").intValue()).put("field", f.get("field").asText()).put("unit", f.get("unit").asText());
                e.putNull("value").putNull("valid_time").put("missing_reason", "missing_input");
                e.putObject("subject").put("type", f.get("subject").asText()).put("id", a.has("flight") ? a.get("flight").asText() : a.has("airport") ? a.get("airport").asText() : a.has("aircraft_or_flight") ? a.get("aircraft_or_flight").asText() : a.at("/airports/0").asText());
                ObjectNode source = e.putObject("source").put("type", f.get("source").asText());
                if (List.of("forecast", "rule").contains(f.get("source").asText())) {
                    source.set("issue", q.at("/snapshot/forecast_issue"));
                }
                if (f.get("source").asText().equals("rule")) {
                    source.set("rule_version", q.at("/snapshot/rule_version"));
                }
                if (f.get("source").asText().equals("sample_rule")) {
                    source.put("rule", q.get("tool").asText().equals("aircraft_exposure") ? "exposure-1.0" : "gust-front-1.0").set("issue", q.at("/snapshot/forecast_issue"));
                }
                return f.has("airport") ? e.put("airport", "RUH") : e;
            }
        }
        throw new AssertionError(q);
    }

    private static final ObjectNode FLIGHT = JSON.createObjectNode().put("flight", "SND 214");
    private static final ToolServer GOOD = tools(r -> {
    });

    private static Advisor advisor(ToolServer t) {
        return new Advisor(JSON, t, "2.0", null, null, null);
    }

    @Test
    void theClockRunsForwardInQuarterHours() {
        ReplaySession s = advisor(GOOD).session();
        long epoch = s.state().epoch();
        s.moveTo(epoch, "18:00");
        assertEquals("As of 18:00, forecast issued 18:00, rule v2.0", s.freeze().asOf());
        s.moveTo(epoch, "20:45");
        assertEquals("2015-04-01T18:00:00+03:00", s.freeze().forecastIssue());
        s.moveTo(epoch, "20:45");                                               // a second click changes nothing
        assertEquals("earlier_time", assertThrows(Refused.class, () -> s.moveTo(epoch, "20:30")).code);
        for (String wrong : new String[] {"20:50", "14:45", "06:15", "24:00", "9:00", "noon!", "", null}) {
            assertEquals(400, assertThrows(Refused.class, () -> s.moveTo(epoch, wrong)).status, "" + wrong);
        }
        assertEquals("2015-04-01T20:45:00+03:00", s.freeze().replayTime());
        s.moveTo(epoch, "00:15");                                               // past midnight is later, not earlier
        assertEquals("2015-04-02T00:15:00+03:00", s.freeze().replayTime());
        assertEquals("As of 00:15, forecast issued 00:00, rule v2.0", s.freeze().asOf());
        assertEquals("earlier_time", assertThrows(Refused.class, () -> s.moveTo(epoch, "23:45")).code);
        s.moveTo(epoch, "06:00");
        assertEquals("2015-04-02T06:00:00+03:00", s.freeze().replayTime());
    }

    @Test
    void aResetStartsANewEpochAndALateClickDoesNotMoveIt() {
        ReplaySession s = advisor(GOOD).session();
        long before = s.state().epoch();
        s.moveTo(before, "20:00");
        assertEquals(before + 1, s.reset(before).epoch());
        assertEquals("stale_session", assertThrows(Refused.class, () -> s.reset(before)).code, "a second click");
        assertEquals("stale_session", assertThrows(Refused.class, () -> s.moveTo(before, "20:15")).code);
        assertEquals("2015-04-01T15:00:00+03:00", s.freeze().replayTime());
    }

    @Test
    void aRestartHasAHigherEpoch() throws InterruptedException {
        ReplaySession first = advisor(GOOD).session();
        long last = first.reset(first.state().epoch()).epoch();
        Thread.sleep(5);
        assertTrue(advisor(GOOD).session().state().epoch() > last);
    }

    @Test
    void anAnswerKeepsItsSnapshotWhenTheClockMoves() {
        Advisor a = advisor(GOOD);
        ReplaySession s = a.session();
        s.moveTo(s.state().epoch(), "20:00");
        Answer answer = new Answer(JSON, s, GOOD, s.freeze());
        answer.call("flight_risk_score", FLIGHT);
        s.moveTo(s.state().epoch(), "21:00");
        answer.call("flight_options", FLIGHT);
        ArrayNode calls = answer.finish();
        assertEquals(Set.of("2015-04-01T20:00:00+03:00 2015-04-01T18:00:00+03:00"), moments(calls));
        assertEquals("As of 20:00, forecast issued 18:00, rule v2.0", answer.snapshot().asOf());
        assertEquals("e2", calls.at("/1/result/evidence/0/evidence_id").textValue());
    }

    @Test
    void anAnswerThatWasRunningAtAResetIsDropped() {
        ReplaySession s = advisor(GOOD).session();
        Answer answer = new Answer(JSON, s, GOOD, s.freeze());
        answer.call("flight_risk_score", FLIGHT);
        s.reset(s.state().epoch());
        assertEquals("stale_session", assertThrows(Refused.class, answer::finish).code);
    }

    @Test
    void aResultOfAnotherSnapshotToolOrNumberIsRefused() {
        List<Consumer<ObjectNode>> wrong = List.of(
                r -> ((ObjectNode) r.get("snapshot")).put("replay_time", "2015-04-01T15:15:00+03:00"),
                r -> ((ObjectNode) r.get("snapshot")).put("forecast_issue", "2015-04-01T18:00:00+03:00"),
                r -> ((ObjectNode) r.get("snapshot")).put("rule_version", "2.1"),
                r -> ((ObjectNode) r.get("snapshot")).put("session_epoch", 7),
                r -> ((ObjectNode) r.get("snapshot")).put("request_id", "of someone else"),
                r -> r.remove("snapshot"),
                r -> r.put("tool", "flight_options"),
                r -> r.remove("evidence"),
                r -> ((ObjectNode) r.at("/evidence/0")).put("evidence_id", "e7"));
        for (int i = 0; i < wrong.size(); i++) {
            ToolServer t = tools(wrong.get(i));
            ReplaySession s = advisor(GOOD).session();
            Answer answer = new Answer(JSON, s, t, s.freeze());
            assertEquals("wrong_result", assertThrows(Refused.class, () -> answer.call("flight_risk_score", FLIGHT), "case " + i).code);
        }
    }

    @Test
    void aFixedViewDoesNotFollowOrMoveTheClock() {
        Advisor a = advisor(GOOD);
        ObjectNode view = a.view("20:00", "2.1");
        assertEquals("As of 20:00, forecast issued 18:00, rule v2.1", view.get("as_of").textValue());
        assertTrue(view.get("fixed").booleanValue());
        assertEquals("As of 15:00, forecast issued 15:00, rule v2.0", a.view(null, null).get("as_of").textValue());
        assertEquals(400, assertThrows(Refused.class, () -> a.view("20:00", "9.9")).status);
    }

    /** Two viewers ask all the time while the presenter moves the clock and resets. */
    @Test
    void viewersNeverSeeAMixOfTwoMoments() throws Exception {
        Advisor a = advisor(tools(r -> Thread.yield()));
        a.session();
        ExecutorService pool = Executors.newFixedThreadPool(3);
        try {
            List<Future<int[]>> viewers = new ArrayList<>();
            for (int v = 0; v < 2; v++) {
                Callable<int[]> viewer = () -> {
                    int whole = 0, dropped = 0;
                    Set<String> seen = new HashSet<>();
                    while (whole < 2000 || dropped == 0) {
                        try {
                            ObjectNode view = a.view(null, null);
                            Set<String> moments = moments(view.get("calls"));
                            assertEquals(1, moments.size(), "one view, one moment");
                            assertEquals(view.at("/snapshot/replay_time").textValue() + " " + view.at("/snapshot/forecast_issue").textValue(), moments.iterator().next());
                            seen.addAll(moments);
                            whole++;
                        } catch (Refused e) {
                            assertEquals("stale_session", e.code);
                            dropped++;
                        }
                    }
                    return new int[] {seen.size(), dropped};
                };
                viewers.add(pool.submit(viewer));
            }
            Future<?> presenter = pool.submit(() -> {
                ReplaySession s = a.session();
                for (int i = 0; !viewers.stream().allMatch(Future::isDone); i++) {
                    if (i % 61 == 60) {
                        s.reset(s.state().epoch());
                    } else {
                        s.moveTo(s.state().epoch(), "%02d:%02d".formatted((15 + (i % 61 + 1) / 4) % 24, (i % 61 + 1) % 4 * 15));
                    }
                    java.util.concurrent.locks.LockSupport.parkNanos(100_000);   // so that some views end between two resets
                }
            });
            for (Future<int[]> v : viewers) {
                assertNotEquals(1, v.get()[0], "the clock moved while the viewers looked");
            }
            presenter.get();
        } finally {
            pool.shutdownNow();
        }
    }

    private static Set<String> moments(JsonNode calls) {
        Set<String> out = new HashSet<>();
        for (JsonNode c : calls) {
            for (String part : new String[] {"request", "result"}) {
                JsonNode s = c.get(part).get("snapshot");
                out.add(s.get("replay_time").textValue() + " " + s.get("forecast_issue").textValue());
            }
        }
        return out;
    }

    private static JsonNode read(String text) {
        try {
            return JSON.readTree(text);
        } catch (com.fasterxml.jackson.core.JsonProcessingException e) {
            throw new IllegalStateException(e);
        }
    }
}
