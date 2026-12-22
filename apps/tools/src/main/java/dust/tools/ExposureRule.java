package dust.tools;

import java.math.BigDecimal;
import java.time.OffsetDateTime;
import java.util.Comparator;
import java.util.List;

import com.fasterxml.jackson.databind.JsonNode;

import dust.tools.SampleDay.Flight;
import dust.tools.SampleDay.Reading;

/** The sample dust exposure in rules/: what one aircraft collected from the start of the replay, from reports only. */
final class ExposureRule {
    final String name;
    final BigDecimal limit;
    private final BigDecimal flightFactor;

    ExposureRule(JsonNode r) {
        name = r.required("rule_id").textValue() + "-" + r.required("version").textValue();
        limit = r.required("sample_limit").decimalValue();
        flightFactor = r.required("take_off_or_landing_factor").decimalValue();
    }

    /** The dose at the replay time, or the reason there is none. A missing report is never counted as zero dust. */
    Reading dose(SampleDay day, String aircraft, OffsetDateTime now) {
        List<Flight> legs = day.flights.values().stream().filter(f -> f.aircraft().equals(aircraft)).sorted(Comparator.comparing(Flight::departure)).toList();
        BigDecimal dose = BigDecimal.ZERO;
        String place = day.aircraft.get(aircraft);
        OffsetDateTime since = day.from;
        int next = 0;
        for (OffsetDateTime t = day.from; !t.isAfter(now); t = t.plusMinutes(SampleDay.STEP_MINUTES)) {
            BigDecimal units = BigDecimal.ZERO;
            // a whole quarter hour on the ground, ending now
            boolean onGround = place != null && !t.minusMinutes(SampleDay.STEP_MINUTES).isBefore(since);
            if (onGround && (next == legs.size() || !legs.get(next).departure().isBefore(t))) {
                Reading r = day.observed.at(place, t, "dust_index");
                if (r.value() == null) {
                    return missing(r);
                }
                units = units.add(r.value());
            }
            // take-offs and landings of this step, in their order
            while (next < legs.size()) {
                Flight f = legs.get(next);
                boolean takesOff = place != null;
                if (!SampleDay.nextStep(takesOff ? f.departure() : f.arrival()).equals(t)) {
                    break;
                }
                Reading r = day.observed.at(takesOff ? f.from() : f.to(), t, "dust_index");
                if (r.value() == null) {
                    return missing(r);
                }
                units = units.add(r.value().multiply(flightFactor));
                if (takesOff) {
                    place = null;
                } else {
                    place = f.to();
                    since = f.arrival();
                    next++;
                }
            }
            dose = dose.add(units);
        }
        return new Reading(dose, now, null);
    }

    private static Reading missing(Reading r) {
        return Reading.none("unit_mismatch".equals(r.missing()) ? "unit_mismatch" : "missing_input");
    }
}
