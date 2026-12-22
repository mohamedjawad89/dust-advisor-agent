package dust.advisor;

import java.util.ArrayList;
import java.util.List;
import java.util.Set;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.fasterxml.jackson.databind.node.ArrayNode;
import com.fasterxml.jackson.databind.node.ObjectNode;

/**
 * What happened during one question, step by step. A model can repeat the question, or a name in it, wherever it writes. So
 * only what is listed here gets in: the snapshot, names of our tools and of the sample flights, airports and aircraft, ids of evidence,
 * fixed words, our names of the models, and times. Never text of a person, a model or a provider. Times are milliseconds
 * from the start.
 */
final class Trace {
    /** kind: attempt (one model from start to end), model (one request), tool, check. */
    private record Step(String kind, String name, long start, long end, String result, List<String> about, List<String> evidence) {
    }

    private final long begin = System.nanoTime(), wall = System.currentTimeMillis();
    private final List<Step> steps = new ArrayList<>();
    private final Set<String> flights, airports, aircraft;

    Trace(Scenario scenario) {
        flights = Set.copyOf(scenario.flights());
        airports = Set.copyOf(scenario.airports());
        aircraft = Set.copyOf(scenario.aircraft());
    }

    long now() {
        return (System.nanoTime() - begin) / 1_000_000;
    }

    /** name and result are words of ours. */
    void step(String kind, String name, long start, String result) {
        add(kind, name, start, result, List.of(), List.of());
    }

    /** A call that ran, so its name is one of our tools. Of the arguments only sample flights, airports and aircraft are kept. */
    void tool(String name, long start, JsonNode result, JsonNode arguments) {
        List<String> about = new ArrayList<>(), evidence = new ArrayList<>();
        keep(about, arguments.path("flight"), flights);
        keep(about, arguments.path("airport"), airports);
        keep(about, arguments.path("aircraft_or_flight"), flights);
        keep(about, arguments.path("aircraft_or_flight"), aircraft);
        arguments.path("airports").forEach(a -> keep(about, a, airports));
        result.path("evidence").forEach(e -> evidence.add(e.path("evidence_id").asText()));
        add("tool", name, start, result.path("status").asText(), about, evidence);
    }

    /** evidence is what an accepted answer cites. */
    void check(long start, AnswerCheck.Result r) {
        add("check", "answer check", start, r.code(), List.of(), r.parts() == null ? List.of() : r.parts().stream().map(AnswerCheck.Part::evidence).filter(e -> e != null).distinct().toList());
    }

    private static void keep(List<String> to, JsonNode value, Set<String> known) {
        if (value.isTextual() && known.contains(value.textValue())) {
            to.add(value.textValue());
        }
    }

    private synchronized void add(String kind, String name, long start, String result, List<String> about, List<String> evidence) {
        steps.add(new Step(kind, name, start, now(), result, about, evidence));
    }

    /** o is null when the question ended without an outcome. outcome then says why. flight is one of the schedule, or null. */
    synchronized ObjectNode finish(ObjectMapper json, Snapshot snapshot, String flight, String outcome, Assistant.Outcome o) {
        ObjectNode out = json.createObjectNode().put("request_id", snapshot.requestId()).put("started", wall).put("took_ms", now()).put("outcome", outcome).put("selected_flight", flight);
        out.set("snapshot", json.valueToTree(snapshot));
        if (o != null) {
            out.put("model", o.model()).put("rounds", o.rounds()).put("tool_calls", o.toolCalls());
        }
        ArrayNode all = out.putArray("steps");
        for (Step s : steps) {
            ObjectNode n = all.addObject().put("kind", s.kind).put("name", s.name).put("start_ms", s.start).put("end_ms", s.end).put("result", s.result);
            if (!s.about.isEmpty()) {
                n.set("about", json.valueToTree(s.about));
            }
            if (!s.evidence.isEmpty()) {
                n.set("evidence", json.valueToTree(s.evidence));
            }
        }
        return out;
    }
}
