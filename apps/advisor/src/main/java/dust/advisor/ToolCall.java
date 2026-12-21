package dust.advisor;

import java.util.HashSet;
import java.util.Set;
import java.util.regex.Pattern;

import com.fasterxml.jackson.core.JsonParser;
import com.fasterxml.jackson.core.JsonProcessingException;
import com.fasterxml.jackson.databind.DeserializationFeature;
import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;

/** A tool call that a model asked for. problem says what is wrong with it, for the model, or is null. It repeats nothing the model wrote. */
record ToolCall(String id, String tool, String arguments, JsonNode parsed, String problem) {
    private static final ObjectMapper STRICT = new ObjectMapper().enable(DeserializationFeature.FAIL_ON_TRAILING_TOKENS).enable(JsonParser.Feature.STRICT_DUPLICATE_DETECTION);

    static ToolCall of(String id, String tool, String arguments) {
        JsonNode schema = null, parsed = null;
        for (JsonNode t : Evidence.TOOLS) {
            schema = t.path("name").asText().equals(tool) ? t.get("arguments") : schema;
        }
        String problem = schema == null ? "there is no such tool" : null;
        if (problem == null) {
            try {
                parsed = STRICT.readTree(arguments);
                problem = object(schema, parsed);
            } catch (JsonProcessingException e) {
                problem = "the arguments are not valid JSON";
            }
        }
        return new ToolCall(id, tool, arguments, parsed, problem);
    }

    private static String object(JsonNode schema, JsonNode value) {
        JsonNode properties = schema.get("properties");
        Set<String> names = new HashSet<>();
        properties.fieldNames().forEachRemaining(names::add);
        if (value == null || !value.isObject()) {
            return "the arguments must be a JSON object";
        }
        for (var i = value.fieldNames(); i.hasNext();) {
            if (!names.contains(i.next())) {
                return "this tool takes no other arguments than: " + String.join(", ", names);
            }
        }
        for (JsonNode r : schema.path("required")) {
            if (!value.has(r.asText())) {
                return "the argument " + r.asText() + " is missing";
            }
        }
        for (String name : names) {
            if (value.has(name) && !fits(properties.get(name), value.get(name))) {
                return "the argument " + name + " has a value that is not allowed. See the description of the tool";
            }
        }
        return null;
    }

    /** The few rules that contracts/tools.json uses. A test looks for any others. */
    private static boolean fits(JsonNode rule, JsonNode value) {
        if (rule.has("enum")) {
            for (JsonNode one : rule.get("enum")) {
                if (one.equals(value)) {
                    return true;
                }
            }
            return false;
        }
        if (rule.path("type").asText().equals("array")) {
            Set<JsonNode> seen = new HashSet<>();
            boolean good = value.isArray() && value.size() >= rule.path("minItems").asInt(0) && value.size() <= rule.path("maxItems").asInt(Integer.MAX_VALUE);
            for (JsonNode one : value) {
                good &= fits(rule.get("items"), one) && (seen.add(one) || !rule.path("uniqueItems").asBoolean());
            }
            return good;
        }
        if (!rule.path("type").asText().equals("string") || !value.isTextual()) {
            return false;
        }
        String text = value.textValue();
        int length = text.codePointCount(0, text.length());
        return length >= rule.path("minLength").asInt(0) && length <= rule.path("maxLength").asInt(Integer.MAX_VALUE)
                && (!rule.has("pattern") || Pattern.compile(rule.get("pattern").asText()).matcher(text).find() && !text.contains("\n"));
    }
}
