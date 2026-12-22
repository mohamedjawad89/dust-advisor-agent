package dust.advisor;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.junit.jupiter.api.Assertions.assertNotNull;
import static org.junit.jupiter.api.Assertions.assertNull;
import static org.junit.jupiter.api.Assertions.assertTrue;

import java.util.Set;
import java.util.TreeSet;

import org.junit.jupiter.api.Test;
import org.junit.jupiter.params.ParameterizedTest;
import org.junit.jupiter.params.provider.CsvSource;

import com.fasterxml.jackson.databind.JsonNode;

/** What the model may ask of the tools. */
class ToolCallTest {
    @ParameterizedTest
    @CsvSource(delimiter = '|', value = {
            "flight_risk_score | {\"flight\": \"SND 214\"}", "get_airport_report | {\"airport\": \"RUH\"}", "dust_forecast | {\"airports\": [\"RUH\", \"JED\"], \"time\": \"13:15\"}",
            "visibility_forecast | {\"airports\": [\"RUH\"]}", "search_ops_manual | {\"query\": \"delay\"}",
            "gust_front_alert | {\"airport\": \"BAH\"}", "aircraft_exposure | {\"aircraft_or_flight\": \"Aircraft 05\"}", "aircraft_exposure | {\"aircraft_or_flight\": \"SND 214\"}" })
    void allowed(String tool, String arguments) {
        assertNull(ToolCall.of("a", tool, arguments).problem());
    }

    @ParameterizedTest
    @CsvSource(delimiter = '|', value = {
            "other_tool | {}", "flight_risk_score | {}", "flight_risk_score | {\"flight\": \"214\"}", "flight_risk_score | {\"flight\": \"SND 2145\"}", "flight_risk_score | {\"flight\": 214}", "flight_risk_score | {\"flight\": null}",
            "flight_risk_score | {\"flight\": \"SND 214\", \"SENTINEL\": 1}", "flight_risk_score | {\"flight\": \"SND 214\\n\"}", "flight_risk_score | {\"flight\": \"SND 214\"", "flight_risk_score | {\"flight\": \"SND 214\"} x",
            "flight_risk_score | {\"flight\": \"SND 214\", \"flight\": \"SND 118\"}", "flight_risk_score | [\"SND 214\"]", "flight_risk_score | null", "flight_risk_score | \"\"",
            "get_airport_report | {\"airport\": \"SENTINEL\"}", "dust_forecast | {\"airports\": [], \"time\": \"13:15\"}", "dust_forecast | {\"airports\": [\"RUH\", \"RUH\"], \"time\": \"13:15\"}", "dust_forecast | {\"airports\": \"RUH\", \"time\": \"13:15\"}",
            "dust_forecast | {\"airports\": [\"RUH\"], \"time\": \"25:15\"}", "dust_forecast | {\"airports\": [\"RUH\", \"XXX\"], \"time\": \"13:15\"}", "search_ops_manual | {\"query\": \"\"}",
            "gust_front_alert | {}", "aircraft_exposure | {\"aircraft_or_flight\": \"Aircraft 09\"}", "aircraft_exposure | {\"aircraft_or_flight\": \"05\"}", "aircraft_exposure | {\"flight\": \"SND 214\"}" })
    void refused(String tool, String arguments) {
        String problem = ToolCall.of("a", tool, arguments).problem();
        assertNotNull(problem);
        assertFalse(problem.contains("SENTINEL"), "it repeats nothing");
    }

    @Test
    void lengthIsLimited() {
        assertNull(ToolCall.of("a", "search_ops_manual", "{\"query\": \"" + "x".repeat(200) + "\"}").problem());
        assertNotNull(ToolCall.of("a", "search_ops_manual", "{\"query\": \"" + "x".repeat(201) + "\"}").problem());
    }

    /** The checks above know these rules and no others. A new rule in the contract must fail here, not pass unseen. */
    @Test
    void theContractUsesNoOtherRules() {
        Set<String> rules = new TreeSet<>();
        for (JsonNode t : Evidence.TOOLS) {
            JsonNode a = t.get("arguments");
            a.fieldNames().forEachRemaining(rules::add);
            assertFalse(a.get("additionalProperties").asBoolean());
            for (JsonNode p : a.get("properties")) {
                p.fieldNames().forEachRemaining(rules::add);
                p.path("items").fieldNames().forEachRemaining(rules::add);
                assertTrue(!p.has("pattern") || p.get("pattern").asText().matches("\\^.*\\$"));
            }
        }
        assertEquals(Set.of("type", "additionalProperties", "required", "properties", "enum", "minItems", "maxItems", "uniqueItems", "items", "pattern", "description", "minLength", "maxLength"), rules);
    }
}
