package dust.advisor;

import java.time.LocalTime;
import java.time.OffsetDateTime;
import java.time.format.DateTimeParseException;
import java.util.UUID;

/**
 * The one replay clock. The presenter moves it, viewers see it, and there is one copy of this service. A question takes
 * a snapshot of it once, so moving the clock never changes a running answer; a reset makes the answer stale.
 */
final class ReplaySession {
    /** Time and epoch always change and are read together. */
    record State(OffsetDateTime time, long epoch) {
    }

    private final Scenario scenario;
    private final String activeRule;
    private volatile State state;

    /** The first epoch must differ from every one before a restart, or an old click would still count. The caller takes it from
     * the wall clock in milliseconds. That holds as long as the clock of the machine is not set back; nothing is stored. */
    ReplaySession(Scenario scenario, String activeRule, long firstEpoch) {
        this.scenario = scenario;
        this.activeRule = activeRule;
        if (!scenario.rules().contains(activeRule)) {
            throw new IllegalStateException("the tool server has no rule version " + activeRule);
        }
        state = new State(scenario.from(), firstEpoch);
    }

    State state() {
        return state;
    }

    Scenario scenario() {
        return scenario;
    }

    String activeRule() {
        return activeRule;
    }

    /** Moves the clock on. The caller names the epoch it saw, so that a late click cannot move a replay that was reset. */
    synchronized State moveTo(long epoch, String hhmm) {
        OffsetDateTime time = step(hhmm);
        if (epoch != state.epoch()) {
            throw Refused.stale();
        }
        if (time.isBefore(state.time())) {
            throw new Refused(409, "earlier_time", "The replay only runs forward. Reset it to go back.");
        }
        return state = new State(time, epoch);
    }

    /** Back to the start with a new epoch. Every running answer is stale from here on. A second click resets only once. */
    synchronized State reset(long epoch) {
        if (epoch != state.epoch()) {
            throw Refused.stale();
        }
        return state = new State(scenario.from(), state.epoch() + 1);
    }

    /** A snapshot of the live clock with the active rule. */
    Snapshot freeze() {
        State s = state;
        return snapshot(s, s.time(), activeRule, UUID.randomUUID().toString());
    }

    /** A view fixed at one time and rule version, whatever the clock shows. Null means as the clock has it. */
    Snapshot freeze(String hhmm, String rule) {
        State s = state;
        if (rule != null && !scenario.rules().contains(rule)) {
            throw Refused.badRequest("There is no such rule version.");
        }
        return snapshot(s, hhmm == null ? s.time() : step(hhmm), rule == null ? activeRule : rule, UUID.randomUUID().toString());
    }

    boolean isCurrent(Snapshot s) {
        return s.sessionEpoch() == state.epoch();
    }

    private Snapshot snapshot(State s, OffsetDateTime time, String rule, String request) {
        return new Snapshot(scenario.id(), scenario.version(), Scenario.text(time), Scenario.text(scenario.issueAt(time)), rule, s.epoch(), request);
    }

    private OffsetDateTime step(String hhmm) {
        try {
            if (hhmm != null && hhmm.length() == 5) {
                OffsetDateTime t = scenario.from().with(LocalTime.parse(hhmm));
                if (t.isBefore(scenario.from())) {
                    t = t.plusDays(1);   // the replay crosses midnight and is shorter than a day, so a time of day stands for one moment
                }
                if (t.getMinute() % 15 == 0 && !t.isAfter(scenario.to())) {
                    return t;
                }
            }
        } catch (DateTimeParseException e) {
            // answered below
        }
        throw Refused.badRequest("The time must be a quarter hour of the replay, HH:MM.");
    }
}
