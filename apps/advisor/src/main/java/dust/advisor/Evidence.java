package dust.advisor;

import java.io.IOException;
import java.io.InputStream;
import java.io.UncheckedIOException;
import java.math.BigDecimal;
import java.math.RoundingMode;
import java.time.OffsetDateTime;
import java.time.format.DateTimeParseException;
import java.util.ArrayList;
import java.util.HashMap;
import java.util.List;
import java.util.Map;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;

/** One value of a tool result, as the check of an answer needs it. Text is what the screen shows, null when the value is missing. */
record Evidence(String id, String subjectType, String subject, String airport, String field, String unit, JsonNode value, String validTime, String text) {
    /** contracts/tools.json: the names, descriptions and arguments for the model, and the fields that a result may carry. */
    static final JsonNode TOOLS = tools();
    private static final Map<String, JsonNode> FIELDS = fields();

    boolean is(String... fields) {
        return List.of(fields).contains(field);
    }

    boolean isTrue() {
        return value.isBoolean() && value.booleanValue();
    }

    /** The values of a tool result. Refuses a result that does not have the form of the contract, or that rests on another forecast or rule. */
    static List<Evidence> of(String tool, JsonNode result, Snapshot snapshot) {
        List<Evidence> out = new ArrayList<>();
        for (JsonNode e : result.path("evidence")) {
            JsonNode field = FIELDS.get(tool + "/" + e.path("field").asText()), value = e.path("value"), source = e.path("source");
            String unit = e.path("unit").asText(), subjectType = e.path("subject").path("type").asText(), subject = e.path("subject").path("id").asText();
            if (field == null || !unit.equals(field.path("unit").asText()) || !subjectType.equals(field.path("subject").asText()) || subject.isEmpty()
                    || !source.path("type").asText().equals(field.path("source").asText())
                    || source.has("issue") && !snapshot.forecastIssue().equals(source.get("issue").asText())
                    || source.has("rule_version") && !snapshot.ruleVersion().equals(source.get("rule_version").asText())
                    || value.isMissingNode() || value.isNull() && !e.path("missing_reason").isTextual()) {
                throw wrong();
            }
            out.add(new Evidence(e.path("evidence_id").asText(), subjectType, subject, e.path("airport").textValue(), field.path("field").asText(), unit, value, e.path("valid_time").textValue(),
                    value.isNull() ? null : print(value, unit, field.path("decimals").asInt())));
        }
        return out;
    }

    /** Rounding, unit and form are decided here and nowhere else. */
    private static String print(JsonNode value, String unit, int decimals) {
        boolean good = switch (unit) {
            case "flag" -> value.isBoolean();
            case "time", "text" -> value.isTextual() && !value.textValue().isBlank();
            default -> value.isNumber();
        };
        if (!good) {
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
                yield n.toPlainString() + (unit.equals("km") || unit.equals("kt") || unit.equals("min") ? " " + unit : "");
            }
        };
    }

    private static Refused wrong() {
        return new Refused(502, "wrong_result", "The tool server answered in another form than agreed.");
    }

    private static JsonNode tools() {
        try (InputStream in = Evidence.class.getResourceAsStream("/data/tools.json")) {
            return new ObjectMapper().readTree(in).required("tools");
        } catch (IOException e) {
            throw new UncheckedIOException(e);
        }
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
