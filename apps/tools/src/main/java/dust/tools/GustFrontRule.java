package dust.tools;

import java.math.BigDecimal;
import java.time.OffsetDateTime;

import com.fasterxml.jackson.databind.JsonNode;

import dust.tools.SampleDay.Forecast;
import dust.tools.SampleDay.Reading;

/** The sample gust front alert in rules/. It reads the pinned forecast only and is not part of the risk score. */
final class GustFrontRule {
    /** The gust now and, when there is an alert, the first step that raises it. A missing input gives a reason and no answer. */
    record Result(Reading now, Reading expected, String missing) {
    }

    final String name;
    private final int lookAhead;
    private final BigDecimal rise, reaches;

    GustFrontRule(JsonNode r) {
        name = r.required("rule_id").textValue() + "-" + r.required("version").textValue();
        lookAhead = r.required("look_ahead_minutes").intValue();
        rise = r.required("rise_kt").decimalValue();
        reaches = r.required("reaches_kt").decimalValue();
    }

    Result look(String airport, Forecast forecast, OffsetDateTime now) {
        Reading base = forecast.airports().at(airport, now, "gust"), hit = null;
        for (OffsetDateTime t = now; !t.isAfter(now.plusMinutes(lookAhead)); t = t.plusMinutes(SampleDay.STEP_MINUTES)) {
            Reading r = forecast.airports().at(airport, t, "gust");
            if (r.value() == null) {
                return new Result(base, null, "unit_mismatch".equals(r.missing()) ? "unit_mismatch" : "missing_input");
            }
            boolean rises = r.value().compareTo(base.value().add(rise)) >= 0;
            boolean arrives = base.value().compareTo(reaches) < 0 && r.value().compareTo(reaches) >= 0;
            if (hit == null && (rises || arrives)) {
                hit = r;
            }
        }
        return new Result(base, hit, null);
    }
}
