package dust.advisor;

import java.util.Locale;
import java.util.Map;
import java.util.Optional;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.locks.ReentrantLock;
import java.util.function.Consumer;

import org.eclipse.microprofile.config.inject.ConfigProperty;
import org.jboss.logging.Logger;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.fasterxml.jackson.databind.node.ArrayNode;
import com.fasterxml.jackson.databind.node.ObjectNode;

import jakarta.enterprise.context.ApplicationScoped;
import jakarta.inject.Inject;

/** The session and the picture of one moment for the dashboard. */
@ApplicationScoped
public class Advisor {
    private static final int LONGEST_QUESTION = 500;
    private static final long VIEW = TimeUnit.SECONDS.toNanos(10);
    private static final Map<Assistant.Kind, String> MESSAGES = Map.of(
            Assistant.Kind.ANSWER, "Numbers matched to tool results",
            Assistant.Kind.WITHHELD, "Explanation withheld: check failed",
            Assistant.Kind.OUTSIDE, "I can only answer questions about the sample flights and the sample dust storm.",
            Assistant.Kind.UNAVAILABLE, "The assistant is unavailable.",
            Assistant.Kind.RECORDED, "Recorded answer");
    private static final Logger LOG = Logger.getLogger(Advisor.class);
    private static final Logger TRACES = Logger.getLogger("dust.trace");
    private final ObjectMapper json;
    private final ToolServer tools;
    private final String ruleVersion;
    private final Assistant assistant;
    private final Recorded recorded;
    private final Limiter limiter = new Limiter(System::nanoTime);
    private final Consumer<ObjectNode> traces;
    private final ReentrantLock starting = new ReentrantLock();
    private volatile ReplaySession session;

    @Inject
    public Advisor(ObjectMapper json, @ConfigProperty(name = "dust.tools-url") String toolsUrl, @ConfigProperty(name = "dust.rule-version") String ruleVersion,
            Assistant assistant, @ConfigProperty(name = "advisor.recorded-file") Optional<String> recordedFile,
            @ConfigProperty(name = "dust.trace.url") Optional<String> traceUrl, @ConfigProperty(name = "dust.trace.experiment") String traceExperiment,
            @ConfigProperty(name = "dust.trace.token-file") Optional<String> traceToken) {
        this(json, new HttpToolServer(json, toolsUrl), ruleVersion, assistant, Recorded.read(json, recordedFile), traces(json, traceUrl, traceExperiment, traceToken));
    }

    /** Every trace goes to the log. With an address of MLflow it also goes there, through the queue of TraceStore. */
    static Traces traces(ObjectMapper json, Optional<String> url, String experiment, Optional<String> tokenFile) {
        if (url.isEmpty() || url.get().isBlank()) {
            LOG.info("traces go to the log only: no address of the trace store is set");
            return new Traces(null);
        }
        return new Traces(new TraceStore(json, url.get(), experiment, tokenFile.map(java.nio.file.Path::of), java.time.Duration.ofSeconds(5), TraceStore.QUEUE));
    }

    /** The log line, and the trace store when there is one. Closed when the service stops. */
    static final class Traces implements Consumer<ObjectNode>, AutoCloseable {
        private final TraceStore store;

        Traces(TraceStore store) {
            this.store = store;
        }

        @Override
        public void accept(ObjectNode t) {
            TRACES.info(t);
            if (store != null) {
                store.accept(t);
            }
        }

        @Override
        public void close() {
            if (store != null) {
                store.close();
            }
        }
    }

    /** At shutdown the trace store counts and logs what it could not send. */
    @jakarta.annotation.PreDestroy
    void stop() {
        if (traces instanceof Traces t) {
            t.close();
        }
    }

    /** traces gets what happened during each question. It must not wait for anything. */
    Advisor(ObjectMapper json, ToolServer tools, String ruleVersion, Assistant assistant, Recorded recorded, Consumer<ObjectNode> traces) {
        this.json = json;
        this.tools = tools;
        this.ruleVersion = ruleVersion;
        this.assistant = assistant;
        this.recorded = recorded;
        this.traces = traces;
    }

    /** The session, made on first use: the tool server may start later than this service. */
    ReplaySession session() {
        return session(System.nanoTime() + VIEW);
    }

    /** The same, given up at end: also when others who came first are still waiting for the schedule. */
    private ReplaySession session(long end) {
        if (session != null) {
            return session;
        }
        try {
            if (!starting.tryLock(end - System.nanoTime(), TimeUnit.NANOSECONDS)) {
                throw Refused.unavailable();
            }
        } catch (InterruptedException e) {
            Thread.currentThread().interrupt();
            throw Refused.unavailable();
        }
        try {
            if (session == null) {
                session = new ReplaySession(Scenario.of(tools.until(end).scenario()), ruleVersion, System.currentTimeMillis());
            }
            return session;
        } finally {
            starting.unlock();
        }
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

    /** Everything the dashboard shows for one moment, from one snapshot: the reports, the forecasts, each flight, the gust front alerts and each aircraft. All calls share ten seconds; when they are over it refuses, and there is no part of a view. */
    ObjectNode view(String time, String rule) {
        long end = System.nanoTime() + VIEW;
        ReplaySession s = session(end);
        Answer a = new Answer(json, s, tools.until(end), s.freeze(time, rule));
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
        for (String airport : s.scenario().airports()) {
            a.call("gust_front_alert", json.createObjectNode().put("airport", airport));
        }
        for (String aircraft : s.scenario().aircraft()) {
            a.call("aircraft_exposure", json.createObjectNode().put("aircraft_or_flight", aircraft));
        }
        ObjectNode out = frame(a.snapshot()).put("fixed", time != null || rule != null);
        out.set("calls", a.finish());
        if (System.nanoTime() - end >= 0) {   // the work here after the last answer counts too
            LOG.warn("a view was ready too late");
            throw Refused.unavailable();
        }
        return out;
    }

    /**
     * Asks the assistant about the present moment. Takes {"question": ..., "flight": ...}, the flight only if one is
     * selected. user is for the limits.
     */
    ObjectNode ask(JsonNode body, String user) {
        String question = body == null ? null : body.path("question").textValue(), flight = body == null ? null : body.path("flight").textValue();
        if (question == null || question.isBlank() || question.length() > LONGEST_QUESTION || question.chars().anyMatch(c -> Character.isISOControl(c) && c != '\n') || body.size() != (body.has("flight") ? 2 : 1)) {
            throw Refused.badRequest("Send a question of at most " + LONGEST_QUESTION + " characters, if you like the selected flight, and nothing else.");
        }
        ReplaySession s = session();
        if (body.has("flight") && (flight == null || !s.scenario().flights().contains(flight))) {
            throw Refused.badRequest("There is no such flight in the schedule.");
        }
        Trace trace = new Trace(s.scenario());
        Snapshot snapshot = s.freeze();
        limiter.enter(user);
        long end = assistant.deadline();   // for the models, a recorded answer, their tools and the checks together
        Assistant.Outcome o = null;
        String ended = "failed";
        try {
            AnswerCheck check = new AnswerCheck(s.scenario());
            o = assistant.ask(question, flight, check, () -> new Answer(json, s, tools, snapshot), trace, end);
            if (o.kind() == Assistant.Kind.UNAVAILABLE) {
                Assistant.Outcome failed = o;
                o = assistant.until(end, () -> recorded.instead(failed, question, flight, check, new Answer(json, s, tools, snapshot), trace), failed);
            }
            ObjectNode out = show(o, s, snapshot);
            ended = out.get("outcome").textValue();
            return out;
        } catch (Refused e) {
            ended = e.code;
            throw e;
        } finally {
            limiter.leave(user);
            try {
                traces.accept(trace.finish(json, snapshot, flight, ended, o));
            } catch (RuntimeException e) {
                LOG.errorf("a trace is lost: %s", e.getClass().getName());   // never a reason to lose the answer
            }
        }
    }

    private ObjectNode show(Assistant.Outcome o, ReplaySession s, Snapshot snapshot) {
        ObjectNode out = frame(snapshot).put("outcome", o.kind().name().toLowerCase(Locale.ROOT)).put("message", MESSAGES.get(o.kind()));
        if (o.model() != null) {
            out.put("model", o.model()).put("model_in_reply", o.modelInReply());
        }
        if (o.text() != null) {
            ArrayNode text = out.putArray("text");
            o.text().stream().filter(p -> !p.text().isEmpty()).forEach(p -> {
                ObjectNode part = text.addObject().put("text", p.text());
                if (p.evidence() != null) {
                    part.put("evidence_id", p.evidence());
                }
            });
        }
        ArrayNode failed = out.putArray("failed");
        o.failures().forEach(f -> failed.addObject().put("model", f.model() == 0 ? "first" : "second").put("reason", f.word()));
        out.put("rounds", o.rounds()).put("tool_calls", o.toolCalls());
        // asked last: it refuses when the replay was reset in the meantime
        out.set("calls", o.calls() == null ? new Answer(json, s, tools, snapshot).finish() : o.calls().finish());
        return out;
    }

    /** Whether the assistant can be asked, as far as the last calls showed. A reason is a fixed word. */
    ObjectNode ready() {
        ObjectNode out = json.createObjectNode();
        ArrayNode models = json.createArrayNode();
        boolean any = false;
        for (Model m : assistant.models()) {
            boolean wrong = m.state() != null && !m.state().equals("ok");
            any |= !wrong;
            models.addObject().put("model", m.label).put("state", m.state() == null ? "not_asked_yet" : m.state());
        }
        out.put("ready", any).put("reason", any ? null : assistant.models().isEmpty() ? "not_configured" : "settings_wrong").set("models", models);
        return out;
    }

    private ObjectNode frame(Snapshot s) {
        ObjectNode out = json.createObjectNode().put("as_of", s.asOf());
        out.set("snapshot", json.valueToTree(s));
        return out;
    }
}
