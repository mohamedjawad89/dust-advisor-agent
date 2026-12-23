package dust.advisor;

import com.fasterxml.jackson.databind.JsonNode;

/** The tool server. Both calls throw Refused when it does not answer as the contract says. */
interface ToolServer {
    JsonNode scenario();

    /** A tool request of the contract in, a tool result of the contract out. */
    JsonNode call(JsonNode request);

    /** The same tool server for work that ends at this System.nanoTime(): a call gets at most what is left, and none starts after it. */
    ToolServer until(long end);
}
