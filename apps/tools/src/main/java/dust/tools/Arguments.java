package dust.tools;

import java.util.HashSet;
import java.util.Set;
import java.util.regex.Pattern;

import com.fasterxml.jackson.databind.JsonNode;

/** Checks what the model wrote against the argument schema in contracts/tools.json. */
final class Arguments {
    private static final Set<String> KNOWN = Set.of("type", "additionalProperties", "required", "properties", "enum", "items", "minItems", "maxItems",
            "uniqueItems", "pattern", "minLength", "maxLength", "description");

    private Arguments() {
    }

    /** What is wrong, in words that name only the argument, or null. */
    static String problem(JsonNode schema, JsonNode v, String name) {
        schema.fieldNames().forEachRemaining(k -> {
            if (!KNOWN.contains(k)) {
                throw new IllegalStateException("schema keyword not supported: " + k);
            }
        });
        String type = schema.path("type").asText("string");
        boolean fits = switch (type) {
            case "object" -> v.isObject();
            case "array" -> v.isArray();
            case "string" -> v.isTextual();
            default -> throw new IllegalStateException("schema type not supported: " + type);
        };
        if (!fits) {
            return name + " must be of type " + type;
        }
        if (schema.has("enum")) {
            boolean found = false;
            for (JsonNode e : schema.get("enum")) {
                found |= e.equals(v);
            }
            if (!found) {
                return name + " is not one of the allowed values";
            }
        }
        if (v.isTextual()) {
            int length = v.textValue().codePointCount(0, v.textValue().length());
            if (length < schema.path("minLength").asInt(0) || length > schema.path("maxLength").asInt(Integer.MAX_VALUE)) {
                return name + " has the wrong length";
            }
            if (schema.has("pattern") && !Pattern.matches(schema.get("pattern").textValue(), v.textValue())) {
                return name + " has the wrong form";
            }
        }
        if (v.isArray()) {
            if (v.size() < schema.path("minItems").asInt(0) || v.size() > schema.path("maxItems").asInt(Integer.MAX_VALUE)) {
                return name + " has the wrong number of items";
            }
            Set<JsonNode> seen = new HashSet<>();
            for (JsonNode item : v) {
                String p = problem(schema.path("items"), item, "an item of " + name);
                if (p != null) {
                    return p;
                }
                if (!seen.add(item) && schema.path("uniqueItems").asBoolean()) {
                    return name + " has an item twice";
                }
            }
        }
        if (v.isObject()) {
            for (JsonNode r : schema.path("required")) {
                if (!v.has(r.textValue())) {
                    return "argument " + r.textValue() + " is missing";
                }
            }
            for (var e : v.properties()) {
                JsonNode s = schema.path("properties").get(e.getKey());
                if (s == null) {
                    return "there is an argument this tool does not have";
                }
                String p = problem(s, e.getValue(), "argument " + e.getKey());
                if (p != null) {
                    return p;
                }
            }
        }
        return null;
    }
}
