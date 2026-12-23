package dust.advisor;

import java.math.BigDecimal;
import java.math.RoundingMode;
import java.time.OffsetDateTime;
import java.time.format.DateTimeParseException;
import java.util.ArrayList;
import java.util.HashMap;
import java.util.HashSet;
import java.util.List;
import java.util.Map;
import java.util.Set;

import com.fasterxml.jackson.databind.JsonNode;

/** One value of a tool result, as the check of an answer needs it. Text is what the screen shows, null when the value is missing. */
record Evidence(String id, String subjectType, String subject, String airport, String field, String unit, JsonNode value, String validTime, String text) {
    /** contracts/tools.json: the names, descriptions and arguments for the model, and the fields that a result may carry. */
    static final JsonNode TOOLS = Contract.read("tools.json").required("tools");
    private static final Map<String, JsonNode> FIELDS = fields();

    boolean is(String... fields) {
        return List.of(fields).contains(field);
    }

    boolean isTrue() {
        return value.isBoolean() && value.booleanValue();
    }

    /**
     * The values of the result of a call. Refuses a result that does not have the form of the contract, that is not the answer
     * to this call, or that rests on another forecast or rule. Whether a value is right is up to the tool server.
     */
    static List<Evidence> of(JsonNode request, JsonNode result) {
        JsonNode snapshot = request.get("snapshot"), asked = request.get("arguments");
        String tool = request.path("tool").asText();
        if (!Contract.fits("toolResult", result) || !result.get("snapshot").equals(snapshot) || !result.get("tool").asText().equals(tool)) {
            throw wrong();
        }
        Set<String> wanted = new HashSet<>();
        List.of("flight", "airport", "aircraft_or_flight").forEach(k -> wanted.add(asked.path(k).asText()));
        asked.path("airports").forEach(a -> wanted.add(a.asText()));
        // asked by flight, the exposure is about the aircraft that the result names for that flight
        String aircraft = result.at("/evidence/0/field").asText().equals("aircraft") ? result.at("/evidence/0/value").asText() : asked.path("aircraft_or_flight").asText();
        List<Evidence> out = new ArrayList<>();
        Set<String> seen = new HashSet<>();
        int next = request.get("first_evidence_id").intValue();
        for (JsonNode e : result.get("evidence")) {
            JsonNode field = FIELDS.get(tool + "/" + e.get("field").asText()), value = e.get("value"), source = e.get("source");
            String unit = e.get("unit").asText(), subjectType = e.at("/subject/type").asText(), subject = e.at("/subject/id").asText();
            if (field == null || !unit.equals(field.path("unit").asText()) || !subjectType.equals(field.path("subject").asText()) || !source.get("type").equals(field.get("source"))
                    || field.has("airport") != e.has("airport") || !(subjectType.equals("manual") || (subjectType.equals("aircraft") ? aircraft.equals(subject) : wanted.contains(subject))) || !seen.add(subject + "/" + e.get("field").asText())
                    || !e.get("evidence_id").asText().equals("e" + next++)
                    // the contract says which kind of source has these; one that is there has to match
                    || source.has("issue") && !source.get("issue").equals(snapshot.get("forecast_issue")) || source.has("rule") && !source.get("rule").asText().startsWith(tool.equals("gust_front_alert") ? "gust-front-" : "exposure-")
                    || source.has("rule_version") && !source.get("rule_version").equals(snapshot.get("rule_version"))) {
                throw wrong();
            }
            out.add(new Evidence(e.get("evidence_id").asText(), subjectType, subject, e.path("airport").textValue(), field.path("field").asText(), unit, value, e.get("valid_time").textValue(),
                    value.isNull() ? null : print(value, unit, field.path("decimals").asInt())));
        }
        return out;
    }

    /** What flight_options says for a flight: each option with the reason why it is not available, or "" when it is. Empty for any other result. */
    static Map<String, Map<String, String>> options(JsonNode request, JsonNode result) {
        if (!result.has("options")) {
            return Map.of();
        }
        Map<String, String> all = new HashMap<>();
        result.get("options").forEach(o -> all.put(o.get("option").asText(), o.get("available").booleanValue() ? "" : o.path("reason").asText("unknown")));
        return Map.of(request.at("/arguments/flight").asText(), all);
    }

    /** Rounding, unit and form are decided here and nowhere else. */
    private static String print(JsonNode value, String unit, int decimals) {
        if (value.isTextual() && value.textValue().isBlank()) {
            throw wrong();
        }
        if (unit.equals("time")) {
            try {
                return OffsetDateTime.parse(value.textValue()).toLocalTime().toString().substring(0, 5);
            } catch (DateTimeParseException e) {
                throw wrong();
            }
        }
        return switch (unit) {
            case "flag" -> value.booleanValue() ? "yes" : "no";
            case "text" -> value.textValue();
            default -> {
                BigDecimal n = value.decimalValue().setScale(decimals, RoundingMode.HALF_UP);
                yield n.toPlainString() + (unit.equals("dust_units") ? " sample dust units" : unit.equals("km") || unit.equals("kt") || unit.equals("min") ? " " + unit : "");
            }
        };
    }

    private static Refused wrong() {
        return new Refused(502, "wrong_result", "The tool server answered in another form than agreed.");
    }

    private static Map<String, JsonNode> fields() {
        Map<String, JsonNode> out = new HashMap<>();
        for (JsonNode t : TOOLS) {
            for (JsonNode f : t.required("fields")) {
                out.put(t.required("name").asText() + "/" + f.required("field").asText(), f);
            }
        }
        return out;
    }
}
