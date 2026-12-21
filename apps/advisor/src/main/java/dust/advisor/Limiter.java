package dust.advisor;

import java.time.Duration;
import java.util.ArrayDeque;
import java.util.Deque;
import java.util.HashMap;
import java.util.Map;
import java.util.function.LongSupplier;

/**
 * How many questions may be asked. The model gateway sees only this service, so limits for each person are kept here, in
 * memory: after a restart they start again. A refused question does not count.
 */
final class Limiter {
    static final int A_MINUTE = 5, AT_ONCE = 3, A_DAY = 200;
    private static final long MINUTE = Duration.ofMinutes(1).toNanos(), DAY = Duration.ofDays(1).toNanos();

    private static final class User {
        private final Deque<Long> starts = new ArrayDeque<>();
        private boolean asking;
    }

    private final LongSupplier clock;
    private final Map<String, User> users = new HashMap<>();
    private final Deque<Long> all = new ArrayDeque<>();
    private int asking;

    /** clock counts nanoseconds and never goes back. */
    Limiter(LongSupplier clock) {
        this.clock = clock;
    }

    /** Takes a place for one question, or Refused with the reason. Give it back with leave. */
    synchronized void enter(String name) {
        long now = clock.getAsLong();
        drop(all, now, DAY);
        users.values().forEach(u -> drop(u.starts, now, MINUTE));
        users.values().removeIf(u -> !u.asking && u.starts.isEmpty());
        User user = users.getOrDefault(name, new User());
        if (user.asking) {
            throw refused("one_at_a_time", "Your last question is still being answered.");
        }
        if (user.starts.size() >= A_MINUTE) {
            throw refused("too_fast", "You can ask " + A_MINUTE + " questions a minute. Wait a moment.");
        }
        if (all.size() >= A_DAY) {
            throw refused("day_limit", "The assistant has answered as many questions as it may in 24 hours.");
        }
        if (asking >= AT_ONCE) {
            throw refused("busy", "The assistant is answering others. Try again in a moment.");
        }
        user.asking = true;
        user.starts.add(now);
        all.add(now);
        asking++;
        users.put(name, user);
    }

    synchronized void leave(String name) {
        users.get(name).asking = false;
        asking--;
    }

    private static void drop(Deque<Long> starts, long now, long time) {
        while (!starts.isEmpty() && now - starts.peek() >= time) {
            starts.remove();
        }
    }

    private static Refused refused(String code, String message) {
        return new Refused(429, code, message);
    }
}
