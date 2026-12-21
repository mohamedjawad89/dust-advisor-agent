package dust.advisor;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertThrows;

import java.util.concurrent.TimeUnit;

import org.junit.jupiter.api.Test;

class LimiterTest {
    private long now = Long.MAX_VALUE - TimeUnit.HOURS.toNanos(1);   // the clock of Java may start anywhere and run over
    private final Limiter limiter = new Limiter(() -> now);

    private void refused(String code, String user) {
        Refused e = assertThrows(Refused.class, () -> limiter.enter(user));
        assertEquals(code, e.code);
        assertEquals(429, e.status);
    }

    private void ask(String user) {
        limiter.enter(user);
        limiter.leave(user);
    }

    @Test
    void oneQuestionAtATimeForEachPerson() {
        limiter.enter("a");
        now += TimeUnit.MINUTES.toNanos(5);
        refused("one_at_a_time", "a");
        limiter.enter("b");
        limiter.leave("a");
        limiter.enter("a");
    }

    @Test
    void fiveAMinuteForEachPerson() {
        for (int i = 0; i < 5; i++) {
            ask("a");
            now += TimeUnit.SECONDS.toNanos(10);
        }
        refused("too_fast", "a");
        ask("b");
        now += TimeUnit.SECONDS.toNanos(10) - 1;
        refused("too_fast", "a");
        now += 1;                                    // the first one is a minute old
        ask("a");
        refused("too_fast", "a");
    }

    @Test
    void threeAtATimeForAll() {
        for (String user : new String[] {"a", "b", "c"}) {
            limiter.enter(user);
        }
        for (int i = 0; i < 10; i++) {
            refused("busy", "d");                    // does not count for d
        }
        limiter.leave("b");
        limiter.enter("d");
        refused("busy", "b");
    }

    @Test
    void twoHundredInTwentyFourHours() {
        for (int i = 0; i < 200; i++) {
            ask("user " + i % 50);
            now += TimeUnit.MINUTES.toNanos(1);
        }
        refused("day_limit", "new");
        now += TimeUnit.MINUTES.toNanos(24 * 60 - 200) - 1;
        refused("day_limit", "new");
        now += 1;
        ask("new");
        refused("day_limit", "new");
    }
}
