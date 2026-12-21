package dust.advisor;

import java.io.ByteArrayOutputStream;
import java.io.IOException;
import java.net.URI;
import java.net.http.HttpClient;
import java.net.http.HttpRequest;
import java.net.http.HttpResponse;
import java.nio.charset.StandardCharsets;
import java.util.concurrent.atomic.AtomicBoolean;
import java.util.regex.Pattern;

import javax.net.ssl.SSLException;

import com.fasterxml.jackson.core.JsonProcessingException;
import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;

/**
 * One model behind an address that speaks OpenAI chat completions. One call is one request: nothing is repeated and no
 * redirect is followed. The call has no limit of its own. The caller runs it on a thread that it interrupts at the
 * deadline, which ends the call at any point, also in the middle of a reply.
 */
final class Model {
    /** Why a model failed: a fixed word, and the HTTP status if there was one. Never text from the other side. */
    static final class Failed extends Exception {
        private static final long serialVersionUID = 1;
        final String word;
        final int status;

        Failed(String word, int status) {
            super(word, null, false, false);
            this.word = word;
            this.status = status;
        }

        Failed(String word) {
            this(word, 0);
        }

        /** Whether asking again cannot help, because a setting is wrong. */
        boolean settingIsWrong() {
            return word.equals("redirect") || word.equals("key_refused") || word.equals("unknown_model") || word.equals("not_https") || word.equals("certificate");
        }
    }

    private static final int LARGEST_REPLY = 1 << 20;
    private static final Pattern NO_SUCH_MODEL = Pattern.compile("model_not_found|\\b(unknown|invalid) model\\b|\\bmodel\\b.*\\b(not exist|not found|unknown|not available)\\b", Pattern.CASE_INSENSITIVE);

    final String name, label;
    private final String endpoint, key;
    private final HttpClient http;
    private final ObjectMapper json;
    /** What the last call said: "ok", or why the settings are wrong. Null before the first call. */
    private volatile String state;

    /** name: what the endpoint calls it. label: what the screen calls it. */
    Model(HttpClient http, ObjectMapper json, String endpoint, String key, String name, String label) {
        this.http = http;
        this.json = json;
        this.endpoint = endpoint.replaceAll("/+$", "");
        this.key = key;
        this.name = name;
        this.label = label;
    }

    /** Null while nothing is known, "ok", or the word for a wrong setting. A passing fault such as a timeout changes nothing. */
    String state() {
        return state;
    }

    JsonNode post(JsonNode body) throws Failed, InterruptedException {
        try {
            JsonNode reply = send(body);
            state = "ok";
            return reply;
        } catch (Failed e) {
            if (e.settingIsWrong()) {
                state = e.word;
            }
            throw e;
        }
    }

    private JsonNode send(JsonNode body) throws Failed, InterruptedException {
        if (!endpoint.startsWith("https://")) {
            throw new Failed("not_https");
        }
        HttpResponse<byte[]> r;
        AtomicBoolean tooLarge = new AtomicBoolean();
        try {
            HttpRequest q = HttpRequest.newBuilder(URI.create(endpoint + "/chat/completions")).header("Authorization", "Bearer " + key).header("Content-Type", "application/json")
                    .POST(HttpRequest.BodyPublishers.ofByteArray(json.writeValueAsBytes(body))).build();
            r = http.send(q, info -> {
                ByteArrayOutputStream all = new ByteArrayOutputStream();
                return HttpResponse.BodySubscribers.mapping(HttpResponse.BodySubscribers.ofByteArrayConsumer(part -> part.ifPresent(bytes -> {
                    if (all.size() + bytes.length > LARGEST_REPLY) {
                        tooLarge.set(true);
                        throw new IllegalStateException("too large");
                    }
                    all.writeBytes(bytes);
                })), nothing -> all.toByteArray());
            });
        } catch (SSLException e) {
            throw new Failed("certificate");
        } catch (IOException e) {
            throw new Failed(tooLarge.get() ? "malformed_reply" : "unreachable");
        } catch (IllegalArgumentException e) {   // its text can hold the key
            throw new Failed("not_configured");
        }
        int status = r.statusCode();
        if (status == 404 || status == 400 && saysNoSuchModel(r.body())) {
            throw new Failed("unknown_model", status);
        }
        if (status != 200) {
            throw new Failed(status == 401 || status == 403 ? "key_refused" : status == 429 ? "rate_limited" : status / 100 == 3 ? "redirect" : status / 100 == 5 ? "server_error" : "rejected", status);
        }
        try {
            JsonNode reply = json.readTree(r.body());
            if (reply != null && reply.isObject()) {
                return reply;
            }
        } catch (IOException e) {
            // answered below
        }
        throw new Failed("malformed_reply");
    }

    private boolean saysNoSuchModel(byte[] body) {
        try {
            JsonNode d = json.readTree(new String(body, StandardCharsets.UTF_8)), e = d == null || !d.has("error") ? d : d.get("error");
            return e != null && NO_SUCH_MODEL.matcher(e.path("code").asText() + " " + e.path("message").asText()).find();
        } catch (JsonProcessingException e) {
            return false;
        }
    }
}
