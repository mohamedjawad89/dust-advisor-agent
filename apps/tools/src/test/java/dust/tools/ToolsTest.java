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
    private static final String NOW = "2015-04-01T20:00:00+03:00", ISSUE = "2015-04-01T18:00:00+03:00";
    private final Tools tools = Tools.load(List.of("2.0", "2.1"));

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
        assertEquals(27, n);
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
                } else {
                    assertTrue(value(got, "score").isNull(), where);
                    assertEquals(want.path("reason").asText("landed"), item(got, "score").get("missing_reason").textValue(), where);
                    assertEquals(5, got.get("evidence").size(), where);
                }
            }
        }
        assertTrue(scored > 50, "scored " + scored);
    }

    @Test
    void alertsAndDosesMatchTheSeparateCalculation() throws IOException {
        JsonNode expected = SampleDay.JSON.readTree(FIXTURES.resolve("expected-scores.json").toFile());
        int alerts = 0, over = 0;
        for (JsonNode at : expected.get("alerts")) {
            for (var a : at.get("airports").properties()) {
                JsonNode want = a.getValue(), got = tools.call(request("gust_front_alert", at.get("replay_time").textValue(), at.get("forecast_issue").textValue(), "2.0", "airport", a.getKey()));
                String where = at.get("replay_time").textValue() + " " + a.getKey();
                alerts += want.get("alert").booleanValue() ? 1 : 0;
                assertEquals(want.size(), got.get("evidence").size(), where);
                want.properties().forEach(f -> same(where, f.getValue(), value(got, f.getKey())));
            }
        }
        for (JsonNode at : expected.get("exposure")) {
            String now = at.get("replay_time").textValue(), issue = SampleDay.text(new SampleDay(day()).newestForecast(SampleDay.time(now)).issued());
            for (var a : at.get("aircraft").properties()) {
                JsonNode got = tools.call(request("aircraft_exposure", now, issue, "2.0", "aircraft_or_flight", a.getKey()));
                over += a.getValue().get("over_sample_limit").booleanValue() ? 1 : 0;
                a.getValue().properties().forEach(f -> same(now + " " + a.getKey(), f.getValue(), value(got, f.getKey())));
            }
        }
        assertTrue(alerts >= 2 && over > 5, alerts + " alerts, " + over + " over the limit");
    }

    @Test
    void theAlertStartsBelow35OrRisesBy15AndLooksOneHourAhead() {
        assertEquals("false 0", alert(20, 34, 34, 34, 34));
        assertEquals("true 35", alert(20, 34, 35, 40, 34));
        assertEquals("false 0", alert(35, 36, 49, 40, 40));
        assertEquals("true 50", alert(35, 36, 50, 40, 40));
        assertEquals("true 25", alert(10, 24, 25, 40, 40));
        assertEquals("true 40", alert(10, 10, 10, 10, 40));
        assertEquals("false 0", alert(10, 10, 10, 10, 10, 40));
        assertEquals("missing_input", alert(10, 40, 10, 10, null));
        assertEquals("missing_input", alert(null, 40, 10, 10, 10));
    }

    @Test
    void aMissingReportIsNeverADoseOfZero() {
        ObjectNode day = day();
        assertEquals("ok", dose(day, "Aircraft 05"));
        reports(day, "RUH").forEach(row -> {
            if (row.get("valid_time").textValue().equals("2015-04-01T16:00:00+03:00")) {
                ((ObjectNode) row).putNull("dust_index");
            }
        });
        assertEquals("missing_input", dose(day, "Aircraft 05"));
        assertEquals("ok", dose(day, "Aircraft 02"), "it never was at Riyadh");
        ((ObjectNode) day.at("/observed/units")).put("dust_index", "percent");
        assertEquals("unit_mismatch", dose(day, "Aircraft 02"));
    }

    @Test
    void theAlternateIsFollowedOnlyAsFarAsTheForecastReaches() {
        // at 20:00 the forecast ends at 00:00, the three hours after the diverted arrival at 02:00
        assertEquals("not_in_window not_in_window", after(d -> each(d, "DMM", row -> row.put("visibility", 6))));
        assertEquals("1.4 true", after(d -> {
            each(d, "DMM", row -> row.put("visibility", 6));
            row(d, "DMM", "2015-04-01T23:30:00+03:00").put("visibility", new BigDecimal("1.4"));
        }));
        assertEquals("missing_input missing_input", after(d -> {
            each(d, "DMM", row -> row.put("visibility", 6));
            row(d, "DMM", "2015-04-01T23:30:00+03:00").putNull("visibility");
        }));
        assertEquals("missing_input true", after(d -> row(d, "DMM", "2015-04-01T23:30:00+03:00").putNull("visibility")), "one value below is proof, also beside a gap");
        ObjectNode day = day();
        ArrayNode rows = (ArrayNode) forecast(day).at("/airports/DMM");
        for (int i = rows.size() - 1; i >= 0; i--) {
            if (rows.get(i).get("valid_time").textValue().equals("2015-04-01T23:00:00+03:00")) {
                rows.remove(i);
            }
        }
        JsonNode r = with(day).call(request("flight_options", NOW, ISSUE, "2.0", "flight", "SND 214"));
        assertEquals("missing_input", item(r, "alternate_visibility").path("missing_reason").textValue(), "a row that is not there, inside the forecast");
    }

    @Test
    void aTimeAfterMidnightIsOnTheSecondDay() {
        ObjectNode r = request("visibility_forecast", "2015-04-01T21:00:00+03:00", "2015-04-01T21:00:00+03:00", "2.0", "time", "00:30");
        ((ObjectNode) r.get("arguments")).putArray("airports").add("DMM");
        assertEquals("2015-04-02T00:30:00+03:00", item(tools.call(r), "visibility").get("valid_time").textValue());
    }

    @Test
    void theFlightsAndTheAircraftWorkedByHand() {       // contracts/worked-example.md
        assertEquals(new BigDecimal("0.9875"), value(risk("SND 214", "2.0"), "score").decimalValue());
        assertEquals("red", value(risk("SND 214", "2.0"), "level").textValue());
        String nine = "2015-04-01T21:00:00+03:00";
        assertEquals("amber", value(tools.call(request("flight_risk_score", nine, nine, "2.0", "flight", "SND 118")), "level").textValue());
        assertEquals("red", value(tools.call(request("flight_risk_score", nine, nine, "2.1", "flight", "SND 118")), "level").textValue());
        assertEquals(new BigDecimal("6.76"), value(tools.call(request("aircraft_exposure", nine, nine, "2.0", "aircraft_or_flight", "Aircraft 03")), "dust_dose").decimalValue());
    }

    @Test
    void aScoreExactlyOnAThresholdHasTheHigherLevel() {
        // V = 0.4 gives 0.3, without gusts
        ObjectNode day = day();
        arrival(day, 15, "3.6");
        JsonNode r = with(day).call(request("flight_risk_score", NOW, ISSUE, "2.0", "flight", "SND 214"));
        assertEquals("amber", value(r, "level").textValue());
        assertEquals(new BigDecimal("0.3000"), value(r, "score").decimalValue());
        arrival(day, 15, "3.6001");
        r = with(day).call(request("flight_risk_score", NOW, ISSUE, "2.0", "flight", "SND 214"));
        assertEquals("green", value(r, "level").textValue(), "0.29998 is printed as 0.3000 and is still green");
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
        r = with(day).call(request("flight_options", NOW, ISSUE, "2.0", "flight", "SND 214"));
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
        String at = "2015-04-01T20:30:00+03:00";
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
            ((ObjectNode) dust.get("arguments")).put("time", "21:00");
            assertEquals("missing_input", item(with(day).call(dust), "highest_dust_index").path("missing_reason").textValue(), "" + i);
        }
    }

    @Test
    void aGapHidesOnlyTheTimeItCouldMove() {
        // below the minimum at 21:00 and 22:00
        below("2015-04-01T20:30", null, "2015-04-01T22:00:00+03:00");
        below("2015-04-01T21:30", "2015-04-01T21:00:00+03:00", "2015-04-01T22:00:00+03:00");
        below("2015-04-02T00:00", "2015-04-01T21:00:00+03:00", null);
        below("2015-04-01T19:45", "2015-04-01T21:00:00+03:00", "2015-04-01T22:00:00+03:00");              // already past
    }

    @Test
    void worseWeatherNeverLowersAScore() {
        BigDecimal before = null;
        for (int i = 0; i <= 40; i++) {
            ObjectNode day = day();
            arrival(day, 10 + i, new BigDecimal("10").subtract(new BigDecimal(i).multiply(new BigDecimal("0.25"))).toString());
            BigDecimal now = value(with(day).call(request("flight_risk_score", NOW, ISSUE, "2.0", "flight", "SND 214")), "score").decimalValue();
            assertTrue(before == null || now.compareTo(before) >= 0, "step " + i);
            before = now;
        }
        assertEquals(new BigDecimal("1.0000"), before);
    }

    @Test
    void wrongArgumentsGiveAnErrorWithoutValues() {
        error("unknown_flight", request("flight_options", NOW, ISSUE, "2.0", "flight", "SND 999"));
        error("invalid_arguments", request("flight_options", NOW, ISSUE, "2.0", "flight", "snd 214"));
        error("invalid_arguments", request("flight_options", NOW, ISSUE, "2.0", "airport", "RUH"));
        error("unknown_airport", request("get_airport_report", NOW, ISSUE, "2.0", "airport", "LHR"));
        error("invalid_arguments", request("get_airport_report", NOW, ISSUE, "2.0", "airport", "Riyadh"));
        error("unknown_airport", airports("visibility_forecast", "RUH", "LHR"));
        error("invalid_arguments", airports("visibility_forecast", "RUH", "RUH"));
        error("invalid_arguments", airports("visibility_forecast"));
        error("invalid_arguments", airports("dust_forecast", "RUH"));                          // the time is missing
        error("invalid_arguments", request("search_ops_manual", NOW, ISSUE, "2.0", "query", ""));
        error("invalid_arguments", request("search_ops_manual", NOW, ISSUE, "2.0", "query", "x".repeat(201)));
        error("invalid_arguments", request("aircraft_exposure", NOW, ISSUE, "2.0", "aircraft_or_flight", "Aircraft 09"));
        error("invalid_arguments", request("aircraft_exposure", NOW, ISSUE, "2.0", "aircraft_or_flight", "03"));
        error("unknown_flight", request("aircraft_exposure", NOW, ISSUE, "2.0", "aircraft_or_flight", "SND 999"));
        error("unknown_airport", request("gust_front_alert", NOW, ISSUE, "2.0", "airport", "LHR"));
        ObjectNode r = request("flight_risk_score", NOW, ISSUE, "2.0", "flight", "SND 214");
        ((ObjectNode) r.get("arguments")).put("rule_version", "2.1");                          // the model cannot choose the rule
        error("invalid_arguments", r);
    }

    @Test
    void onlyASnapshotOfTheSampleDayIsAnswered() {
        error("unknown_snapshot", request("flight_risk_score", NOW, "2015-04-01T15:00:00+03:00", "2.0", "flight", "SND 214"));    // an older forecast
        error("unknown_snapshot", request("flight_risk_score", NOW, "2015-04-01T21:00:00+03:00", "2.0", "flight", "SND 214"));    // not issued yet
        error("unknown_snapshot", request("flight_risk_score", "2015-04-02T06:15:00+03:00", "2015-04-02T03:00:00+03:00", "2.0", "flight", "SND 214"));
        error("unknown_snapshot", request("flight_risk_score", "2015-04-01T14:45:00+03:00", ISSUE, "2.0", "flight", "SND 214"));
        error("unknown_snapshot", request("flight_risk_score", NOW, ISSUE, "1.0", "flight", "SND 214"));
        ObjectNode r = request("flight_risk_score", NOW, ISSUE, "2.0", "flight", "SND 214");
        ((ObjectNode) r.get("snapshot")).put("scenario_version", "1");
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
        refused(r -> ((ObjectNode) r.get("snapshot")).put("replay_time", "2015-04-01T20:07:00+03:00"));
        assertThrows(Tools.BadRequest.class, () -> tools.call(SampleDay.JSON.createArrayNode()));
    }

    @Test
    void theManualAnswersWithOneOfItsOwnSections() {
        assertEquals("4.3", section("Can it divert to the alternate?"));
        assertEquals("5.1", section("who decides"));
        assertEquals("3.1", section("what is a gust front"));
        assertEquals("3.2", section("how much dust exposure is over the limit"));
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
        JsonNode r = tools.call(request("search_ops_manual", NOW, ISSUE, "2.0", "query", query));
        assertEquals(1, r.get("evidence").size());
        return r.at("/evidence/0/source/section").textValue();
    }

    private JsonNode risk(String flight, String rule) {
        return tools.call(request("flight_risk_score", NOW, ISSUE, rule, "flight", flight));
    }

    private static void below(String gap, String first, String last) {
        ObjectNode day = day();
        arrival(day, 10, "5");
        row(day, "2015-04-01T21:00:00+03:00").put("visibility", new BigDecimal("0.5"));
        row(day, "2015-04-01T22:00:00+03:00").put("visibility", new BigDecimal("0.5"));
        remove(day, gap + ":00+03:00");
        JsonNode r = with(day).call(airports("visibility_forecast", "RUH"));
        assertTrue(value(r, "goes_below_sample_minimum").booleanValue(), gap);
        assertEquals(first, value(r, "first_below_sample_minimum").textValue(), gap);
        assertEquals(last, value(r, "last_below_sample_minimum").textValue(), gap);
    }

    private static ObjectNode row(ObjectNode day, String time) {
        return row(day, "RUH", time);
    }

    private static ObjectNode row(ObjectNode day, String airport, String time) {
        for (JsonNode row : forecast(day).at("/airports/" + airport)) {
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
        ObjectNode r = request("flight_risk_score", NOW, ISSUE, "2.0", "flight", "SND 214");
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
        ObjectNode r = request(tool, NOW, ISSUE, "2.0", "airports", "");
        var list = ((ObjectNode) r.get("arguments")).putArray("airports");
        for (String c : codes) {
            list.add(c);
        }
        return r;
    }

    private static ObjectNode request(String tool, String now, String issue, String rule, String argument, String value) {
        ObjectNode r = SampleDay.JSON.createObjectNode();
        r.putObject("snapshot").put("scenario_id", "sample-dust-storm").put("scenario_version", "2").put("replay_time", now).put("forecast_issue", issue)
                .put("rule_version", rule).put("session_epoch", 1).put("request_id", "test");
        r.put("tool", tool).put("first_evidence_id", 1).putObject("arguments").put(argument, value);
        return r;
    }

    private static ObjectNode day() {
        return SampleDay.resource("sample-day.json").deepCopy();
    }

    private static Tools with(ObjectNode day) {
        return new Tools(new SampleDay(day), List.of(new RiskRule(SampleDay.resource("rules/dust-risk-2.0.json"))),
                new GustFrontRule(SampleDay.resource("rules/gust-front-1.0.json")), new ExposureRule(SampleDay.resource("rules/exposure-1.0.json")), SampleDay.resource("tools.json"),
                SampleDay.resource("manual.json"));
    }

    private static JsonNode altered(Consumer<ObjectNode> change) {
        ObjectNode day = day();
        change.accept(day);
        return with(day).call(request("flight_risk_score", NOW, ISSUE, "2.0", "flight", "SND 214"));
    }

    private static JsonNode forecast(JsonNode day) {
        return day.get("forecasts").get(1);                                             // the one issued 18:00
    }

    /** The weather at Riyadh, where SND 214 lands. */
    private static void arrival(ObjectNode day, int gust, String visibility) {
        for (JsonNode row : forecast(day).at("/airports/RUH")) {
            ((ObjectNode) row).put("gust", gust).put("visibility", new BigDecimal(visibility));
        }
    }

    private static void each(ObjectNode day, String airport, Consumer<ObjectNode> change) {
        forecast(day).at("/airports/" + airport).forEach(row -> change.accept((ObjectNode) row));
    }

    private static JsonNode reports(ObjectNode day, String airport) {
        return day.at("/observed/airports/" + airport);
    }

    /** The alert for these gusts at Riyadh, from the replay time on: whether there is one, and the gust it expects. */
    private static String alert(Integer... gusts) {
        ObjectNode day = day();
        int i = -1;
        for (JsonNode row : forecast(day).at("/airports/RUH")) {
            i = row.get("valid_time").textValue().equals(NOW) || i >= 0 ? i + 1 : -1;
            if (i >= 0) {
                ((ObjectNode) row).put("gust", i < gusts.length ? gusts[i] : Integer.valueOf(10));
            }
        }
        JsonNode r = with(day).call(request("gust_front_alert", NOW, ISSUE, "2.0", "airport", "RUH")), alert = item(r, "alert");
        return alert.get("value").isNull() ? alert.get("missing_reason").textValue() : alert.get("value") + " " + (r.get("evidence").size() == 4 ? value(r, "gust_expected") : "0");
    }

    /** "ok", or the one reason both fields give. */
    private static String dose(ObjectNode day, String aircraft) {
        JsonNode r = with(day).call(request("aircraft_exposure", NOW, ISSUE, "2.0", "aircraft_or_flight", aircraft));
        assertEquals(item(r, "dust_dose").path("missing_reason"), item(r, "over_sample_limit").path("missing_reason"));
        return item(r, "dust_dose").path("missing_reason").asText("ok");
    }

    /** The two fields about the hours after the diverted arrival of SND 214: value or reason. */
    private static String after(Consumer<ObjectNode> change) {
        ObjectNode day = day();
        change.accept(day);
        JsonNode r = with(day).call(request("flight_options", NOW, ISSUE, "2.0", "flight", "SND 214"));
        return Stream.of("alternate_lowest_visibility_3h", "alternate_below_sample_minimum_3h").map(f -> item(r, f))
                .map(e -> e.get("value").isNull() ? e.get("missing_reason").textValue() : e.get("value").asText()).collect(java.util.stream.Collectors.joining(" "));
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
