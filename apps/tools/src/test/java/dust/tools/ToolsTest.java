package dust.tools;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.junit.jupiter.api.Assertions.assertThrows;
import static org.junit.jupiter.api.Assertions.assertTrue;

import java.io.IOException;
import java.math.BigDecimal;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.List;
import java.util.function.Consumer;
import java.util.stream.Stream;

import org.junit.jupiter.api.Test;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.node.ArrayNode;
import com.fasterxml.jackson.databind.node.ObjectNode;

/** The tools against the examples and the separately calculated scores in contracts/fixtures. */
class ToolsTest {
    private static final Path FIXTURES = Path.of("../../contracts/fixtures");
    private static final String NOW = "2026-04-15T11:00:00+03:00", ISSUE = "2026-04-15T09:00:00+03:00";
    private final Tools tools = Tools.load(List.of("1.0", "1.1"));

    @Test
    void everyExampleOfTheContractComesOutTheSame() throws IOException {
        int n = 0;
        try (Stream<Path> files = Files.list(FIXTURES.resolve("tools"))) {
            for (Path p : files.toList()) {
                JsonNode example = SampleDay.JSON.readTree(p.toFile());
                same(p.getFileName().toString(), example.get("result"), tools.call(example.get("request")));
                n++;
            }
        }
        assertEquals(20, n);
    }

    @Test
    void scoresMatchTheSeparateCalculation() throws IOException {
        int scored = 0;
        for (JsonNode at : SampleDay.JSON.readTree(FIXTURES.resolve("expected-scores.json").toFile()).get("results")) {
            for (var f : at.get("flights").properties()) {
                String where = at.get("replay_time").textValue() + " rule " + at.get("rule_version").textValue() + " " + f.getKey();
                JsonNode want = f.getValue(), got = tools.call(request("flight_risk_score", at.get("replay_time").textValue(), at.get("forecast_issue").textValue(),
                        at.get("rule_version").textValue(), "flight", f.getKey()));
                if (want.get("status").textValue().equals("scored")) {
                    scored++;
                    same(where, want.get("score"), value(got, "score"));
                    same(where, want.get("level"), value(got, "level"));
                    same(where, want.get("worst_end"), value(got, "worst_end"));
                    same(where, want.at("/parts/visibility"), value(got, "contribution_visibility"));
                    same(where, want.at("/parts/gust"), value(got, "contribution_gust"));
                    same(where, want.at("/parts/route"), value(got, "contribution_route_dust"));
                } else {
                    assertTrue(value(got, "score").isNull(), where);
                    assertEquals(want.path("reason").asText("landed"), item(got, "score").get("missing_reason").textValue(), where);
                    assertEquals(4, got.get("evidence").size(), where);
                }
            }
        }
        assertTrue(scored > 50, "scored " + scored);
    }

    @Test
    void theTwoHandCalculatedFlights() {       // contracts/worked-example.md
        assertEquals(new BigDecimal("0.9798"), value(risk("SND 214", "1.0"), "score").decimalValue());
        assertEquals("red", value(risk("SND 214", "1.0"), "level").textValue());
        assertEquals("amber", value(risk("SND 118", "1.0"), "level").textValue());
        assertEquals("red", value(risk("SND 118", "1.1"), "level").textValue());
    }

    @Test
    void aScoreExactlyOnAThresholdHasTheHigherLevel() {
        // full gust (0.225) and route dust 0.75 (0.075) make exactly 0.3
        ObjectNode day = day();
        arrival(day, 35, "10");
        route(day, "0.75");
        JsonNode r = with(day).call(request("flight_risk_score", NOW, ISSUE, "1.0", "flight", "SND 214"));
        assertEquals("amber", value(r, "level").textValue());
        assertEquals(new BigDecimal("0.3000"), value(r, "score").decimalValue());
        route(day, "0.7499");
        r = with(day).call(request("flight_risk_score", NOW, ISSUE, "1.0", "flight", "SND 214"));
        assertEquals("green", value(r, "level").textValue(), "0.29999 is printed as 0.3000 and is still green");
        assertEquals(new BigDecimal("0.3000"), value(r, "score").decimalValue());
    }

    @Test
    void aMissingInputOrAnotherUnitIsNeverScored() {
        JsonNode r = altered(d -> forecast(d).at("/airports/RUH").forEach(row -> ((ObjectNode) row).putNull("gust")));
        assertEquals("missing_input", item(r, "score").get("missing_reason").textValue());
        r = altered(d -> ((ObjectNode) forecast(d).get("units")).put("visibility", "mi"));
        assertEquals("unit_mismatch", item(r, "score").get("missing_reason").textValue());
        ObjectNode day = day();
        ((ObjectNode) forecast(day).get("units")).put("visibility", "mi");
        r = with(day).call(request("flight_options", NOW, ISSUE, "1.0", "flight", "SND 214"));
        for (JsonNode o : r.get("options")) {
            assertEquals("not_scored", o.get("reason").textValue());
        }
        r = with(day).call(airports("visibility_forecast", "RUH"));
        for (JsonNode e : r.get("evidence")) {
            assertEquals("unit_mismatch", e.get("missing_reason").textValue(), e.get("field").textValue());
        }
    }

    @Test
    void aGapInTheForecastIsNeverAnAssurance() {
        String at = "2026-04-15T11:30:00+03:00";
        List<Consumer<ObjectNode>> gaps = List.of(
                d -> row(d, at).putNull("visibility").putNull("dust_index"),
                d -> row(d, at).remove(List.of("visibility", "dust_index")),
                d -> remove(d, at),
                d -> ((ArrayNode) forecast(d).at("/airports/RUH")).removeAll(),
                d -> ((ObjectNode) forecast(d).get("airports")).remove("RUH"));
        for (int i = 0; i < gaps.size(); i++) {
            ObjectNode day = day();
            arrival(day, 10, "5");
            assertFalse(value(with(day).call(airports("visibility_forecast", "RUH")), "goes_below_sample_minimum").booleanValue(), "without a gap");
            gaps.get(i).accept(day);
            JsonNode r = with(day).call(airports("visibility_forecast", "RUH"));
            for (String field : List.of("lowest_visibility", "goes_below_sample_minimum", "first_below_sample_minimum", "last_below_sample_minimum")) {
                assertEquals("missing_input", item(r, field).path("missing_reason").textValue(), field + " " + i);
            }
            ObjectNode dust = airports("dust_forecast", "RUH");
            ((ObjectNode) dust.get("arguments")).put("time", "12:00");
            assertEquals("missing_input", item(with(day).call(dust), "highest_dust_index").path("missing_reason").textValue(), "" + i);
        }
    }

    @Test
    void aGapHidesOnlyTheTimeItCouldMove() {
        // below the minimum at 12:00 and 13:00
        below("11:30", null, "2026-04-15T13:00:00+03:00");
        below("12:30", "2026-04-15T12:00:00+03:00", "2026-04-15T13:00:00+03:00");
        below("15:00", "2026-04-15T12:00:00+03:00", null);
        below("10:45", "2026-04-15T12:00:00+03:00", "2026-04-15T13:00:00+03:00");              // already past
    }

    @Test
    void worseWeatherNeverLowersAScore() {
        BigDecimal before = null;
        for (int i = 0; i <= 40; i++) {
            ObjectNode day = day();
            arrival(day, 10 + i, new BigDecimal("10").subtract(new BigDecimal(i).multiply(new BigDecimal("0.25"))).toString());
            route(day, new BigDecimal(i).multiply(new BigDecimal("0.025")).toString());
            BigDecimal now = value(with(day).call(request("flight_risk_score", NOW, ISSUE, "1.0", "flight", "SND 214")), "score").decimalValue();
            assertTrue(before == null || now.compareTo(before) >= 0, "step " + i);
            before = now;
        }
        assertEquals(new BigDecimal("1.0000"), before);
    }

    @Test
    void wrongArgumentsGiveAnErrorWithoutValues() {
        error("unknown_flight", request("flight_options", NOW, ISSUE, "1.0", "flight", "SND 999"));
        error("invalid_arguments", request("flight_options", NOW, ISSUE, "1.0", "flight", "snd 214"));
        error("invalid_arguments", request("flight_options", NOW, ISSUE, "1.0", "airport", "RUH"));
        error("unknown_airport", request("get_airport_report", NOW, ISSUE, "1.0", "airport", "LHR"));
        error("invalid_arguments", request("get_airport_report", NOW, ISSUE, "1.0", "airport", "Riyadh"));
        error("unknown_airport", airports("visibility_forecast", "RUH", "LHR"));
        error("invalid_arguments", airports("visibility_forecast", "RUH", "RUH"));
        error("invalid_arguments", airports("visibility_forecast"));
        error("invalid_arguments", airports("dust_forecast", "RUH"));                          // the time is missing
        error("invalid_arguments", request("search_ops_manual", NOW, ISSUE, "1.0", "query", ""));
        error("invalid_arguments", request("search_ops_manual", NOW, ISSUE, "1.0", "query", "x".repeat(201)));
        ObjectNode r = request("flight_risk_score", NOW, ISSUE, "1.0", "flight", "SND 214");
        ((ObjectNode) r.get("arguments")).put("rule_version", "1.1");                          // the model cannot choose the rule
        error("invalid_arguments", r);
    }

    @Test
    void onlyASnapshotOfTheSampleDayIsAnswered() {
        error("unknown_snapshot", request("flight_risk_score", NOW, "2026-04-15T06:00:00+03:00", "1.0", "flight", "SND 214"));    // an older forecast
        error("unknown_snapshot", request("flight_risk_score", NOW, "2026-04-15T12:00:00+03:00", "1.0", "flight", "SND 214"));    // not issued yet
        error("unknown_snapshot", request("flight_risk_score", "2026-04-15T18:15:00+03:00", "2026-04-15T15:00:00+03:00", "1.0", "flight", "SND 214"));
        error("unknown_snapshot", request("flight_risk_score", "2026-04-15T05:45:00+03:00", ISSUE, "1.0", "flight", "SND 214"));
        error("unknown_snapshot", request("flight_risk_score", NOW, ISSUE, "2.0", "flight", "SND 214"));
        ObjectNode r = request("flight_risk_score", NOW, ISSUE, "1.0", "flight", "SND 214");
        ((ObjectNode) r.get("snapshot")).put("scenario_version", "2");
        error("unknown_snapshot", r);
    }

    @Test
    void aRequestOutsideTheContractIsRefused() {
        refused(r -> r.remove("snapshot"));
        refused(r -> r.put("tool", "approve_flight"));
        refused(r -> r.put("first_evidence_id", 0));
        refused(r -> r.put("first_evidence_id", "1"));
        refused(r -> r.put("extra", 1));
        refused(r -> r.putArray("arguments"));
        refused(r -> ((ObjectNode) r.get("snapshot")).remove("request_id"));
        refused(r -> ((ObjectNode) r.get("snapshot")).put("session_epoch", 0));
        refused(r -> ((ObjectNode) r.get("snapshot")).put("session_epoch", 1.5));
        refused(r -> ((ObjectNode) r.get("snapshot")).put("user", "x"));
        refused(r -> ((ObjectNode) r.get("snapshot")).put("replay_time", "2026-04-15T11:07:00+03:00"));
        assertThrows(Tools.BadRequest.class, () -> tools.call(SampleDay.JSON.createArrayNode()));
    }

    @Test
    void theManualAnswersWithOneOfItsOwnSections() {
        assertEquals("4.3", section("Can it divert to the alternate?"));
        assertEquals("5.1", section("who decides"));
        assertEquals("1.1", section("lost luggage"));
        assertEquals("1.1", section("214 ???"));
        JsonNode manual = SampleDay.resource("manual.json");
        for (JsonNode s : manual.get("sections")) {
            assertTrue(s.get("text").textValue().startsWith("Sample manual. "));
            assertFalse(s.get("text").textValue().matches(".*\\d.*"), "the text has no numbers the model could copy");
        }
    }

    // ---- helpers ----

    private String section(String query) {
        JsonNode r = tools.call(request("search_ops_manual", NOW, ISSUE, "1.0", "query", query));
        assertEquals(1, r.get("evidence").size());
        return r.at("/evidence/0/source/section").textValue();
    }

    private JsonNode risk(String flight, String rule) {
        return tools.call(request("flight_risk_score", NOW, ISSUE, rule, "flight", flight));
    }

    private static void below(String gap, String first, String last) {
        ObjectNode day = day();
        arrival(day, 10, "5");
        row(day, "2026-04-15T12:00:00+03:00").put("visibility", new BigDecimal("0.5"));
        row(day, "2026-04-15T13:00:00+03:00").put("visibility", new BigDecimal("0.5"));
        remove(day, "2026-04-15T" + gap + ":00+03:00");
        JsonNode r = with(day).call(airports("visibility_forecast", "RUH"));
        assertTrue(value(r, "goes_below_sample_minimum").booleanValue(), gap);
        assertEquals(first, value(r, "first_below_sample_minimum").textValue(), gap);
        assertEquals(last, value(r, "last_below_sample_minimum").textValue(), gap);
    }

    private static ObjectNode row(ObjectNode day, String time) {
        for (JsonNode row : forecast(day).at("/airports/RUH")) {
            if (row.get("valid_time").textValue().equals(time)) {
                return (ObjectNode) row;
            }
        }
        throw new AssertionError("no row at " + time);
    }

    private static void remove(ObjectNode day, String time) {
        ArrayNode rows = (ArrayNode) forecast(day).at("/airports/RUH");
        for (int i = 0; i < rows.size(); i++) {
            if (rows.get(i).get("valid_time").textValue().equals(time)) {
                rows.remove(i);
                return;
            }
        }
        throw new AssertionError("no row at " + time);
    }

    private void refused(Consumer<ObjectNode> change) {
        ObjectNode r = request("flight_risk_score", NOW, ISSUE, "1.0", "flight", "SND 214");
        change.accept(r);
        assertThrows(Tools.BadRequest.class, () -> tools.call(r), r.toString());
    }

    private void error(String code, JsonNode request) {
        JsonNode r = tools.call(request);
        assertEquals("error", r.get("status").textValue(), request.toString());
        assertEquals(code, r.at("/error/code").textValue(), request.toString());
        assertEquals(0, r.get("evidence").size());
        assertFalse(r.has("options"));
        assertEquals(request.get("snapshot"), r.get("snapshot"));
    }

    private static ObjectNode airports(String tool, String... codes) {
        ObjectNode r = request(tool, NOW, ISSUE, "1.0", "airports", "");
        var list = ((ObjectNode) r.get("arguments")).putArray("airports");
        for (String c : codes) {
            list.add(c);
        }
        return r;
    }

    private static ObjectNode request(String tool, String now, String issue, String rule, String argument, String value) {
        ObjectNode r = SampleDay.JSON.createObjectNode();
        r.putObject("snapshot").put("scenario_id", "sample-dust-storm").put("scenario_version", "1").put("replay_time", now).put("forecast_issue", issue)
                .put("rule_version", rule).put("session_epoch", 1).put("request_id", "test");
        r.put("tool", tool).put("first_evidence_id", 1).putObject("arguments").put(argument, value);
        return r;
    }

    private static ObjectNode day() {
        return SampleDay.resource("sample-day.json").deepCopy();
    }

    private static Tools with(ObjectNode day) {
        return new Tools(new SampleDay(day), List.of(new RiskRule(SampleDay.resource("rules/dust-risk-1.0.json"))), SampleDay.resource("tools.json"),
                SampleDay.resource("manual.json"));
    }

    private static JsonNode altered(Consumer<ObjectNode> change) {
        ObjectNode day = day();
        change.accept(day);
        return with(day).call(request("flight_risk_score", NOW, ISSUE, "1.0", "flight", "SND 214"));
    }

    private static JsonNode forecast(JsonNode day) {
        return day.get("forecasts").get(1);                                             // the one issued 09:00
    }

    /** The weather at Riyadh, where SND 214 lands. */
    private static void arrival(ObjectNode day, int gust, String visibility) {
        for (JsonNode row : forecast(day).at("/airports/RUH")) {
            ((ObjectNode) row).put("gust", gust).put("visibility", new BigDecimal(visibility));
        }
    }

    private static void route(ObjectNode day, String dust) {
        for (JsonNode row : forecast(day).at("/routes/SND 214")) {
            ((ObjectNode) row).put("dust_index", new BigDecimal(dust));
        }
    }

    private static JsonNode item(JsonNode result, String field) {
        for (JsonNode e : result.path("evidence")) {
            if (e.get("field").textValue().equals(field)) {
                return e;
            }
        }
        throw new AssertionError("no " + field + " in " + result);
    }

    private static JsonNode value(JsonNode result, String field) {
        return item(result, field).get("value");
    }

    /** Equal as JSON, with 10 and 10.0 the same number. */
    private static void same(String what, JsonNode want, JsonNode got) {
        assertTrue(want.equals((a, b) -> a.isNumber() && b.isNumber() ? a.decimalValue().compareTo(b.decimalValue()) : a.equals(b) ? 0 : 1, got),
                () -> what + "\nwant " + want + "\ngot  " + got);
    }
}
