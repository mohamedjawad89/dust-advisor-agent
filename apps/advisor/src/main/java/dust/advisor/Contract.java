package dust.advisor;

import java.io.IOException;
import java.io.InputStream;
import java.io.UncheckedIOException;
import java.math.BigDecimal;
import java.util.HashSet;
import java.util.List;
import java.util.Map;
import java.util.Set;
import java.util.concurrent.ConcurrentHashMap;
import java.util.regex.Pattern;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;

/** contracts/advisor.schema.json, checked with the rules that contracts/check.py knows. A rule it does not know is an error, not a pass. */
final class Contract {
    private static final Set<String> KNOWN = Set.of("$ref", "$defs", "$schema", "$id", "title", "description", "type", "enum", "const", "required", "properties", "additionalProperties", "items", "minItems",
            "maxItems", "uniqueItems", "pattern", "minLength", "maxLength", "minimum", "maximum", "anyOf", "allOf", "if", "then", "else");
    private static final Map<String, Pattern> PATTERNS = new ConcurrentHashMap<>();
    private static final JsonNode DEFINITIONS = read("advisor.schema.json").required("$defs");

    private Contract() {
    }

    /** Whether a value has the form of a definition, such as toolResult. */
    static boolean fits(String definition, JsonNode value) {
        return fits(DEFINITIONS.required(definition), value);
    }

    static JsonNode read(String file) {
        try (InputStream in = Contract.class.getResourceAsStream("/data/" + file)) {
            return new ObjectMapper().readTree(in);
        } catch (IOException e) {
            throw new UncheckedIOException(e);
        }
    }

    static boolean fits(JsonNode rule, JsonNode v) {
        if (rule.isBoolean()) {
            return rule.booleanValue();
        }
        rule.fieldNames().forEachRemaining(k -> {
            if (!KNOWN.contains(k)) {
                throw new IllegalStateException("schema keyword not supported: " + k);
            }
        });
        if (rule.has("$ref")) {
            String ref = rule.get("$ref").asText();
            if (!fits(ref.substring(ref.lastIndexOf('/') + 1), v)) {
                return false;
            }
        }
        if (rule.has("type") && !any(rule.get("type").isArray() ? rule.get("type") : List.of(rule.get("type")), t -> isA(t.asText(), v)) || rule.has("enum") && !any(rule.get("enum"), v::equals)
                || rule.has("const") && !rule.get("const").equals(v)) {
            return false;
        }
        if (v.isTextual()) {
            String text = v.textValue();
            if (rule.has("pattern") && !PATTERNS.computeIfAbsent(rule.get("pattern").asText(), Pattern::compile).matcher(text).find() || !inside(rule, "Length", text.codePointCount(0, text.length()))) {
                return false;
            }
        }
        if (v.isNumber()) {
            BigDecimal n = v.decimalValue();
            if (rule.has("minimum") && n.compareTo(rule.get("minimum").decimalValue()) < 0 || rule.has("maximum") && n.compareTo(rule.get("maximum").decimalValue()) > 0) {
                return false;
            }
        }
        if (v.isArray()) {
            Set<JsonNode> seen = new HashSet<>();
            for (JsonNode one : v) {
                if (!seen.add(one) && rule.path("uniqueItems").asBoolean() || rule.has("items") && !fits(rule.get("items"), one)) {
                    return false;
                }
            }
            if (!inside(rule, "Items", v.size())) {
                return false;
            }
        }
        if (v.isObject()) {
            for (JsonNode name : rule.path("required")) {
                if (!v.has(name.asText())) {
                    return false;
                }
            }
            for (var i = v.fields(); i.hasNext();) {
                var e = i.next();
                JsonNode own = rule.path("properties").path(e.getKey()), one = own.isMissingNode() ? rule.path("additionalProperties") : own;
                if (!one.isMissingNode() && !fits(one, e.getValue())) {
                    return false;
                }
            }
        }
        if (rule.has("anyOf") && !any(rule.get("anyOf"), r -> fits(r, v)) || any(rule.path("allOf"), r -> !fits(r, v))) {
            return false;
        }
        if (rule.has("if")) {
            JsonNode next = rule.path(fits(rule.get("if"), v) ? "then" : "else");
            return next.isMissingNode() || fits(next, v);
        }
        return true;
    }

    private static boolean isA(String type, JsonNode v) {
        return switch (type) {
            case "object" -> v.isObject();
            case "array" -> v.isArray();
            case "string" -> v.isTextual();
            case "boolean" -> v.isBoolean();
            case "null" -> v.isNull();
            case "number" -> v.isNumber();
            case "integer" -> v.isIntegralNumber();
            default -> throw new IllegalStateException("schema type not supported: " + type);
        };
    }

    private static boolean inside(JsonNode rule, String what, int n) {
        return n >= rule.path("min" + what).asInt(0) && n <= rule.path("max" + what).asInt(Integer.MAX_VALUE);
    }

    private static boolean any(Iterable<JsonNode> all, java.util.function.Predicate<JsonNode> which) {
        for (JsonNode one : all) {
            if (which.test(one)) {
                return true;
            }
        }
        return false;
    }
}
