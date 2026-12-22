package dust.tools;

import java.math.BigDecimal;
import java.time.OffsetDateTime;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.node.ArrayNode;
import com.fasterxml.jackson.databind.node.JsonNodeFactory;
import com.fasterxml.jackson.databind.node.ObjectNode;

import dust.tools.SampleDay.Reading;

/** The evidence of one result, numbered from the first id the request gives. Unit and source come from tools.json. */
final class Evidence {
    private static final JsonNodeFactory JSON = JsonNodeFactory.instance;
    final ArrayNode items = JSON.arrayNode();
    private final Map<String, String> ids = new LinkedHashMap<>();
    private final Map<String, JsonNode> fields = new LinkedHashMap<>();
    private final String issue, ruleVersion, sampleRule;
    private final int first;

    Evidence(JsonNode tool, String issue, String ruleVersion, String sampleRule, int first) {
        tool.path("fields").forEach(f -> fields.put(f.path("field").textValue(), f));
        this.issue = issue;
        this.ruleVersion = ruleVersion;
        this.sampleRule = sampleRule;
        this.first = first;
    }

    void add(String subject, String field, Object value, OffsetDateTime time) {
        add(subject, null, field, value, time, null);
    }

    void missing(String subject, String airport, String field, String reason) {
        add(subject, airport, field, null, null, reason);
    }

    /** A table value about an airport, or about a flight at an airport. */
    void reading(String subject, String airport, String field, Reading r) {
        add(subject, airport, field, r.value(), r.time(), r.missing());
    }

    /** Whether a visibility is below the sample minimum. Missing visibility gives a missing flag, not false. */
    void below(String subject, String airport, String field, Reading visibility, BigDecimal minimum) {
        Boolean below = visibility.value() == null ? null : visibility.value().compareTo(minimum) < 0;
        add(subject, airport, field, below, visibility.time(), visibility.missing());
    }

    void add(String subject, String airport, String field, Object value, OffsetDateTime time, String reason) {
        JsonNode spec = fields.get(field);
        if (spec == null || value == null == (reason == null)) {
            throw new IllegalStateException(field + ": not a field of this tool, or neither a value nor a reason");
        }
        ObjectNode e = items.addObject();
        String id = "e" + (first + items.size() - 1), unit = spec.path("unit").textValue(), source = spec.path("source").textValue();
        e.put("evidence_id", id);
        e.putObject("subject").put("type", spec.path("subject").textValue()).put("id", subject);
        if (airport != null) {
            e.put("airport", airport);
        }
        e.put("field", field);
        e.set("value", node(value, unit));
        e.put("unit", unit);
        e.put("valid_time", time == null ? null : SampleDay.text(time));
        ObjectNode s = e.putObject("source").put("type", source);
        switch (source) {
            case "forecast" -> s.put("issue", issue);
            case "rule" -> s.put("issue", issue).put("rule_version", ruleVersion);
            case "sample_rule" -> {
                s.put("rule", sampleRule);
                if (sampleRule.startsWith("gust-front-")) {                       // the exposure rule reads reports, not a forecast
                    s.put("issue", issue);
                }
            }
            case "manual" -> s.put("section", subject);
            default -> {
            }
        }
        if (value == null) {
            e.put("missing_reason", reason);
        }
        ids.put(field, id);
    }

    /** The ids of these fields, leaving out those that this result does not have. */
    ArrayNode idsOf(List<String> names) {
        ArrayNode out = JSON.arrayNode();
        names.stream().filter(ids::containsKey).forEach(n -> out.add(ids.get(n)));
        return out;
    }

    private static JsonNode node(Object value, String unit) {
        return switch (value) {
            case null -> JSON.nullNode();
            case Ratio r -> JSON.numberNode(r.rounded(4));
            case BigDecimal d -> unit.equals("kt") ? JSON.numberNode(d.intValueExact()) : JSON.numberNode(d);
            case Integer i -> JSON.numberNode(i);
            case Boolean b -> JSON.booleanNode(b);
            case OffsetDateTime t -> JSON.textNode(SampleDay.text(t));
            default -> JSON.textNode((String) value);
        };
    }
}
