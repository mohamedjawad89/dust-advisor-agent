package dust.advisor;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.junit.jupiter.api.Assertions.assertThrows;
import static org.junit.jupiter.api.Assertions.assertTrue;

import java.io.IOException;
import java.util.ArrayList;
import java.util.HashMap;
import java.util.List;
import java.util.Map;
import java.util.concurrent.TimeUnit;

import org.junit.jupiter.api.Test;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.node.JsonNodeFactory;
import com.fasterxml.jackson.databind.node.ObjectNode;

class GroupsTest {
    private static final String AT = "@" + "cluster.local";   // what the proxy adds to a name without an @
    private long now = Long.MAX_VALUE - TimeUnit.MINUTES.toNanos(1), took;
    private boolean silent;
    private final Map<String, String> accounts = new HashMap<>(Map.of("t1", "presenter", "t2", "presenter" + AT, "t3", "ann"));
    private final Map<String, List<String>> members = new HashMap<>(Map.of("dust-presenters", List.of("presenter"), "dust-viewers", List.of("ann")));
    private final List<String> asked = new ArrayList<>();
    private final Groups groups = new Groups(this::cluster, () -> now);

    private JsonNode cluster(String path, JsonNode body) throws IOException {
        asked.add(path.substring(path.lastIndexOf('/') + 1));
        now += took;
        if (silent) {
            throw new IOException("made-up");
        }
        ObjectNode out = JsonNodeFactory.instance.objectNode();
        if (body != null) {
            String name = accounts.get(body.path("spec").path("token").asText());
            out.put("kind", "TokenReview").putObject("status").put("authenticated", name != null).putObject("user").put("username", name == null ? "somebody" : name);
            return out;
        }
        String group = asked.get(asked.size() - 1);
        out.put("kind", "Group").putObject("metadata").put("name", group);
        members.get(group).forEach(out.putArray("users")::add);
        return out;
    }

    private void refused(String code, String token) {
        assertEquals(code, assertThrows(Refused.class, () -> groups.caller(token)).code);
    }

    private void later(long seconds) {
        now += TimeUnit.SECONDS.toNanos(seconds);
    }

    /** Two accounts that the proxy names alike. Only one of them is in a group. */
    @Test
    void lookAlikes() {
        assertTrue(groups.caller("t1").presenter());
        refused("not_in_group", "t2");
        assertFalse(groups.caller("t3").presenter());
        assertEquals("presenter", groups.caller("t1").name());
        members.put("dust-presenters", List.of("presenter" + AT));
        later(10);
        refused("not_in_group", "t1");
        assertTrue(groups.caller("t2").presenter());
    }

    @Test
    void askedAgainAfterTenSeconds() {
        groups.caller("t3");
        later(9);
        groups.caller("t3");
        assertEquals(List.of("tokenreviews", "dust-viewers", "dust-presenters"), asked);
        members.put("dust-viewers", List.of());
        later(1);
        refused("not_in_group", "t3");
        assertEquals(6, asked.size());
    }

    @Test
    void aTokenThatHasEnded() {
        groups.caller("t3");
        accounts.remove("t3");
        later(10);
        refused("not_signed_in", "t3");
        silent = true;
        refused("groups_unavailable", "t3");   // it is forgotten, so an earlier answer does not count
    }

    @Test
    void fiveMinutesWithoutTheCluster() {
        groups.caller("t3");
        silent = true;
        later(299);
        assertEquals("ann", groups.caller("t3").name());
        refused("groups_unavailable", "t1");   // never seen before
        later(1);
        refused("groups_unavailable", "t3");
        silent = false;
        later(2);
        assertEquals("ann", groups.caller("t3").name());
    }

    /** The five minutes end while the cluster is being asked. */
    @Test
    void theEndIsLookedAtAfterTheQuestion() {
        groups.caller("t3");
        silent = true;
        later(298);
        took = TimeUnit.SECONDS.toNanos(3);
        refused("groups_unavailable", "t3");
    }

    @Test
    void notAskedAtOnceAfterAFailure() {
        silent = true;
        refused("groups_unavailable", "t1");
        refused("groups_unavailable", "t3");
        assertEquals(1, asked.size());
        silent = false;
        later(2);
        assertTrue(groups.caller("t1").presenter());
    }

    @Test
    void onlySoManyTokensAreKept() {
        for (int i = 0; i < 1001; i++) {
            accounts.put("x" + i, "ann");
            groups.caller("x" + i);
        }
        int before = asked.size();
        groups.caller("x1000");
        assertEquals(before, asked.size());
        groups.caller("x0");
        assertEquals(before + 1, asked.size());
    }
}
