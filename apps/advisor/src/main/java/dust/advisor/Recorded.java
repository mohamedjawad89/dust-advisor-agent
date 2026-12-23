package dust.advisor;

import java.io.IOException;
import java.io.InputStream;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.ArrayList;
import java.util.List;
import java.util.Optional;

import org.jboss.logging.Logger;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;

/**
 * Answers that a model gave earlier, for the time when no model answers. A recording holds the tool calls and the text of the
 * model with its references, and no values: the tools are called again and the text goes through the check again. So a
 * recording can never show a number that the tools do not give now.
 */
final class Recorded {
    /** calls: tool and arguments, in the order of the recording, so that the references fit. */
    record Entry(String question, String scenarioVersion, String replayTime, String ruleVersion, String model, String modelInReply, JsonNode calls, String text) {
        boolean namesItsSubjects() {
            for (JsonNode c : calls) {
                for (String about : List.of("flight", "aircraft_or_flight")) {
                    JsonNode one = c.path("arguments").path(about);
                    if (one.isTextual() && !question.contains(one.textValue())) {
                        return false;
                    }
                }
            }
            return true;
        }
    }

    private static final Logger LOG = Logger.getLogger(Recorded.class);
    private final List<Entry> entries = new ArrayList<>();

    Recorded(JsonNode all) {
        for (JsonNode n : all.required("answers")) {
            if (n.required("calls").size() > Assistant.CALLS) {
                throw new IllegalStateException("a recorded answer has more tool calls than a model may make");
            }
            entries.add(new Entry(n.required("question").textValue(), n.required("scenario_version").textValue(), n.required("replay_time").textValue(), n.required("rule_version").textValue(),
                    n.required("model").textValue(), n.required("model_in_reply").textValue(), n.required("calls"), n.required("text").textValue()));
        }
    }

    /** From a file, or the recordings that are built in. */
    static Recorded read(ObjectMapper json, Optional<String> file) {
        try (InputStream in = file.isPresent() ? Files.newInputStream(Path.of(file.get())) : Recorded.class.getResourceAsStream("/recorded-answers.json")) {
            return new Recorded(json.readTree(in));
        } catch (IOException e) {
            throw new IllegalStateException("the recorded answers cannot be read", e);
        }
    }

    /**
     * The recording for this question at this moment, or null. All four must be the same: question, scenario version, replay
     * time and rule version. With a selected flight the question must also name every flight and aircraft that the recording looks at:
     * "this flight" would be another one each time.
     */
    private Entry find(String question, String flight, Snapshot s) {
        return entries.stream().filter(e -> (flight == null || e.namesItsSubjects()) && e.question.equals(question.strip()) && e.scenarioVersion.equals(s.scenarioVersion()) && e.replayTime.equals(s.replayTime())
                && e.ruleVersion.equals(s.ruleVersion())).findFirst().orElse(null);
    }

    /** What to show instead of an answer that failed: a recording if there is one that fits and still passes the check. */
    Assistant.Outcome instead(Assistant.Outcome failed, String question, String flight, AnswerCheck check, Answer answer, Trace trace) throws InterruptedException {
        Entry e = find(question, flight, answer.snapshot());
        if (e == null) {
            return failed;
        }
        for (JsonNode c : e.calls) {
            if (Thread.interrupted()) {
                throw new InterruptedException();   // the time is over
            }
            long start = trace.now();
            JsonNode result = answer.call(c.required("tool").textValue(), c.required("arguments").deepCopy());
            trace.tool(c.get("tool").textValue(), start, result, c.get("arguments"));
        }
        long start = trace.now();
        AnswerCheck.Result r = check.check(e.text, answer.evidence(), answer.options());
        trace.check(start, r);
        if (r.problem() != null) {
            LOG.warn("a recorded answer does not pass the check any more, so it is not shown");
            return failed;
        }
        return new Assistant.Outcome(Assistant.Kind.RECORDED, e.model, e.modelInReply, r.parts(), answer, failed.failures(), failed.rounds(), failed.toolCalls());
    }
}
