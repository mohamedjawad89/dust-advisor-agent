package dust.tools;

import java.math.BigDecimal;
import java.time.LocalTime;
import java.time.OffsetDateTime;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.HashSet;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.Set;
import java.util.regex.Pattern;
import java.util.stream.Stream;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.node.ArrayNode;
import com.fasterxml.jackson.databind.node.JsonNodeFactory;
import com.fasterxml.jackson.databind.node.ObjectNode;

import dust.tools.SampleDay.Flight;
import dust.tools.SampleDay.Forecast;
import dust.tools.SampleDay.Reading;

/**
 * The nine read-only tools. Each call brings its own snapshot, and the answer depends on nothing else: the server has
 * no clock and no session, so it cannot mix the snapshots of two callers.
 */
final class Tools {
    static final String LABEL = "Illustrative option, not a dispatch clearance";
    private static final Pattern AIRPORT = Pattern.compile("[A-Z]{3}");
    private static final Pattern QUARTER = Pattern.compile("\\d{4}-\\d\\d-\\d\\dT([01]\\d|2[0-3]):(00|15|30|45):00[+-]\\d\\d:\\d\\d");
    private static final List<String> DEPARTURE = List.of("departure_visibility", "departure_below_sample_minimum");
    private static final List<String> ALTERNATE = List.of("alternate", "alternate_visibility", "alternate_lowest_visibility_3h", "alternate_below_sample_minimum_3h");
    private static final List<String> ARRIVAL = List.of("arrival_visibility", "arrival_below_sample_minimum");

    /** The request is not a tool request of the contract, so there is no result to give. */
    static final class BadRequest extends RuntimeException {
        private static final long serialVersionUID = 1;

        BadRequest(String message) {
            super(message);
        }
    }

    /** A result with status error. */
    private static final class ToolError extends RuntimeException {
        private static final long serialVersionUID = 1;
        final String code;

        ToolError(String code, String message) {
            super(message);
            this.code = code;
        }
    }

    private final SampleDay day;
    private final Map<String, RiskRule> rules = new LinkedHashMap<>();
    private final Map<String, JsonNode> tools = new LinkedHashMap<>();
    private final GustFrontRule gustFront;
    private final ExposureRule exposure;
    private final JsonNode manual;

    Tools(SampleDay day, List<RiskRule> rules, GustFrontRule gustFront, ExposureRule exposure, JsonNode toolList, JsonNode manual) {
        this.day = day;
        rules.forEach(r -> this.rules.put(r.version, r));
        toolList.path("tools").forEach(t -> tools.put(t.path("name").textValue(), t));
        this.gustFront = gustFront;
        this.exposure = exposure;
        this.manual = manual;
    }

    static Tools load(List<String> ruleVersions) {
        return new Tools(new SampleDay(SampleDay.resource("sample-day.json")),
                ruleVersions.stream().map(v -> new RiskRule(SampleDay.resource("rules/dust-risk-" + v + ".json"))).toList(),
                new GustFrontRule(SampleDay.resource("rules/gust-front-1.0.json")), new ExposureRule(SampleDay.resource("rules/exposure-1.0.json")),
                SampleDay.resource("tools.json"), SampleDay.resource("manual.json"));
    }

    /** What the advisor needs for its clock and schedule. No forecast and no report. */
    ObjectNode scenario() {
        ObjectNode out = JsonNodeFactory.instance.objectNode();
        for (String k : List.of("sample", "label", "notice", "scenario_id", "scenario_version", "replay_from", "replay_to", "airports", "aircraft")) {
            out.set(k, day.raw.get(k));
        }
        ArrayNode flights = out.putArray("flights");
        for (Flight f : day.flights.values()) {
            flights.addObject().put("flight", f.name()).put("aircraft", f.aircraft()).put("from", f.from()).put("to", f.to())
                    .put("departure", SampleDay.text(f.departure())).put("arrival", SampleDay.text(f.arrival()));
        }
        ArrayNode issues = out.putArray("forecast_issues");
        day.forecasts.forEach(f -> issues.add(SampleDay.text(f.issued())));
        ArrayNode versions = out.putArray("rule_versions");
        rules.keySet().forEach(versions::add);
        return out;
    }

    ObjectNode call(JsonNode request) {
        exactly(request, "the request", "snapshot", "tool", "first_evidence_id", "arguments");
        JsonNode snapshot = request.get("snapshot"), name = request.get("tool"), first = request.get("first_evidence_id"), arguments = request.get("arguments");
        exactly(snapshot, "the snapshot", "scenario_id", "scenario_version", "replay_time", "forecast_issue", "rule_version", "session_epoch", "request_id");
        for (String k : List.of("scenario_id", "scenario_version", "replay_time", "forecast_issue", "rule_version", "request_id")) {
            if (!snapshot.get(k).isTextual() || snapshot.get(k).textValue().isEmpty()) {
                throw new BadRequest("snapshot." + k + " must be text");
            }
        }
        if (!whole(snapshot.get("session_epoch"))) {
            throw new BadRequest("snapshot.session_epoch must be a whole number from 1");
        }
        for (String k : List.of("replay_time", "forecast_issue")) {
            if (!QUARTER.matcher(snapshot.get(k).textValue()).matches()) {
                throw new BadRequest("snapshot." + k + " must be a time on a 15-minute step");
            }
        }
        if (!whole(first) || !first.canConvertToInt() || first.intValue() > 1_000_000) {
            throw new BadRequest("first_evidence_id must be a whole number from 1");
        }
        if (!arguments.isObject()) {
            throw new BadRequest("arguments must be an object");
        }
        JsonNode tool = tools.get(name.asText());
        if (tool == null) {
            throw new BadRequest("there is no such tool");
        }
        ObjectNode result = JsonNodeFactory.instance.objectNode();
        result.set("snapshot", snapshot);
        result.set("tool", name);
        try {
            Call c = new Call(tool, snapshot, arguments, first.intValue());
            ArrayNode options = c.run();
            result.put("status", "ok");
            result.set("evidence", c.out.items);
            if (options != null) {
                result.set("options", options);
            }
        } catch (ToolError e) {
            result.put("status", "error");
            result.putArray("evidence");
            result.putObject("error").put("code", e.code).put("message", e.getMessage());
        }
        return result;
    }

    private static boolean whole(JsonNode n) {
        return n.isIntegralNumber() && n.canConvertToLong() && n.longValue() >= 1;
    }

    private static void exactly(JsonNode v, String what, String... keys) {
        if (v == null || !v.isObject()) {
            throw new BadRequest(what + " must be an object");
        }
        for (String k : keys) {
            if (!v.has(k)) {
                throw new BadRequest(what + " has no " + k);
            }
        }
        if (v.size() != keys.length) {
            throw new BadRequest(what + " has a field that the contract does not know");
        }
    }

    /** One call: the frozen facts it may use, and its evidence. */
    private final class Call {
        final JsonNode args;
        final String tool;
        final OffsetDateTime now;
        final Forecast forecast;
        final RiskRule rule;
        final Evidence out;

        Call(JsonNode spec, JsonNode snap, JsonNode args, int first) {
            this.args = args;
            tool = spec.path("name").textValue();
            rule = rules.get(snap.get("rule_version").textValue());
            if (!day.id.equals(snap.get("scenario_id").textValue()) || !day.version.equals(snap.get("scenario_version").textValue()) || rule == null) {
                throw new ToolError("unknown_snapshot", "The scenario or rule version does not exist here.");
            }
            now = replayTime(snap.get("replay_time").textValue());
            forecast = now == null ? null : day.newestForecast(now);
            // The newest forecast at the replay time, and no other: an older one is stale, a later one is not issued yet.
            if (forecast == null || !SampleDay.text(forecast.issued()).equals(snap.get("forecast_issue").textValue())) {
                throw new ToolError("unknown_snapshot", "The replay time or its forecast does not exist in the sample storm.");
            }
            unknownAirport(args.path("airport"));
            args.path("airports").forEach(this::unknownAirport);
            String problem = Arguments.problem(spec.path("arguments"), args, "arguments");
            if (problem != null) {
                throw new ToolError("invalid_arguments", "Not a valid call: " + problem + ".");
            }
            out = new Evidence(spec, SampleDay.text(forecast.issued()), rule.version, tool.equals("gust_front_alert") ? gustFront.name : exposure.name, first);
        }

        /** The time, when it is one of the replay's own, written the way the scenario writes it. */
        private OffsetDateTime replayTime(String text) {
            for (OffsetDateTime t = day.from; !t.isAfter(day.to); t = t.plusMinutes(SampleDay.STEP_MINUTES)) {
                if (SampleDay.text(t).equals(text)) {
                    return t;
                }
            }
            return null;
        }

        private void unknownAirport(JsonNode code) {
            if (code.isTextual() && AIRPORT.matcher(code.textValue()).matches() && !day.airports.containsKey(code.textValue())) {
                throw new ToolError("unknown_airport", "No airport " + code.textValue() + " in the sample.");
            }
        }

        ArrayNode run() {
            switch (tool) {
                case "get_airport_report" -> report(args.get("airport").textValue());
                case "dust_forecast" -> args.get("airports").forEach(a -> dust(a.textValue()));
                case "visibility_forecast" -> args.get("airports").forEach(a -> visibility(a.textValue()));
                case "flight_risk_score" -> risk(flight());
                case "connection_check" -> connections(flight());
                case "search_ops_manual" -> manual(args.get("query").textValue());
                case "gust_front_alert" -> gustFront(args.get("airport").textValue());
                case "aircraft_exposure" -> exposure(args.get("aircraft_or_flight").textValue());
                case "flight_options" -> {
                    return options(flight());
                }
                default -> throw new IllegalStateException("no code for tool " + tool);
            }
            return null;
        }

        private Flight flight() {
            return flight(args.get("flight").textValue());
        }

        /** Every result about a flight names its aircraft first. */
        private Flight flight(String name) {
            Flight f = day.flights.get(name);
            if (f == null) {
                throw new ToolError("unknown_flight", "No flight " + name + " in the sample schedule.");
            }
            out.add(name, "aircraft", f.aircraft(), null);
            return f;
        }

        private Reading forecastAt(String airport, OffsetDateTime time, String field) {
            return forecast.airports().at(airport, SampleDay.nextStep(time), field);
        }

        /** The forecast from now to its end. */
        private List<Reading> ahead(String airport, String field) {
            return forecast.airports().between(airport, now, forecast.validTo(), field);
        }

        private OffsetDateTime asked() {
            return day.moment(LocalTime.parse(args.get("time").textValue()));
        }

        private void report(String airport) {
            for (String field : List.of("visibility", "gust", "dust_index")) {
                out.reading(airport, null, field, day.observed.latest(airport, now, field));
            }
            out.below(airport, null, "below_sample_minimum", day.observed.latest(airport, now, "visibility"), rule.sampleMinimum);
        }

        private void dust(String airport) {
            out.reading(airport, null, "dust_index", forecastAt(airport, asked(), "dust_index"));
            out.reading(airport, null, "highest_dust_index", extreme(ahead(airport, "dust_index"), 1));
        }

        private void visibility(String airport) {
            if (args.has("time")) {
                Reading r = forecastAt(airport, asked(), "visibility");
                out.reading(airport, null, "visibility", r);
                out.below(airport, null, "below_sample_minimum", r, rule.sampleMinimum);
            }
            List<Reading> ahead = ahead(airport, "visibility");
            Reading lowest = extreme(ahead, -1);
            out.reading(airport, null, "lowest_visibility", lowest);
            int first = -1, last = -1, firstGap = -1, lastGap = -1;
            for (int i = 0; i < ahead.size(); i++) {
                BigDecimal v = ahead.get(i).value();
                if (v == null) {
                    firstGap = firstGap < 0 ? i : firstGap;
                    lastGap = i;
                } else if (v.compareTo(rule.sampleMinimum) < 0) {
                    first = first < 0 ? i : first;
                    last = i;
                }
            }
            // one value below is proof; "never below" needs every value
            if (first >= 0 || firstGap < 0) {
                out.add(airport, "goes_below_sample_minimum", first >= 0, forecast.validTo());
            } else {
                out.missing(airport, null, "goes_below_sample_minimum", ahead.get(firstGap).missing());
            }
            // a gap before the first time, or after the last one, could move it
            boundary(airport, "first_below_sample_minimum", ahead, first, firstGap >= 0 && (first < 0 || firstGap < first) ? firstGap : -1);
            boundary(airport, "last_below_sample_minimum", ahead, last, lastGap > last ? lastGap : -1);
        }

        private void boundary(String airport, String field, List<Reading> ahead, int at, int gap) {
            if (gap >= 0) {
                out.missing(airport, null, field, ahead.get(gap).missing());
            } else if (at < 0) {
                out.missing(airport, null, field, "not_in_window");
            } else {
                out.add(airport, field, ahead.get(at).time(), ahead.get(at).time());
            }
        }

        /** The highest (sign 1) or lowest (sign -1) value; the earliest one when several are equal. With a gap it is not known. */
        private Reading extreme(List<Reading> readings, int sign) {
            Reading best = null;
            for (Reading r : readings) {
                if (r.value() == null) {
                    return r;
                }
                if (best == null || r.value().compareTo(best.value()) * sign > 0) {
                    best = r;
                }
            }
            return best != null ? best : Reading.none("not_in_window");
        }

        private void risk(Flight f) {
            String n = f.name();
            out.add(n, "departure", f.departure(), null);
            out.add(n, "arrival", f.arrival(), null);
            RiskRule.Result r = rule.score(f, forecast, now);
            if (!r.scored()) {
                out.missing(n, null, "score", r.reason());
                out.missing(n, null, "level", r.reason());
                return;
            }
            RiskRule.Parts p = r.parts();
            RiskRule.End w = p.worst();
            Reading visibility = new Reading(w.visibility(), w.time(), null);
            out.add(n, "score", p.score(), w.time());
            out.add(n, "level", p.level(), w.time());
            out.add(n, "contribution_visibility", p.visibility(), w.time());
            out.add(n, "contribution_gust", p.gust(), w.time());
            out.add(n, "worst_end", w.name(), w.time());
            out.reading(n, w.airport(), "worst_end_visibility", visibility);
            out.below(n, w.airport(), "worst_end_below_sample_minimum", visibility, rule.sampleMinimum);
            out.reading(n, w.airport(), "worst_end_gust", new Reading(w.gust(), w.time(), null));
        }

        private void connections(Flight f) {
            if (f.connections() == null) {
                out.missing(f.name(), null, "connections_at_risk", "no_sample_data");
            } else {
                out.add(f.name(), "connections_at_risk", f.connections(), null);
            }
        }

        private void gustFront(String airport) {
            GustFrontRule.Result r = gustFront.look(airport, forecast, now);
            if (r.missing() != null) {
                out.missing(airport, null, "alert", r.missing());
            } else {
                out.add(airport, "alert", r.expected() != null, now);
            }
            out.reading(airport, null, "gust_now", r.now());
            if (r.expected() != null) {
                out.add(airport, "expected_time", r.expected().time(), r.expected().time());
                out.reading(airport, null, "gust_expected", r.expected());
            }
        }

        private void exposure(String asked) {
            String aircraft = day.aircraft.containsKey(asked) || !asked.startsWith("SND ") ? asked : flight(asked).aircraft();
            if (!day.aircraft.containsKey(aircraft)) {
                throw new ToolError("unknown_aircraft", "No aircraft " + aircraft + " in the sample.");
            }
            Reading dose = exposure.dose(day, aircraft, now);
            out.reading(aircraft, null, "dust_dose", dose);
            out.add(aircraft, "sample_limit", exposure.limit, null);
            if (dose.value() == null) {
                out.missing(aircraft, null, "over_sample_limit", dose.missing());
            } else {
                out.add(aircraft, "over_sample_limit", dose.value().compareTo(exposure.limit) > 0, now);
            }
        }

        /** The sections with the most matching words. When none matches, the first section, which says what is covered. */
        private void manual(String query) {
            Set<String> words = new HashSet<>(Arrays.asList(query.toLowerCase(java.util.Locale.ROOT).split("[^a-z]+")));
            List<JsonNode> best = new ArrayList<>();
            int most = 0;
            for (JsonNode s : manual.path("sections")) {
                int hits = 0;
                for (JsonNode w : s.path("words")) {
                    hits += words.contains(w.textValue()) ? 1 : 0;
                }
                if (hits > most) {
                    best.clear();
                    most = hits;
                }
                if (hits == most && hits > 0) {
                    best.add(s);
                }
            }
            if (best.isEmpty()) {
                best.add(manual.path("sections").get(0));
            }
            best.forEach(s -> out.add(s.path("section").textValue(), "section_text", s.path("text").textValue(), null));
        }

        private ArrayNode options(Flight f) {
            String n = f.name();
            RiskRule.Result r = rule.score(f, forecast, now);
            if (!r.scored()) {
                out.missing(n, f.to(), "arrival_visibility", r.reason());
                return list(r.status(), r.status(), r.status());
            }
            boolean flying = !now.isBefore(f.departure());
            if (!flying) {
                Reading d = forecastAt(f.from(), f.departure(), "visibility");
                out.reading(n, f.from(), "departure_visibility", d);
                out.below(n, f.from(), "departure_below_sample_minimum", d, rule.sampleMinimum);
            }
            Reading a = forecastAt(f.to(), f.arrival(), "visibility");
            out.reading(n, f.to(), "arrival_visibility", a);
            out.below(n, f.to(), "arrival_below_sample_minimum", a, rule.sampleMinimum);
            return list(flying ? "already_departed" : delay(f), alternate(f, a), clear(a) ? "arrival_not_affected" : null);
        }

        private boolean clear(Reading visibility) {
            return visibility.value() != null && visibility.value().compareTo(day.delayVisibility) >= 0;
        }

        /** Adds the shortest delay with enough visibility at both ends, or says why there is none to offer. */
        private String delay(Flight f) {
            for (int late = 0; !SampleDay.nextStep(f.arrival().plusMinutes(late)).isAfter(forecast.validTo()); late += SampleDay.STEP_MINUTES) {
                OffsetDateTime departure = f.departure().plusMinutes(late), arrival = f.arrival().plusMinutes(late);
                Reading from = forecastAt(f.from(), departure, "visibility"), to = forecastAt(f.to(), arrival, "visibility");
                if (clear(from) && clear(to)) {
                    if (late == 0) {
                        return "delay_not_needed";
                    }
                    out.add(f.name(), "delay", late, null);
                    out.add(f.name(), "new_departure", departure, null);
                    out.add(f.name(), "new_arrival", arrival, null);
                    out.reading(f.name(), f.from(), "new_departure_visibility", from);
                    out.reading(f.name(), f.to(), "new_arrival_visibility", to);
                    return null;
                }
            }
            return "none_in_forecast_window";
        }

        private String alternate(Flight f, Reading arrival) {
            if (clear(arrival)) {
                return "arrival_not_affected";
            }
            if (f.alternate() == null) {
                return "no_sample_alternate";
            }
            String name = day.airports.get(f.alternate()).name() + " (" + f.alternate() + ")";
            out.add(f.name(), f.alternate(), "alternate", name, null, null);
            OffsetDateTime there = SampleDay.nextStep(f.arrival().plusMinutes(day.diversionMinutes)), last = there.plusMinutes(day.alternateWindowMinutes);
            List<Reading> here = there.isAfter(forecast.validTo()) ? List.of() : forecast.airports().between(f.alternate(), there, there, "visibility");
            out.reading(f.name(), f.alternate(), "alternate_visibility", here.isEmpty() ? Reading.none("not_in_window") : here.get(0));
            afterDiversion(f, there, last);
            return null;
        }

        /** The alternate in the hours after the diverted arrival. A forecast that ends inside them can show a fall below the minimum, never that there is none. */
        private void afterDiversion(Flight f, OffsetDateTime there, OffsetDateTime last) {
            boolean cut = last.isAfter(forecast.validTo());
            OffsetDateTime end = cut ? forecast.validTo() : last;
            List<Reading> seen = forecast.airports().between(f.alternate(), there, end, "visibility");
            Reading lowest = extreme(seen, -1);
            boolean below = seen.stream().anyMatch(r -> r.value() != null && r.value().compareTo(rule.sampleMinimum) < 0);
            if (lowest.value() != null && !below && cut) {
                lowest = Reading.none("not_in_window");
            }
            out.reading(f.name(), f.alternate(), "alternate_lowest_visibility_3h", lowest);
            if (below || lowest.value() != null) {
                out.add(f.name(), f.alternate(), "alternate_below_sample_minimum_3h", below, end, null);
            } else {
                out.missing(f.name(), f.alternate(), "alternate_below_sample_minimum_3h", lowest.missing());
            }
        }

        /** All three options, always and in this order. A null reason means the option is available. */
        private ArrayNode list(String delay, String alternate, String hold) {
            ArrayNode options = JsonNodeFactory.instance.arrayNode();
            option(options, "delay", delay, List.of("delay", "new_departure", "new_arrival", "new_departure_visibility", "new_arrival_visibility"), joined(DEPARTURE, ARRIVAL));
            option(options, "use_alternate", alternate, joined(ALTERNATE, ARRIVAL), ARRIVAL);
            option(options, "hold", hold, ARRIVAL, ARRIVAL);
            return options;
        }

        private List<String> joined(List<String> a, List<String> b) {
            return Stream.concat(a.stream(), b.stream()).toList();
        }

        private void option(ArrayNode options, String name, String reason, List<String> offered, List<String> refused) {
            ObjectNode o = options.addObject().put("option", name).put("available", reason == null).put("label", LABEL);
            o.set("evidence_ids", out.idsOf(reason == null ? offered : refused));
            if (reason != null) {
                o.put("reason", reason);
            }
        }
    }
}
