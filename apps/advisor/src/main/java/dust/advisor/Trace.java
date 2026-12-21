package dust.advisor;

import java.util.ArrayList;
import java.util.List;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.fasterxml.jackson.databind.node.ArrayNode;
import com.fasterxml.jackson.databind.node.ObjectNode;

/**
 * What happened during one question, step by step. It holds the snapshot, the models, the tool calls and the check. It never
 * holds a key, a name of a person, the question or the text of an answer. Times are milliseconds from the start.
 */
final class Trace {
    /** kind: attempt (one model from start to end), model (one request), tool, check. */
    private record Step(String kind, String name, long start, long end, String result, JsonNode arguments) {
    }

    private final long begin = System.nanoTime(), wall = System.currentTimeMillis();
    private final List<Step> steps = new ArrayList<>();

    long now() {
        return (System.nanoTime() - begin) / 1_000_000;
    }

    /** arguments may be null. result is a fixed word, or for a check also its reason. */
    synchronized void step(String kind, String name, long start, String result, JsonNode arguments) {
        steps.add(new Step(kind, name, start, now(), result, arguments));
    }

    /** o is null when the question ended without an outcome. outcome then says why. */
    synchronized ObjectNode finish(ObjectMapper json, Snapshot snapshot, String flight, String outcome, Assistant.Outcome o) {
        ObjectNode out = json.createObjectNode().put("request_id", snapshot.requestId()).put("started", wall).put("took_ms", now()).put("outcome", outcome).put("selected_flight", flight);
        out.set("snapshot", json.valueToTree(snapshot));
        if (o != null) {
            out.put("model", o.model()).put("model_in_reply", o.modelInReply()).put("rounds", o.rounds()).put("tool_calls", o.toolCalls());
        }
        ArrayNode all = out.putArray("steps");
        for (Step s : steps) {
            ObjectNode n = all.addObject().put("kind", s.kind).put("name", s.name).put("start_ms", s.start).put("end_ms", s.end).put("result", s.result);
            if (s.arguments != null) {
                ObjectNode a = s.arguments.deepCopy();
                if (a.has("query")) {
                    a.put("query", "not kept");   // words of the model, which may be those of the question
                }
                n.set("arguments", a);
            }
        }
        return out;
    }
}
