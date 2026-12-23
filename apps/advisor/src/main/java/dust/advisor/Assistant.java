package dust.advisor;

import java.time.Duration;
import java.util.ArrayList;
import java.util.HashSet;
import java.util.List;
import java.util.Set;
import java.util.concurrent.Callable;
import java.util.concurrent.ExecutionException;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.concurrent.Future;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.TimeoutException;
import java.util.function.Supplier;

import org.jboss.logging.Logger;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.fasterxml.jackson.databind.node.ArrayNode;
import com.fasterxml.jackson.databind.node.JsonNodeFactory;
import com.fasterxml.jackson.databind.node.ObjectNode;

/**
 * One question to a model that may call the tools. Every question stands alone. The first model is asked, and when it fails
 * the second one, from the start. Both share one deadline, four rounds, eight tool calls and one retry after a refused answer.
 */
final class Assistant {
    /** The whole question, and the most that the first and the second model get of it. */
    record Limits(Duration total, Duration first, Duration second) {
    }

    /** What became of a question. calls are those of the model that ended it. text only with ANSWER and RECORDED. */
    record Outcome(Kind kind, String model, String modelInReply, List<AnswerCheck.Part> text, Answer calls, List<Failure> failures, int rounds, int toolCalls) {
    }

    enum Kind {
        /** Checked, with the values put in. */
        ANSWER,
        /** The check refused the text. The tool results stay. */
        WITHHELD,
        /** The model says that the question is not about the demo. */
        OUTSIDE,
        /** No model gave a usable answer. */
        UNAVAILABLE,
        /** No model gave a usable answer, but there is one from earlier. */
        RECORDED
    }

    record Failure(int model, String word, int status) {
    }

    /** What both models share. A model that ran out of time may still count for a moment, so the next one gets a copy. */
    private static final class Budget {
        private int rounds, calls;
        private boolean retried;

        synchronized Budget copy() {
            Budget b = new Budget();
            b.rounds = rounds;
            b.calls = calls;
            b.retried = retried;
            return b;
        }

        synchronized void round() throws Model.Failed {
            if (rounds >= ROUNDS) {
                throw new Model.Failed("too_many_rounds");
            }
            rounds++;
        }

        synchronized void toolCalls(int n) throws Model.Failed {
            if (calls + n > CALLS) {
                throw new Model.Failed("too_many_tool_calls");
            }
            calls += n;
        }

        synchronized boolean retry() {
            if (retried || rounds >= ROUNDS) {
                return false;
            }
            return retried = true;
        }
    }

    static final int ROUNDS = 4, CALLS = 8, ANSWER_TOKENS = 800;
    /** 8,000 tokens in, counted as three characters each. A guess on the high side for JSON, not a count of the model's own. */
    static final int LONGEST_REQUEST = 24_000;
    /** The whole reply of a model to a question that is not about the demo. */
    static final String OUTSIDE = "OUTSIDE";
    private static final Logger LOG = Logger.getLogger(Assistant.class);
    private static final String INSTRUCTIONS = """
            You help an airline dispatcher to understand a sample dust storm and its effect on sample flights. All data is invented.

            Use the tools to look things up. Never answer from memory. Ask for several tools at once when you can: you have few turns.
            Each tool result lists its values as evidence, each with an id such as e12.

            How to write the answer:
            - Where a value belongs, write only its reference in double braces, such as {{e12}}. The value and its unit are put in for you.
            - Never write a number, a time or a unit yourself, neither as digits nor as a word. This holds for "one", "half" and "noon" too.
            - Name the flight, written as in the schedule, before the values about it. Name the airport before the values about an airport. Use a sentence for each flight.
            - Say "below the sample minimum" or "not below the sample minimum" only where a tool result says so for the value in that sentence. Do not compare or rank values in any other way, do not calculate, and do not say that one cause weighs more than another.
            - Cite the level of a flight. Do not choose it yourself.
            - Write an aircraft as in the schedule, before the values about it. Say "over the sample limit" or "not over the sample limit" only where a tool result says so for that aircraft, and speak of an alert only for an airport whose result has one.
            - Before you speak of the alternate, look at its lowest forecast in the time after the diverted arrival, and say so when it goes below the sample minimum.
            - Never write of wind shear, of inspections or checks, or of the state of an aircraft.
            - Never call a flight safe or cleared. Explain, and leave the decision to the dispatcher.
            - An option that is not available has a reason. You may explain the reason, but never suggest that option.
            - Say that a delay, the alternate or holding is available, or not available, only as flight_options says for that flight. Never recommend an option, never say that the dispatcher should take one, and never write an order such as: divert the flight. Write that the flight can divert.
            - Use plain English in at most six short sentences, without tables.

            If the question is not about the sample flights, the sample airports, the sample aircraft, the sample storm, the sample rules or the sample manual, reply with this one word and nothing else: OUTSIDE
            """;

    private final ObjectMapper json;
    private final List<Model> models;
    private final Limits limits;
    private final ExecutorService threads = Executors.newVirtualThreadPerTaskExecutor();

    /** models: the first one, and a second one if there is one. */
    Assistant(ObjectMapper json, List<Model> models, Limits limits) {
        this.json = json;
        this.models = models;
        this.limits = limits;
    }

    List<Model> models() {
        return models;
    }

    /**
     * One short call to each model, both at the same time, with the key this service started with. "ok", or a fixed word for
     * what is wrong. The limits of the questions do not count these calls.
     */
    synchronized List<String> probe() {
        List<Future<Void>> calls = models.stream().map(m -> threads.<Void>submit(() -> {
            ObjectNode body = json.createObjectNode().put("model", m.name).put("max_tokens", 20);
            body.putArray("messages").addObject().put("role", "user").put("content", "Say OK.");
            JsonNode said = m.post(body).path("choices").path(0).path("message").path("content");
            if (!said.isTextual() || said.textValue().isBlank()) {
                throw new Model.Failed("malformed_reply");
            }
            return null;
        })).toList();
        long end = System.nanoTime() + limits.second().toNanos();
        List<String> out = new ArrayList<>();
        for (Future<Void> c : calls) {
            try {
                c.get(Math.max(0, end - System.nanoTime()), TimeUnit.NANOSECONDS);
                out.add("ok");
            } catch (TimeoutException e) {
                out.add("timeout");
            } catch (ExecutionException e) {
                out.add(e.getCause() instanceof Model.Failed f ? f.word : "failed");
            } catch (InterruptedException e) {
                Thread.currentThread().interrupt();
                out.add("failed");
            } finally {
                c.cancel(true);
            }
        }
        return out;
    }

    /** When a question that starts now must have its answer, on the clock of System.nanoTime(). */
    long deadline() {
        return System.nanoTime() + limits.total().toNanos();
    }

    /** What instead gives, or failed when it takes longer than until end. Nothing starts when no time is left. */
    Outcome until(long end, Callable<Outcome> instead, Outcome failed) {
        long time = end - System.nanoTime();
        if (time <= 0) {
            return failed;
        }
        Future<Outcome> running = threads.submit(instead);
        try {
            return running.get(time, TimeUnit.NANOSECONDS);
        } catch (TimeoutException e) {
            LOG.warn("there was no time left for a recorded answer");
            return failed;
        } catch (InterruptedException e) {
            Thread.currentThread().interrupt();
            return failed;
        } catch (ExecutionException e) {
            if (e.getCause() instanceof Refused r) {
                throw r;
            }
            throw new IllegalStateException("the recorded answer failed: " + e.getCause().getClass().getName());
        } finally {
            running.cancel(true);
        }
    }

    /** start makes a fresh set of tool calls, all on the same snapshot. flight is one of the schedule, or null. end is from deadline(). */
    Outcome ask(String question, String flight, AnswerCheck check, Supplier<Answer> start, Trace trace, long end) {
        Budget budget = new Budget();
        List<Failure> failures = new ArrayList<>();
        for (int i = 0; i < 2; i++) {
            if (i >= models.size()) {
                failures.add(new Failure(i, "not_configured", 0));
                continue;
            }
            Model model = models.get(i);
            Budget mine = budget.copy();
            // the rest of the time, and nothing is asked when there is none
            long time = Math.min(end - System.nanoTime(), (i == 0 ? limits.first() : limits.second()).toNanos());
            if (time <= 0) {
                failures.add(new Failure(i, "timeout", 0));
                continue;
            }
            Model.Failed why;
            long began = trace.now();
            // The time covers all of it: connecting, the last byte of a reply, the tools and the check.
            Future<Outcome> running = threads.submit(() -> converse(model, question, flight, check, start.get(), mine, trace));
            try {
                Outcome o = running.get(time, TimeUnit.NANOSECONDS);
                trace.step("attempt", model.label, began, "ok");
                return new Outcome(o.kind(), o.model(), o.modelInReply(), o.text(), o.calls(), failures, o.rounds(), o.toolCalls());
            } catch (TimeoutException e) {
                running.cancel(true);
                why = new Model.Failed("timeout");
            } catch (InterruptedException e) {
                running.cancel(true);
                Thread.currentThread().interrupt();
                why = new Model.Failed("timeout");
            } catch (ExecutionException e) {
                if (e.getCause() instanceof Refused r) {
                    trace.step("attempt", model.label, began, r.code);
                    throw r;   // the tool server or the replay, not the model: another model cannot help
                }
                if (!(e.getCause() instanceof Model.Failed f)) {
                    throw new IllegalStateException("the assistant failed: " + e.getCause().getClass().getName());   // its text could hold anything
                }
                why = f;
            }
            LOG.warnf("%s model: %s%s", i == 0 ? "first" : "second", why.word, why.status == 0 ? "" : ", status " + why.status);
            failures.add(new Failure(i, why.word, why.status));
            trace.step("attempt", model.label, began, why.word);
            budget = mine.copy();
        }
        Budget used = budget.copy();
        return new Outcome(Kind.UNAVAILABLE, null, null, null, null, failures, used.rounds, used.calls);
    }

    private Outcome converse(Model model, String question, String flight, AnswerCheck check, Answer answer, Budget budget, Trace trace) throws Model.Failed, InterruptedException {
        ArrayNode messages = json.createArrayNode();
        messages.addObject().put("role", "system").put("content", flight == null ? INSTRUCTIONS : INSTRUCTIONS + "\nSelected flight: " + flight + "\n");
        messages.addObject().put("role", "user").put("content", question);
        ObjectNode body = json.createObjectNode().put("model", model.name);
        body.set("messages", messages);
        body.set("tools", tools());
        body.put("max_tokens", ANSWER_TOKENS).put("temperature", 0);
        boolean corrected = false;
        while (true) {
            if (body.toString().length() > LONGEST_REQUEST) {
                throw new Model.Failed("too_long");
            }
            budget.round();
            long began = trace.now();
            JsonNode reply = model.post(body);
            trace.step("model", model.label, began, "ok");
            JsonNode message = reply.path("choices").path(0).path("message");
            List<ToolCall> calls = calls(reply, message);
            String said = message.path("content").textValue();
            if (calls.isEmpty()) {
                if (said.strip().equals(OUTSIDE)) {
                    return done(Kind.OUTSIDE, model, reply, null, answer, budget);
                }
                began = trace.now();
                AnswerCheck.Result r = check.check(said, answer.evidence(), answer.options());
                trace.check(began, r);
                if (r.problem() == null) {
                    return done(Kind.ANSWER, model, reply, r.parts(), answer, budget);
                }
                LOG.infof("the check refused an answer: %s", r.code());
                if (!budget.retry()) {
                    return done(Kind.WITHHELD, model, reply, null, answer, budget);
                }
                messages.addObject().put("role", "assistant").put("content", said);
                messages.addObject().put("role", "user").put("content", "This answer was not accepted: " + r.problem() + ". Write the whole answer again.");
                continue;
            }
            boolean invalid = calls.stream().anyMatch(c -> c.problem() != null);
            if (invalid && corrected) {
                throw new Model.Failed("invalid_tool_call");
            }
            corrected |= invalid;
            if (invalid) {
                trace.step("tool", "not run", trace.now(), "invalid_tool_call");   // the names are text of the model
            }
            if (!invalid) {
                budget.toolCalls(calls.size());   // before any of them runs
            }
            ObjectNode asked = messages.addObject().put("role", "assistant").put("content", said);
            for (ToolCall c : calls) {
                asked.withArray("tool_calls").addObject().put("id", c.id()).put("type", "function").putObject("function").put("name", c.tool()).put("arguments", c.arguments());
            }
            for (ToolCall c : calls) {
                ObjectNode content = invalid ? json.createObjectNode().put("error", c.problem() == null ? "not run, because another call was wrong" : c.problem()) : run(c, answer, trace);
                messages.addObject().put("role", "tool").put("tool_call_id", c.id()).put("content", content.toString());
            }
        }
    }

    private static Outcome done(Kind kind, Model model, JsonNode reply, List<AnswerCheck.Part> text, Answer answer, Budget budget) {
        Budget used = budget.copy();
        return new Outcome(kind, model.label, reply.path("model").textValue(), text, answer, null, used.rounds, used.calls);
    }

    /** Runs one tool and returns what the model sees: everything but the snapshot. */
    private ObjectNode run(ToolCall c, Answer answer, Trace trace) throws InterruptedException {
        if (Thread.interrupted()) {
            throw new InterruptedException();
        }
        long began = trace.now();
        JsonNode result = answer.call(c.tool(), c.parsed());
        trace.tool(c.tool(), began, result, c.parsed());
        ObjectNode out = json.createObjectNode();
        if (result.path("status").asText().equals("error")) {
            return out.put("error", result.path("error").path("message").asText());
        }
        ArrayNode values = out.putArray("evidence");
        for (JsonNode e : result.path("evidence")) {
            ObjectNode v = values.addObject();
            for (String k : List.of("evidence_id", "subject", "airport", "field", "value", "unit", "valid_time", "missing_reason")) {
                if (e.has(k) && (k.equals("value") || !e.get(k).isNull())) {
                    v.set(k, e.get(k));
                }
            }
        }
        if (result.has("options")) {
            out.set("options", result.get("options"));
        }
        return out;
    }

    /** The tool calls of a reply, or Failed when it does not have the agreed form. A call without a name cannot be corrected. */
    private static List<ToolCall> calls(JsonNode reply, JsonNode message) throws Model.Failed {
        List<ToolCall> out = new ArrayList<>();
        Set<String> ids = new HashSet<>();
        JsonNode all = message.path("tool_calls");
        boolean good = reply.path("model").isTextual() && message.isObject() && (all.isArray() || all.isNull() || all.isMissingNode())
                && !reply.path("choices").path(0).path("finish_reason").asText().equals("length");   // cut off in the middle
        for (JsonNode c : all) {
            JsonNode f = c.path("function");
            good &= c.path("id").isTextual() && ids.add(c.path("id").textValue()) && f.path("name").isTextual() && !f.path("name").textValue().isBlank() && f.path("arguments").isTextual();
            if (good) {
                out.add(ToolCall.of(c.path("id").textValue(), f.path("name").textValue(), f.path("arguments").textValue()));
            }
        }
        if (!good || out.isEmpty() && !message.path("content").isTextual()) {
            throw new Model.Failed("malformed_reply");
        }
        return out;
    }

    /** Names, descriptions and arguments exactly as in contracts/tools.json. */
    static ArrayNode tools() {
        ArrayNode out = JsonNodeFactory.instance.arrayNode();
        for (JsonNode t : Evidence.TOOLS) {
            ObjectNode f = out.addObject().put("type", "function").putObject("function");
            f.set("name", t.get("name"));
            f.set("description", t.get("description"));
            f.set("parameters", t.get("arguments"));
        }
        return out;
    }
}
