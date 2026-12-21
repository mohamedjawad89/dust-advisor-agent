package dust.advisor;

import com.fasterxml.jackson.annotation.JsonProperty;

/** What one answer is about. Frozen when the question starts and sent with every tool call of that answer. */
record Snapshot(
        @JsonProperty("scenario_id") String scenarioId,
        @JsonProperty("scenario_version") String scenarioVersion,
        @JsonProperty("replay_time") String replayTime,
        @JsonProperty("forecast_issue") String forecastIssue,
        @JsonProperty("rule_version") String ruleVersion,
        @JsonProperty("session_epoch") long sessionEpoch,
        @JsonProperty("request_id") String requestId) {

    /** Shown with every answer, also when the replay has moved on. */
    String asOf() {
        return "As of " + clock(replayTime) + ", forecast issued " + clock(forecastIssue) + ", rule v" + ruleVersion;
    }

    static String clock(String time) {
        return time.substring(11, 16);
    }
}
