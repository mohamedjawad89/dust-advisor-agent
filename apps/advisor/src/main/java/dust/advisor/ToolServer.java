package dust.advisor;

import com.fasterxml.jackson.databind.JsonNode;

/** The tool server. Both calls throw Refused when it does not answer as the contract says. */
interface ToolServer {
    JsonNode scenario();

    /** A tool request of the contract in, a tool result of the contract out. */
    JsonNode call(JsonNode request);
}
