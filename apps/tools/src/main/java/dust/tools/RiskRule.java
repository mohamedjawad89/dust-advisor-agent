package dust.tools;

import java.math.BigDecimal;
import java.time.OffsetDateTime;

import com.fasterxml.jackson.databind.JsonNode;

import dust.tools.SampleDay.Flight;
import dust.tools.SampleDay.Forecast;
import dust.tools.SampleDay.Reading;

/** The written rule in rules/. It scores one flight from the forecast only, never from reports. */
final class RiskRule {
    /** One end of the flight with its inputs. */
    record End(String name, String airport, OffsetDateTime time, BigDecimal visibility, BigDecimal gust, Ratio visibilityPart, Ratio gustPart, Ratio score) {
    }

    record Parts(Ratio score, String level, Ratio visibility, Ratio gust, Ratio route, End worst, BigDecimal routeDust, OffsetDateTime routeTime) {
    }

    /** Status scored, not_scored or landed. Not scored always has a reason; parts are there only when scored. */
    record Result(String status, String reason, Parts parts) {
        boolean scored() {
            return parts != null;
        }
    }

    final String version;
    final BigDecimal sampleMinimum;
    private final Ratio visibilityStart, visibilityFull, visibilityWeight, gustStart, gustFull, gustWeight, endWeight, routeWeight, amber, red;

    RiskRule(JsonNode r) {
        version = r.path("version").asText();
        sampleMinimum = r.path("sample_minimum_km").decimalValue();
        visibilityStart = number(r, "visibility", "starts_below_km");
        visibilityFull = number(r, "visibility", "full_at_km");
        visibilityWeight = number(r, "visibility", "weight");
        gustStart = number(r, "gust", "starts_above_kt");
        gustFull = number(r, "gust", "full_at_kt");
        gustWeight = number(r, "gust", "weight");
        endWeight = number(r, "score", "end_weight");
        routeWeight = number(r, "score", "route_weight");
        amber = number(r, "levels", "amber_from");
        red = number(r, "levels", "red_from");
    }

    Result score(Flight flight, Forecast forecast, OffsetDateTime now) {
        if (!now.isBefore(flight.arrival())) {
            return new Result("landed", "landed", null);
        }
        if (flight.arrival().isAfter(forecast.validTo())) {
            return new Result("not_scored", "arrival_beyond_forecast", null);
        }
        try {
            boolean flying = !now.isBefore(flight.departure());
            End worst = end("arrival", flight.to(), flight.arrival(), forecast);
            if (!flying) {                                              // after take-off only the arrival counts
                End departure = end("departure", flight.from(), flight.departure(), forecast);
                worst = departure.score().compareTo(worst.score()) > 0 ? departure : worst;
            }
            BigDecimal dust = null;
            OffsetDateTime dustTime = null;
            OffsetDateTime last = SampleDay.nextStep(flight.arrival());
            for (OffsetDateTime t = SampleDay.nextStep(flight.departure()); !t.isAfter(last); t = t.plusMinutes(SampleDay.STEP_MINUTES)) {
                if (flying && !t.isAfter(now)) {                        // this part of the track is behind the flight
                    continue;
                }
                BigDecimal d = needed(forecast.routes().at(flight.name(), t, "dust_index"));
                if (dust == null || d.compareTo(dust) > 0) {
                    dust = d;
                    dustTime = t;
                }
            }
            if (dust == null) {
                throw new NotScored("missing_input");
            }
            Ratio visibility = endWeight.times(visibilityWeight).times(worst.visibilityPart());
            Ratio gust = endWeight.times(gustWeight).times(worst.gustPart());
            Ratio route = routeWeight.times(Ratio.of(dust).clamp());
            Ratio total = visibility.plus(gust).plus(route);
            String level = total.compareTo(red) >= 0 ? "red" : total.compareTo(amber) >= 0 ? "amber" : "green";
            return new Result("scored", null, new Parts(total, level, visibility, gust, route, worst, dust, dustTime));
        } catch (NotScored e) {
            return new Result("not_scored", e.getMessage(), null);
        }
    }

    private End end(String name, String airport, OffsetDateTime time, Forecast forecast) throws NotScored {
        OffsetDateTime step = SampleDay.nextStep(time);
        BigDecimal visibility = needed(forecast.airports().at(airport, step, "visibility"));
        BigDecimal gust = needed(forecast.airports().at(airport, step, "gust"));
        Ratio v = visibilityStart.minus(Ratio.of(visibility)).dividedBy(visibilityStart.minus(visibilityFull)).clamp();
        Ratio g = Ratio.of(gust).minus(gustStart).dividedBy(gustFull.minus(gustStart)).clamp();
        return new End(name, airport, step, visibility, gust, v, g, visibilityWeight.times(v).plus(gustWeight.times(g)));
    }

    /** An input the rule cannot do without. It is never replaced by a zero. */
    private static BigDecimal needed(Reading r) throws NotScored {
        if (r.value() == null) {
            throw new NotScored("unit_mismatch".equals(r.missing()) ? "unit_mismatch" : "missing_input");
        }
        return r.value();
    }

    private static Ratio number(JsonNode r, String group, String name) {
        JsonNode n = r.path(group).path(name);
        if (!n.isNumber()) {
            throw new IllegalStateException("the rule has no number " + group + "." + name);
        }
        return Ratio.of(n.decimalValue());
    }

    private static final class NotScored extends Exception {
        private static final long serialVersionUID = 1;

        NotScored(String reason) {
            super(reason, null, false, false);
        }
    }
}
