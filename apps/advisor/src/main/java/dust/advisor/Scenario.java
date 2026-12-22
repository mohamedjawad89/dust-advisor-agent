package dust.advisor;

import java.time.OffsetDateTime;
import java.time.format.DateTimeFormatter;
import java.util.ArrayList;
import java.util.List;

import com.fasterxml.jackson.databind.JsonNode;

/** The frame of the sample storm, as the tool server describes it. */
record Scenario(JsonNode raw, String id, String version, OffsetDateTime from, OffsetDateTime to, List<OffsetDateTime> issues, List<String> rules,
        List<String> flights, List<String> airports, List<String> aircraft) {
    private static final DateTimeFormatter TIME = DateTimeFormatter.ofPattern("yyyy-MM-dd'T'HH:mm:ssXXX");

    static Scenario of(JsonNode s) {
        return new Scenario(s, s.required("scenario_id").textValue(), s.required("scenario_version").textValue(),
                OffsetDateTime.parse(s.required("replay_from").textValue()), OffsetDateTime.parse(s.required("replay_to").textValue()),
                texts(s, "forecast_issues", null).stream().map(OffsetDateTime::parse).toList(), texts(s, "rule_versions", null),
                texts(s, "flights", "flight"), texts(s, "airports", "code"), texts(s, "aircraft", "aircraft"));
    }

    /** The newest forecast issued at or before a time. The replay starts with the first one, so there always is one. */
    OffsetDateTime issueAt(OffsetDateTime time) {
        return issues.stream().filter(i -> !i.isAfter(time)).max(OffsetDateTime::compareTo).orElseThrow();
    }

    static String text(OffsetDateTime t) {
        return TIME.format(t);
    }

    private static List<String> texts(JsonNode s, String list, String key) {
        List<String> out = new ArrayList<>();
        for (JsonNode n : s.required(list)) {
            out.add((key == null ? n : n.required(key)).textValue());
        }
        return List.copyOf(out);
    }
}
