package dust.tools;

import java.io.IOException;
import java.io.InputStream;
import java.math.BigDecimal;
import java.time.Duration;
import java.time.LocalTime;
import java.time.OffsetDateTime;
import java.time.format.DateTimeFormatter;
import java.util.ArrayList;
import java.util.Collections;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.NavigableMap;
import java.util.TreeMap;

import com.fasterxml.jackson.core.StreamReadFeature;
import com.fasterxml.jackson.databind.DeserializationFeature;
import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.cfg.JsonNodeFeature;
import com.fasterxml.jackson.databind.json.JsonMapper;

/** The sample scenario, read once and never changed: schedule, reports and the five forecasts. */
final class SampleDay {
    static final JsonMapper JSON = JsonMapper.builder()
            .enable(DeserializationFeature.USE_BIG_DECIMAL_FOR_FLOATS, DeserializationFeature.FAIL_ON_TRAILING_TOKENS)
            .enable(StreamReadFeature.STRICT_DUPLICATE_DETECTION)
            .disable(JsonNodeFeature.STRIP_TRAILING_BIGDECIMAL_ZEROES).build();    // 10.0 stays 10.0, not 1E+1
    static final int STEP_MINUTES = 15;
    private static final DateTimeFormatter TIME = DateTimeFormatter.ofPattern("yyyy-MM-dd'T'HH:mm:ssXXX");
    /** The units of the contract. Another unit is never converted. */
    private static final Map<String, String> UNITS = Map.of("visibility", "km", "gust", "kt", "dust_index", "index");

    record Airport(String code, String name) {
    }

    record Flight(String name, String aircraft, String from, String to, OffsetDateTime departure, OffsetDateTime arrival, String alternate, Integer connections) {
    }

    /** One value of a table: the number and its time, or the reason there is none. */
    record Reading(BigDecimal value, OffsetDateTime time, String missing) {
        static Reading none(String reason) {
            return new Reading(null, null, reason);
        }
    }

    /** Values by airport, time and field, with the unit of each field. */
    record Table(Map<String, String> units, Map<String, NavigableMap<OffsetDateTime, Map<String, BigDecimal>>> places) {
        Reading at(String place, OffsetDateTime time, String field) {
            Map<String, BigDecimal> row = rows(place).get(time);
            return row == null ? Reading.none("not_in_window") : reading(time, row, field);
        }

        /** One reading for every quarter hour from a time up to and including another. A row that is not there is a missing input too. */
        List<Reading> between(String place, OffsetDateTime from, OffsetDateTime to, String field) {
            List<Reading> out = new ArrayList<>();
            for (OffsetDateTime t = nextStep(from); !t.isAfter(to); t = t.plusMinutes(STEP_MINUTES)) {
                out.add(reading(t, rows(place).getOrDefault(t, Map.of()), field));
            }
            return out;
        }

        Reading latest(String place, OffsetDateTime now, String field) {
            Map.Entry<OffsetDateTime, Map<String, BigDecimal>> e = rows(place).floorEntry(now);
            return e == null ? Reading.none("no_report_yet") : reading(e.getKey(), e.getValue(), field);
        }

        private NavigableMap<OffsetDateTime, Map<String, BigDecimal>> rows(String place) {
            return places.getOrDefault(place, Collections.emptyNavigableMap());
        }

        private Reading reading(OffsetDateTime time, Map<String, BigDecimal> row, String field) {
            if (!UNITS.get(field).equals(units.get(field))) {
                return Reading.none("unit_mismatch");
            }
            BigDecimal v = row.get(field);
            return v == null ? Reading.none("missing_input") : new Reading(v, time, null);
        }
    }

    record Forecast(OffsetDateTime issued, OffsetDateTime validTo, Table airports) {
    }

    final JsonNode raw;
    final String id, version;
    final OffsetDateTime from, to;
    final BigDecimal delayVisibility;
    final int diversionMinutes, alternateWindowMinutes;
    final Map<String, Airport> airports = new LinkedHashMap<>();
    final Map<String, Flight> flights = new LinkedHashMap<>();
    /** Where each aircraft is at the start of the replay. */
    final Map<String, String> aircraft = new LinkedHashMap<>();
    final Table observed;
    final List<Forecast> forecasts = new ArrayList<>();

    SampleDay(JsonNode d) {
        raw = d;
        id = d.path("scenario_id").asText();
        version = d.path("scenario_version").asText();
        from = time(d.path("replay_from").asText());
        to = time(d.path("replay_to").asText());
        delayVisibility = d.path("delay_visibility_km").decimalValue();
        diversionMinutes = d.required("diversion_minutes").intValue();
        alternateWindowMinutes = d.required("alternate_window_minutes").intValue();
        d.path("aircraft").forEach(a -> aircraft.put(a.path("aircraft").asText(), a.path("at").asText()));
        for (JsonNode a : d.path("airports")) {
            airports.put(a.path("code").asText(), new Airport(a.path("code").asText(), a.path("name").asText()));
        }
        for (JsonNode f : d.path("flights")) {
            String name = f.path("flight").asText();
            flights.put(name, new Flight(name, f.path("aircraft").asText(), f.path("from").asText(), f.path("to").asText(), time(f.path("departure").asText()),
                    time(f.path("arrival").asText()), f.path("alternate").textValue(),
                    f.path("connections_at_risk").isInt() ? f.path("connections_at_risk").intValue() : null));
        }
        observed = table(d.path("observed").path("units"), d.path("observed").path("airports"));
        for (JsonNode f : d.path("forecasts")) {
            forecasts.add(new Forecast(time(f.path("issued").asText()), time(f.path("valid_to").asText()),
                    table(f.path("units"), f.path("airports"))));
        }
    }

    /** The newest forecast issued at or before a time. */
    Forecast newestForecast(OffsetDateTime now) {
        return forecasts.stream().filter(f -> !f.issued().isAfter(now)).max((a, b) -> a.issued().compareTo(b.issued())).orElse(null);
    }

    /** A time of day in the scenario. The replay crosses midnight: a time before its start is on the second day. */
    OffsetDateTime moment(LocalTime t) {
        OffsetDateTime first = from.with(t);
        return first.isBefore(from) ? first.plusDays(1) : first;
    }

    static JsonNode resource(String name) {
        try (InputStream in = SampleDay.class.getResourceAsStream("/data/" + name)) {
            if (in == null) {
                throw new IllegalStateException(name + " is not in the build");
            }
            return JSON.readTree(in);
        } catch (IOException e) {
            throw new IllegalStateException(name + " cannot be read", e);
        }
    }

    static OffsetDateTime time(String text) {
        return OffsetDateTime.parse(text, TIME);
    }

    static String text(OffsetDateTime t) {
        return TIME.format(t);
    }

    /** The forecast step at a time, or the next one when the time lies between two steps. */
    static OffsetDateTime nextStep(OffsetDateTime t) {
        long over = Duration.between(t.toLocalDate().atStartOfDay().atOffset(t.getOffset()), t).toMinutes() % STEP_MINUTES;
        return over == 0 ? t : t.plusMinutes(STEP_MINUTES - over);
    }

    private static Table table(JsonNode units, JsonNode places) {
        Map<String, String> u = new LinkedHashMap<>();
        units.properties().forEach(e -> u.put(e.getKey(), e.getValue().asText()));
        Map<String, NavigableMap<OffsetDateTime, Map<String, BigDecimal>>> p = new LinkedHashMap<>();
        for (Map.Entry<String, JsonNode> place : places.properties()) {
            NavigableMap<OffsetDateTime, Map<String, BigDecimal>> rows = new TreeMap<>();
            for (JsonNode row : place.getValue()) {
                Map<String, BigDecimal> values = new LinkedHashMap<>();
                for (String field : UNITS.keySet()) {
                    if (row.path(field).isNumber()) {
                        values.put(field, row.path(field).decimalValue());
                    }
                }
                rows.put(time(row.path("valid_time").asText()), values);
            }
            p.put(place.getKey(), rows);
        }
        return new Table(u, p);
    }
}
