package dust.advisor;

import org.eclipse.microprofile.config.inject.ConfigProperty;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.fasterxml.jackson.databind.node.ArrayNode;
import com.fasterxml.jackson.databind.node.ObjectNode;

import jakarta.enterprise.context.ApplicationScoped;
import jakarta.inject.Inject;

/** The session and the picture of one moment for the dashboard. */
@ApplicationScoped
public class Advisor {
    private final ObjectMapper json;
    private final ToolServer tools;
    private final String ruleVersion;
    private volatile ReplaySession session;

    @Inject
    public Advisor(ObjectMapper json, @ConfigProperty(name = "dust.tools-url") String toolsUrl, @ConfigProperty(name = "dust.rule-version") String ruleVersion) {
        this(json, new HttpToolServer(json, toolsUrl), ruleVersion);
    }

    Advisor(ObjectMapper json, ToolServer tools, String ruleVersion) {
        this.json = json;
        this.tools = tools;
        this.ruleVersion = ruleVersion;
    }

    /** The session, made on first use: the tool server may start later than this service. */
    ReplaySession session() {
        ReplaySession s = session;
        if (s == null) {
            synchronized (this) {
                s = session;
                if (s == null) {
                    s = session = new ReplaySession(Scenario.of(tools.scenario()), ruleVersion, System.currentTimeMillis());
                }
            }
        }
        return s;
    }

    ObjectNode describe() {
        ReplaySession s = session();
        Snapshot now = s.freeze();
        ObjectNode out = frame(now);
        out.set("scenario", s.scenario().raw());
        return out;
    }

    ObjectNode move(JsonNode body) {
        long epoch = epoch(body, 2);
        if (!body.path("time").isTextual()) {
            throw Refused.badRequest("Send the time as text, HH:MM.");
        }
        session().moveTo(epoch, body.get("time").textValue());
        return describe();
    }

    ObjectNode reset(JsonNode body) {
        session().reset(epoch(body, 1));
        return describe();
    }

    /** The epoch the caller saw. The body has this many fields and no others. */
    private static long epoch(JsonNode body, int fields) {
        JsonNode epoch = body == null ? null : body.get("session_epoch");
        if (epoch == null || body.size() != fields || !epoch.isIntegralNumber() || !epoch.canConvertToLong()) {
            throw Refused.badRequest("Send session_epoch, for the clock also time, and nothing else.");
        }
        return epoch.longValue();
    }

    /** Everything the dashboard shows for one moment, from one snapshot: the reports, the forecasts and each flight. */
    ObjectNode view(String time, String rule) {
        ReplaySession s = session();
        Answer a = new Answer(json, s, tools, s.freeze(time, rule));
        ArrayNode airports = json.createArrayNode();
        s.scenario().airports().forEach(airports::add);
        for (String airport : s.scenario().airports()) {
            a.call("get_airport_report", json.createObjectNode().put("airport", airport));
        }
        a.call("dust_forecast", json.createObjectNode().put("time", Snapshot.clock(a.snapshot().replayTime())).set("airports", airports));
        a.call("visibility_forecast", json.createObjectNode().set("airports", airports.deepCopy()));
        for (String flight : s.scenario().flights()) {
            for (String tool : new String[] {"flight_risk_score", "flight_options", "connection_check"}) {
                a.call(tool, json.createObjectNode().put("flight", flight));
            }
        }
        ObjectNode out = frame(a.snapshot()).put("fixed", time != null || rule != null);
        out.set("calls", a.finish());
        return out;
    }

    private ObjectNode frame(Snapshot s) {
        ObjectNode out = json.createObjectNode().put("as_of", s.asOf());
        out.set("snapshot", json.valueToTree(s));
        return out;
    }
}
