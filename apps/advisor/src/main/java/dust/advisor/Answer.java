package dust.advisor;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.fasterxml.jackson.databind.node.ArrayNode;
import com.fasterxml.jackson.databind.node.ObjectNode;

/**
 * The tool calls of one answer. They all use the snapshot frozen at the start and run one after another, so evidence
 * ids count up and never repeat. Used by one thread. A result of any other snapshot is refused.
 */
final class Answer {
    private final ObjectMapper json;
    private final ReplaySession session;
    private final ToolServer tools;
    private final Snapshot snapshot;
    private final JsonNode sent;
    private final ArrayNode calls;
    private int next = 1;

    Answer(ObjectMapper json, ReplaySession session, ToolServer tools, Snapshot snapshot) {
        this.json = json;
        this.session = session;
        this.tools = tools;
        this.snapshot = snapshot;
        sent = json.valueToTree(snapshot);
        calls = json.createArrayNode();
    }

    Snapshot snapshot() {
        return snapshot;
    }

    /** Runs one tool and returns its result, still with the snapshot in it: take that out before a model sees it. */
    JsonNode call(String tool, JsonNode arguments) {
        ObjectNode request = json.createObjectNode();
        request.set("snapshot", sent.deepCopy());
        request.put("tool", tool).put("first_evidence_id", next);
        request.set("arguments", arguments);
        JsonNode result = tools.call(request);
        if (!sent.equals(result.path("snapshot")) || !tool.equals(result.path("tool").textValue()) || !result.path("evidence").isArray()) {
            throw new Refused(502, "wrong_result", "The tool server answered for something else.");
        }
        for (JsonNode e : result.path("evidence")) {
            if (!("e" + next).equals(e.path("evidence_id").textValue())) {
                throw new Refused(502, "wrong_result", "The tool server numbered its evidence wrongly.");
            }
            next++;
        }
        calls.addObject().<ObjectNode>set("request", request).set("result", result);
        return result;
    }

    /** All calls so far, in order. Ask this last: it refuses when the replay was reset since the start. */
    ArrayNode finish() {
        if (!session.isCurrent(snapshot)) {
            throw Refused.stale();
        }
        return calls;
    }
}
