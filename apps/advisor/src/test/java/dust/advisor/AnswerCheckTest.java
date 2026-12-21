package dust.advisor;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertNotNull;
import static org.junit.jupiter.api.Assertions.assertNull;
import static org.junit.jupiter.api.Assertions.assertThrows;
import static org.junit.jupiter.api.Assertions.assertTrue;

import java.io.IOException;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;

import org.junit.jupiter.api.Test;
import org.junit.jupiter.params.ParameterizedTest;
import org.junit.jupiter.params.provider.ValueSource;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.fasterxml.jackson.databind.node.ObjectNode;

/** The check of an answer, with the example tool results of the contract at 11:00. */
class AnswerCheckTest {
    private static final ObjectMapper JSON = new ObjectMapper();
    private static final Path CONTRACTS = Path.of("../../contracts/fixtures");
    private static final AnswerCheck CHECK = new AnswerCheck(new Scenario(read("sample-day.json"), null, null, null, null, null, null, null, null));
    /** The values of one answer. The names in a test text, such as {{214.score}}, stand for the ids. */
    private static final Map<String, Evidence> VALUES = new LinkedHashMap<>();
    private static final Map<String, String> IDS = new LinkedHashMap<>();

    static {
        add("214", "risk-snd214");
        add("RUH", "visibility-forecast");
        add("214", "options-snd214");
        add("manual", "manual");
        add("dust", "dust-forecast");
        add("214", "connections-snd214");
        add("118", "other-risk-snd118-rule-1.0");
        add("305", "other-options-snd305-11.00");
        add("all", "other-visibility-all-airports");
        add("landed", "other-options-landed");
    }

    private static void add(String prefix, String file) {
        JsonNode call = read("tools/" + file + ".json"), s = call.at("/request/snapshot");
        for (Evidence e : Evidence.of(call.at("/request/tool").asText(), call.get("result"), snapshot(s))) {
            String id = "e" + (VALUES.size() + 1);
            VALUES.put(id, new Evidence(id, e.subjectType(), e.subject(), e.airport(), e.field(), e.unit(), e.value(), e.validTime(), e.text()));
            IDS.putIfAbsent((prefix.equals("all") ? e.subject() + ".all" : prefix) + "." + e.field(), id);
        }
    }

    private static Snapshot snapshot(JsonNode s) {
        return JSON.convertValue(s, Snapshot.class);
    }

    private static JsonNode read(String file) {
        try {
            return JSON.readTree(Files.readString(CONTRACTS.resolve(file)));
        } catch (IOException e) {
            throw new AssertionError(e);
        }
    }

    private static AnswerCheck.Result check(String text) {
        for (Map.Entry<String, String> e : IDS.entrySet()) {
            text = text.replace("{{" + e.getKey() + "}}", "{{" + e.getValue() + "}}");
        }
        assertTrue(!text.matches("(?s).*\\{\\{[^}]*\\..*"), "a name that no example has: " + text);
        return CHECK.check(text, VALUES);
    }

    private static String shown(String text) {
        AnswerCheck.Result r = check(text);
        assertNull(r.problem(), text);
        return r.text();
    }

    @Test
    void valuesComeFromTheEvidence() {
        assertEquals("SND 214 is red, with a score of 0.98. The worse end is the arrival. The visibility forecast there is 1.3 km, which is below the sample minimum. Gusts are forecast at 34 kt. "
                + "Riyadh is first below the sample minimum at 12:00 and last at 13:15.",
                shown("SND 214 is {{214.level}}, with a score of {{214.score}}. The worse end is the {{214.worst_end}}. The visibility forecast there is {{214.worst_end_visibility}}, which is below the sample minimum. "
                        + "Gusts are forecast at {{214.worst_end_gust}}. Riyadh is first below the sample minimum at {{RUH.first_below_sample_minimum}} and last at {{RUH.last_below_sample_minimum}}."));
        assertEquals("1. Delay SND 214 by 75 min, to 12:45.\n2. Or plan with Qassim (ELQ), where 9.9 km is forecast.",
                shown("1. **Delay** SND 214 by {{214.delay}}, to {{214.new_departure}}.\n2. Or plan with {{214.alternate}}, where {{214.alternate_visibility}} is forecast."));
        List<AnswerCheck.Part> parts = check("SND 214 has {{214.connections_at_risk}} connections at risk.").parts();
        assertEquals(List.of("SND 214 has ", "23", " connections at risk."), parts.stream().map(AnswerCheck.Part::text).toList());
        assertEquals(IDS.get("214.connections_at_risk"), parts.get(1).evidence());
    }

    @ParameterizedTest
    @ValueSource(strings = {
            "SND 214 is red: its score is {{214.score}}.",
            "SND 214 departs from Jeddah and arrives in Riyadh at {{214.arrival}}.",
            "SND 214 can use Qassim as its alternate, where {{214.alternate_visibility}} is forecast.",
            "Instead of Riyadh, SND 214 can divert to {{214.alternate}} with a forecast of {{214.alternate_visibility}}.",
            "SND 214 has a score of {{214.score}} and SND 118 has {{118.score}}.",
            "SND 118 is amber. Its score is {{118.score}}.",
            "Riyadh drops to {{RUH.lowest_visibility}}, below the sample minimum. The lowest value there is {{RUH.lowest_visibility}}.",
            "SND 214 leaves Jeddah with {{214.departure_visibility}}, which is not below the sample minimum.",
            "SND 214 leaves with {{214.departure_visibility}}, above the sample minimum.",
            "SND 214 could leave later, at {{214.new_departure}}.",
            "SND 214 arrives in Riyadh below the sample minimum. Its visibility there is {{214.arrival_visibility}}.",
            "Is Riyadh below the sample minimum at {{RUH.visibility}}? {{RUH.below_sample_minimum}}.",
            "The manual says: {{manual.section_text}} Red means look at the options.",
            "SND\u00a0214\u2019s score is {{214.score}}.",
            "Jeddah has {{JED.all.lowest_visibility}} and Riyadh has {{RUH.all.lowest_visibility}}." })
    void passes(String text) {
        shown(text);
    }

    @ParameterizedTest
    @ValueSource(strings = {
            // numbers of its own
            "SND 214 has a score of 0.98 and is {{214.level}}.", "SND 214 is {{214.level}} from one kilometre on.", "SND 214 is {{214.level}} at twenty-five.", "SND 214 is {{214.level}}, twice.",
            "SND 214 is {{214.level}} at noon.", "SND 214 is {{214.level}} at \u0661\u0663.", "SND 214 is {{214.level}} at \uff11.", "SND 214 is {{214.level}} at \u2460.", "SND 214 is {{214.level}} at tw\u200belve.", "SND 214 is {{214.level}} at t**wel**ve.",
            "SND 214 is {{214.level}} at \u043ene.", "SND 214 is {{214.level}} at twentyfive.", "SND 214 is {{214.level}}, half of it dust.", "3. SND 214 is {{214.level}}.", "SND 2145 is {{214.level}}.", "SND 999 is {{214.level}}.", "Flight 214 is {{214.level}}.",
            "SND 214 is {{214.level}} at {{e1}", "SND 214 scores -{{214.score}}.", "SND 214 scores {{214.score}}{{214.level}}.", "SND 214 scores {{214.score}}5.", "SND 214 scores {{214.score}}%.",
            // no evidence, unknown evidence, no value
            "SND 214 is red.", "SND 214 is {{e999}}.", "SND 214 is {{e0}}.", "SND 412 arrives with {{landed.arrival_visibility}}.", "",
            // a flight or airport that the value is not about
            "SND 305 is {{214.level}}.", "SND 214 is {{214.level}} and SND 118 is {{214.level}}.", "SND 214 and SND 118 are {{214.level}} and {{118.level}}.", "The flight is {{214.level}}.", "SND 214 is here. SND 118 too. Its score is {{214.score}}.",
            "SND 214 and SND 118 fly. The score is {{118.score}}.", "Jeddah has {{RUH.visibility}}.", "Riyadh has {{JED.all.lowest_visibility}} and Jeddah has {{RUH.all.lowest_visibility}}.", "The visibility is {{RUH.visibility}}.",
            "SND 214 arrives in Jeddah with {{214.arrival_visibility}}.", "SND 214 is {{214.level}} and could go to Dubai.", "SND 214 is {{214.level}} and could go to Qassim.", "SND 214 leaves Dammam, which has {{DMM.all.lowest_visibility}}.",
            "SND 214 arrives. {{RUH.visibility}} is forecast.",
            "SND 214 can use {{214.alternate}}, which has {{ELQ.all.lowest_visibility}}.", "SND 214 and SND 118 fly. The score is {{214.score}}.", "SND 214 is {{214.level}}. SND 999 flies too.",
            // units
            "SND 214 arrives with {{214.worst_end_visibility}} knots.", "SND 214 is late by {{214.delay}} hours.", "SND 214 loses {{214.score}} percent.",
            // comparisons and arithmetic
            "SND 214 leaves with {{214.departure_visibility}}, below the sample minimum.", "SND 214 arrives with {{214.arrival_visibility}}, not below the sample minimum.", "SND 214 arrives with {{214.new_arrival_visibility}}, above the sample minimum.",
            "SND 214 leaves with {{214.departure_visibility}} and arrives with {{214.arrival_visibility}}, below the sample minimum.", "SND 214 is below the sample minimum, with a score of {{214.score}}.", "SND 214 reaches the sample minimum with {{214.score}}.",
            "SND 214 flies below the sample minimum. Its score is {{214.score}}.",   // true for its arrival only
            "SND 214 arrives with {{214.arrival_visibility}}, or after a delay with {{214.new_arrival_visibility}}, below the sample minimum.",
            "SND 305 arrives with {{305.arrival_visibility}}, below the minimum.", "SND 214 scores more than SND 118, {{118.score}}.", "SND 214 arrives earlier, at {{214.arrival}}.", "SND 214 has {{214.arrival_visibility}}, above the limit.",
            "SND 214 arrives with below {{214.arrival_visibility}}.", "SND 214 arrives with about {{214.arrival_visibility}}.", "SND 214 is {{214.level}} mainly because of dust.", "SND 214 has its highest score, {{214.score}}.",
            "SND 214 scores {{214.contribution_visibility}} plus {{214.contribution_gust}}.", "SND 214 scores {{214.contribution_visibility}} + {{214.contribution_gust}}.", "SND 214 improves to {{214.new_arrival_visibility}}.", "SND 214 leaves later, with {{214.departure_visibility}}.",
            // levels
            "SND 214 is green with {{214.score}}.", "SND 214 is {{214.level}}. It was amber.", "SND 305 is red with {{305.arrival_visibility}}.",
            // verdicts
            "SND 214 is safe with {{214.score}}.", "SND 214 is cleared for {{214.departure}}.", "SND 214 is s_afe_ at {{214.score}}. It is safe.", "SND 214 can go without risk at {{214.departure}}." })
    void refuses(String text) {
        AnswerCheck.Result r = check(text);
        assertNotNull(r.problem(), text);
        assertNull(r.parts());
    }

    @Test
    void theReasonHelpsAndHoldsNoValue() {
        assertTrue(check("SND 305 is {{214.level}}.").problem().contains("is about SND 214"));
        for (Evidence e : VALUES.values()) {
            for (String text : List.of("SND 233 has {{" + e.id() + "}}.", "Dubai has {{" + e.id() + "}}.", "It has {{" + e.id() + "}}, below the minimum.")) {
                String problem = CHECK.check(text, VALUES).problem();
                assertTrue(problem == null || e.text() == null || e.text().length() < 4 || !problem.contains(e.text()), problem);
            }
        }
        assertNotNull(check("SND 214 is {{214.level}}. " + "Dust. ".repeat(1000)).problem());
    }

    @Test
    void aToolResultInAnotherFormIsRefused() {
        JsonNode call = read("tools/risk-snd214.json");
        Snapshot s = snapshot(call.at("/request/snapshot"));
        assertEquals("0.98", Evidence.of("flight_risk_score", call.get("result"), s).get(2).text());
        Snapshot later = new Snapshot(s.scenarioId(), s.scenarioVersion(), s.replayTime(), "2026-04-15T12:00:00+03:00", s.ruleVersion(), s.sessionEpoch(), s.requestId());
        assertThrows(Refused.class, () -> Evidence.of("flight_risk_score", call.get("result"), later), "values of an older forecast");
        assertThrows(Refused.class, () -> Evidence.of("connection_check", call.get("result"), s), "fields of another tool");
        for (String change : List.of("unit=kt", "value=text", "field=other", "value=", "subject=", "source=")) {
            ObjectNode result = call.get("result").deepCopy();
            ObjectNode score = (ObjectNode) result.path("evidence").get(2);
            String name = change.split("=")[0];
            if (change.endsWith("=")) {
                score.remove(name);
            } else {
                score.put(name, change.split("=")[1]);
            }
            assertThrows(Refused.class, () -> Evidence.of("flight_risk_score", result, s), change);
        }
        ObjectNode other = call.get("result").deepCopy();
        ((ObjectNode) other.path("evidence").get(2).path("source")).put("rule_version", "1.1");
        assertThrows(Refused.class, () -> Evidence.of("flight_risk_score", other, s));
    }
}
