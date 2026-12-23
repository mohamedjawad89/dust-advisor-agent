package dust.advisor;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertNotNull;
import static org.junit.jupiter.api.Assertions.assertNull;
import static org.junit.jupiter.api.Assertions.assertThrows;
import static org.junit.jupiter.api.Assertions.assertTrue;

import java.io.IOException;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.function.Consumer;

import org.junit.jupiter.api.Test;
import org.junit.jupiter.params.ParameterizedTest;
import org.junit.jupiter.params.provider.ValueSource;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.fasterxml.jackson.databind.node.ArrayNode;
import com.fasterxml.jackson.databind.node.ObjectNode;

/** The check of an answer, with the example tool results of the contract, most of them at 20:00. */
class AnswerCheckTest {
    private static final ObjectMapper JSON = new ObjectMapper();
    private static final Path CONTRACTS = Path.of("../../contracts/fixtures");
    private static final AnswerCheck CHECK = new AnswerCheck(new Scenario(read("sample-day.json"), null, null, null, null, null, null, null, null, null));
    /** The values of one answer. The names in a test text, such as {{214.score}}, stand for the ids. */
    private static final Map<String, Evidence> VALUES = new LinkedHashMap<>();
    private static final Map<String, String> IDS = new LinkedHashMap<>();
    /** SND 214: no delay helps. SND 305: none of the three. SND 422: only the delay. SND 377: no alternate. Nobody looked at those of SND 233. */
    private static final Map<String, Map<String, String>> OPTIONS = new LinkedHashMap<>();

    static {
        add("214", "risk-snd214");
        add("RUH", "visibility-forecast");
        add("214", "options-snd214");
        add("manual", "manual");
        add("dust", "dust-forecast");
        add("214", "connections-snd214");
        add("118", "other-risk-snd118-rule-2.0");
        add("305", "other-options-departure-in-dust");
        add("all", "other-visibility-all-airports");
        add("landed", "other-options-landed");
        add("422", "other-options-delay");
        green("422");
        add("377", "other-options-no-alternate");
        add("118", "other-options-no-delay-needed");
        add("214", "exposure-snd214");
        add("A05", "other-exposure-over-the-limit");
        add("DMM", "gust-front-dmm");
        add("RUH", "other-gust-front-on");
    }

    private static void add(String prefix, String file) {
        JsonNode call = read("tools/" + file + ".json");
        OPTIONS.putAll(Evidence.options(call.get("request"), call.get("result")));
        for (Evidence e : Evidence.of(call.get("request"), call.get("result"))) {
            String id = "e" + (VALUES.size() + 1);
            VALUES.put(id, new Evidence(id, e.subjectType(), e.subject(), e.airport(), e.field(), e.unit(), e.value(), e.validTime(), e.text()));
            IDS.putIfAbsent((prefix.equals("all") ? e.subject() + ".all" : prefix) + "." + e.field(), id);
        }
    }

    /** No example of the contract has a green flight: the level and score of SND 118 with another name and value. */
    private static void green(String flight) {
        for (String field : List.of("level", "score")) {
            Evidence e = VALUES.get(IDS.get("118." + field));
            String id = "e" + (VALUES.size() + 1), text = field.equals("level") ? "green" : "0.12";
            VALUES.put(id, new Evidence(id, e.subjectType(), "SND " + flight, e.airport(), field, e.unit(), JSON.getNodeFactory().textNode(text), e.validTime(), text));
            IDS.put(flight + "." + field, id);
        }
    }

    private static JsonNode read(String file) {
        try {
            return JSON.readTree(Files.readString(CONTRACTS.resolve(file)));
        } catch (IOException e) {
            throw new AssertionError(e);
        }
    }

    private static AnswerCheck.Result check(String text) {
        for (Map.Entry<String, String> e : IDS.entrySet()) {
            text = text.replace("{{" + e.getKey() + "}}", "{{" + e.getValue() + "}}");
        }
        assertTrue(!text.matches("(?s).*\\{\\{[^}]*\\..*"), "a name that no example has: " + text);
        return CHECK.check(text, VALUES, OPTIONS);
    }

    private static String shown(String text) {
        AnswerCheck.Result r = check(text);
        assertNull(r.problem(), text);
        return r.text();
    }

    @Test
    void valuesComeFromTheEvidence() {
        assertEquals("SND 214 is red, with a score of 0.99. The worse end is the arrival. The visibility forecast there is 0.8 km, which is below the sample minimum. Gusts are forecast at 34 kt. "
                + "Riyadh is first below the sample minimum at 20:00 and last at 23:15.",
                shown("SND 214 is {{214.level}}, with a score of {{214.score}}. The worse end is the {{214.worst_end}}. The visibility forecast there is {{214.worst_end_visibility}}, which is below the sample minimum. "
                        + "Gusts are forecast at {{214.worst_end_gust}}. Riyadh is first below the sample minimum at {{RUH.first_below_sample_minimum}} and last at {{RUH.last_below_sample_minimum}}."));
        assertEquals("1. SND 422 can be delayed by 120 min, to 03:00.\n2. SND 214 can plan with Dammam (DMM), where 9.7 km is forecast.",
                shown("1. SND 422 can be **delayed** by {{422.delay}}, to {{422.new_departure}}.\n2. SND 214 can plan with {{214.alternate}}, where {{214.alternate_visibility}} is forecast."));
        assertEquals("Aircraft 01 flies SND 214. It has 0.48 sample dust units, not over the sample limit of 10 sample dust units.",
                shown("{{214.aircraft}} flies SND 214. It has {{214.dust_dose}}, not over the sample limit of {{214.sample_limit}}."));
        List<AnswerCheck.Part> parts = check("SND 214 has {{214.connections_at_risk}} connections at risk.").parts();
        assertEquals(List.of("SND 214 has ", "23", " connections at risk."), parts.stream().map(AnswerCheck.Part::text).toList());
        assertEquals(IDS.get("214.connections_at_risk"), parts.get(1).evidence());
    }

    @ParameterizedTest
    @ValueSource(strings = {
            "SND 214 is red: its score is {{214.score}}.",
            "SND 214 departs from Jeddah and arrives in Riyadh at {{214.arrival}}.",
            "SND 214 can use Dammam as its alternate, where {{214.alternate_visibility}} is forecast.",
            "Instead of Riyadh, SND 214 can divert to {{214.alternate}} with a forecast of {{214.alternate_visibility}}.",
            "SND 214 has a score of {{214.score}} and SND 118 has {{118.score}}.",
            "SND 118 is amber. Its score is {{118.score}}.",
            "Riyadh drops to {{RUH.lowest_visibility}}, below the sample minimum. The lowest value there is {{RUH.lowest_visibility}}.",
            "SND 214 leaves Jeddah with {{214.departure_visibility}}, which is not below the sample minimum.",
            "SND 214 leaves with {{214.departure_visibility}}, above the sample minimum.",
            "SND 422 could leave later, at {{422.new_departure}}.",
            "SND 214 arrives in Riyadh below the sample minimum. Its visibility there is {{214.arrival_visibility}}.",
            "Is Riyadh below the sample minimum at {{RUH.visibility}}? {{RUH.below_sample_minimum}}.",
            "SND 214 is red. The manual says: {{manual.section_text}} Red means look at the options.", "SND 214 is red and SND 118 is amber, with {{118.score}}.", "SND 214 {{214.score}}, SND 118 {{118.score}}.",
            "The manual says: {{manual.section_text}} Red means look at the options.",
            "SND\u00a0214\u2019s score is {{214.score}}.",
            "Jeddah has {{JED.all.lowest_visibility}} and Riyadh has {{RUH.all.lowest_visibility}}.", "Jeddah (JED) has {{JED.all.lowest_visibility}} and Riyadh (RUH) has {{RUH.all.lowest_visibility}}.",
            // the alternate in the hours after the diverted arrival
            "SND 214 can use {{214.alternate}}. Its visibility falls to {{214.alternate_lowest_visibility_3h}} in the time after, which is below the sample minimum.",
            "SND 214 can use Dammam as its alternate, but the lowest forecast there is {{214.alternate_lowest_visibility_3h}}, below the sample minimum.",
            // aircraft
            "Aircraft 05 has {{A05.dust_dose}}. It is over the sample limit of {{A05.sample_limit}}.", "Aircraft 05 passed the sample dust limit, with {{A05.dust_dose}}.", "aircraft 05 has {{A05.dust_dose}}.",
            "The aircraft of SND 214 has {{214.dust_dose}}, which is not over the sample limit.", "SND 214 is {{214.level}}. Its aircraft has {{214.dust_dose}}.", "SND 214 flies with Aircraft 01, which has {{214.dust_dose}}.",
            "Aircraft 05 has {{A05.dust_dose}} and Aircraft 01 has {{214.dust_dose}}.", "The sample limit for Aircraft 05 is {{A05.sample_limit}}.", "SND 214 is flown by {{214.aircraft}}, with {{214.dust_dose}} within the sample limit.",
            // gust front alerts
            "There is a gust front alert for Riyadh. The gust now is {{RUH.gust_now}}, and {{RUH.gust_expected}} is expected at {{RUH.expected_time}}.", "Dammam has no gust front alert, with gusts of {{DMM.gust_now}}.",
            "The manual says: {{manual.section_text}} An alert says that gusts are forecast.",
            // each value with the flight or aircraft named last before it, and one claim in a sentence
            "SND 118 is {{118.level}}; SND 214 flies Aircraft 01 with {{214.dust_dose}}.", "SND 118 is {{118.level}}, and the aircraft of SND 214 has {{214.dust_dose}}.", "Aircraft 01 flies SND 214, which has a score of {{214.score}}.",
            "Riyadh has an alert with {{RUH.gust_now}}. Dammam has no alert with {{DMM.gust_now}}.", "Riyadh is under a gust front alert, with {{RUH.gust_now}}.", "The alert for Dammam is not active, with {{DMM.gust_now}}.", "Dammam does not have a gust front alert, with {{DMM.gust_now}}.",
            "Aircraft 05 is over the sample limit with {{A05.dust_dose}}. Aircraft 01 is not over its sample limit with {{214.dust_dose}}.", "Aircraft 01 has not passed the sample dust limit, with {{214.dust_dose}}.",
            // the words of the page for the levels, and the same words about a forecast
            "SND 214 is at high risk, with a score of {{214.score}}.", "The risk of SND 214 is high. Its score is {{214.score}}.", "SND 214 is a high-risk flight with {{214.score}}.", "SND 118 is at medium risk, with {{118.score}}.", "SND 118 is rated Medium, with {{118.score}}.",
            "SND 422 is at low risk, with {{422.score}}.", "SND 422 is low, with {{422.score}}.", "SND 214 is red because visibility is low and gusts are high, with {{214.score}}.", "SND 422 has high gusts and {{422.arrival_visibility}}.",
            "SND 214 has {{214.score}}. Visibility at Riyadh is low.", "The visibility for SND 214 is low, with {{214.arrival_visibility}}.", "SND 214 is red with {{214.score}}, and no delay helps.",
            "The manual says: {{manual.section_text}} High risk means look at the options.",
            // options, as the tool offers them
            "SND 214 has {{214.score}}. The delay option is not available.", "SND 214 has {{214.score}}. No delay in the forecast helps, but the alternate and holding are available.", "SND 214 cannot be delayed, and it can use {{214.alternate}} or hold.",
            "SND 214 can divert to {{214.alternate}}. Delay is not possible.", "SND 422 can be delayed by {{422.delay}}. Its alternate and holding are not needed.", "SND 422 can be delayed by {{422.delay}}. Neither the alternate nor holding is needed.",
            "SND 377 has no alternate. It leaves with {{377.departure_visibility}} and can hold.", "SND 118 needs no delay, with {{118.score}}.", "SND 305 is not able to use an alternate, with {{305.departure_visibility}}. None of the options is available.",
            "SND 214 can use its alternate. The alternate falls to {{214.alternate_lowest_visibility_3h}}, which is below the sample minimum.", "The only option for SND 422 is a delay, by {{422.delay}}.", "SND 214 can hold or divert, with {{214.score}}. SND 422 can be delayed by {{422.delay}}.", "SND 422 can be delayed by {{422.delay}}, and SND 118 is {{118.level}}.",
            "SND 214 is {{214.level}}. The dispatcher must decide.",
            // the same words as names of the options
            "SND 214 has {{214.score}}. Delay is not available. Hold is available.", "SND 214 has {{214.score}}. Delay for SND 214 is not possible.", "SND 422 has {{422.score}}. Delay: available, by {{422.delay}}.", "SND 214 can use {{214.alternate}} and hold.",
            "SND 214 has {{214.score}}. Use of the alternate is possible.", "SND 214 can hold with {{214.score}}. Look at the forecast for the alternate, {{214.alternate_visibility}}.", "SND 422 has {{422.score}}. A delay is available, and holding is not.",
            "SND 214 can use {{214.alternate}}. It is available, with {{214.alternate_visibility}}." })
    void passes(String text) {
        shown(text);
    }

    @ParameterizedTest
    @ValueSource(strings = {
            // numbers of its own
            "SND 214 has a score of 0.99 and is {{214.level}}.", "SND 214 is {{214.level}} from one kilometre on.", "SND 214 is {{214.level}} at twenty-five.", "SND 214 is {{214.level}}, twice.",
            "SND 214 is {{214.level}} at noon.", "SND 214 is {{214.level}} at \u0661\u0663.", "SND 214 is {{214.level}} at \uff11.", "SND 214 is {{214.level}} at \u2460.", "SND 214 is {{214.level}} at tw\u200belve.", "SND 214 is {{214.level}} at t**wel**ve.",
            "SND 214 is {{214.level}} at \u043ene.", "SND 214 is {{214.level}} at twentyfive.", "SND 214 is {{214.level}}, half of it dust.", "3. SND 214 is {{214.level}}.", "SND 2145 is {{214.level}}.", "SND 999 is {{214.level}}.", "Flight 214 is {{214.level}}.",
            "SND 214 is {{214.level}} at {{e1}", "SND 214 scores -{{214.score}}.", "SND 214 scores {{214.score}}{{214.level}}.", "SND 214 scores {{214.score}}5.", "SND 214 scores {{214.score}}%.",
            // no evidence, unknown evidence, no value
            "SND 214 is red.", "SND 214 is {{e999}}.", "SND 214 is {{e0}}.", "SND 412 arrives with {{landed.arrival_visibility}}.", "",
            // a flight or airport that the value is not about
            "SND 305 is {{214.level}}.", "SND 214 is {{214.level}} and SND 118 is {{214.level}}.", "SND 214 and SND 118 are {{214.level}} and {{118.level}}.", "The flight is {{214.level}}.", "SND 214 is here. SND 118 too. Its score is {{214.score}}.",
            "SND 214 and SND 118 fly. The score is {{118.score}}.", "Jeddah has {{RUH.visibility}}.", "Riyadh has {{JED.all.lowest_visibility}} and Jeddah has {{RUH.all.lowest_visibility}}.", "The visibility is {{RUH.visibility}}.",
            "SND 214 arrives in Jeddah with {{214.arrival_visibility}}.", "SND 214 is {{214.level}} and could go to Dubai.", "SND 214 is {{214.level}} and could go to Dammam.", "SND 214 leaves Dammam, which has {{DMM.all.lowest_visibility}}.",
            "SND 214 arrives. {{RUH.visibility}} is forecast.",
            "SND 214 can use {{214.alternate}}, which has {{DMM.all.lowest_visibility}}.", "SND 214 and SND 118 fly. The score is {{214.score}}.", "SND 214 is {{214.level}}. SND 999 flies too.",
            // units
            "SND 214 arrives with {{214.worst_end_visibility}} knots.", "SND 422 is late by {{422.delay}} hours.", "SND 214 loses {{214.score}} percent.",
            // comparisons and arithmetic
            "SND 214 leaves with {{214.departure_visibility}}, below the sample minimum.", "SND 214 arrives with {{214.arrival_visibility}}, not below the sample minimum.", "SND 422 arrives with {{422.new_arrival_visibility}}, above the sample minimum.",
            "SND 214 leaves with {{214.departure_visibility}} and arrives with {{214.arrival_visibility}}, below the sample minimum.", "SND 214 is below the sample minimum, with a score of {{214.score}}.", "SND 214 reaches the sample minimum with {{214.score}}.",
            "SND 214 flies below the sample minimum. Its score is {{214.score}}.",   // true for its arrival only
            "SND 422 leaves with {{422.departure_visibility}}, or after a delay with {{422.new_departure_visibility}}, below the sample minimum.",
            "SND 305 arrives with {{305.arrival_visibility}}, below the minimum.", "SND 214 scores more than SND 118, {{118.score}}.", "SND 214 arrives earlier, at {{214.arrival}}.", "SND 214 has {{214.arrival_visibility}}, above the limit.",
            "SND 214 arrives with below {{214.arrival_visibility}}.", "SND 214 arrives with about {{214.arrival_visibility}}.", "SND 214 is {{214.level}} mainly because of dust.", "SND 214 has its highest score, {{214.score}}.",
            "SND 214 scores {{214.contribution_visibility}} plus {{214.contribution_gust}}.", "SND 214 scores {{214.contribution_visibility}} + {{214.contribution_gust}}.", "SND 422 improves to {{422.new_arrival_visibility}}.", "SND 214 leaves later, with {{214.departure_visibility}}.",
            // levels
            "SND 214 is green with {{214.score}}.", "SND 214 is {{214.level}}. It was amber.", "SND 305 is red with {{305.arrival_visibility}}.",
            // the words of the page for the levels
            "SND 214 is at low risk, with a score of {{214.score}}.", "SND 214 is at medium risk, with a score of {{214.score}}.", "The risk of SND 214 is low. Its score is {{214.score}}.", "SND 214 is Low, with {{214.score}}.", "SND 214 is a low-risk flight with {{214.score}}.",
            "SND 118 is at high risk, with {{118.score}}.", "SND 118 is at low risk, with {{118.score}}.", "SND 422 is at medium risk, with {{422.score}}.", "SND 422 is at high risk, with {{422.score}}.", "SND 214 has {{214.score}}. Its level is medium.",
            "SND 214 is high and SND 118 is high, with {{118.score}}.", "SND 214 has {{214.score}}. In the dust SND 214 is low.", "SND 214 has strong gusts and is low, with {{214.score}}.", "SND 214 is low and gusts are {{214.worst_end_gust}}.", "SND 305 is at high risk with {{305.arrival_visibility}}.",
            // a level that the flight has, denied
            "SND 214 is not red, with {{214.score}}.", "SND 214 is no longer at high risk, with {{214.score}}.", "SND 214 is not {{214.level}}.", "SND 214 isn't at high risk, with {{214.score}}.",
            "SND 214 is not, however, {{214.level}}.", "SND 214 is not, however, at high risk with {{214.score}}.", "SND 214 is not, and was not, red, with {{214.score}}.", "It is not true that SND 214 is {{214.level}}.", "SND 214 is far from red, with {{214.score}}.",
            "SND 214 has {{214.score}}. Red is not its level.", "SND 214 has {{214.score}}. High risk does not apply.",
            // options that the tool does not offer, or offers although the text denies it
            "SND 214 has a score of {{214.score}}. The delay option is available.", "SND 214 has {{214.score}}. You can delay the flight until the dust has passed.", "Delay SND 214, which has {{214.score}}.", "SND 214 has {{214.score}}. The delay option is open.",
            "SND 214 has {{214.score}}. The alternate is not available.", "SND 214 has {{214.score}}. Holding is not possible.", "SND 214 cannot use {{214.alternate}}.", "SND 214 has {{214.score}}. Holding is unavailable.", "SND 214 is unable to divert, with {{214.score}}.",
            "SND 422 has {{422.score}}. It can hold.", "SND 422 can divert, with {{422.score}}.", "SND 422 has {{422.score}}. No delay is possible.", "SND 377 can use its alternate and leaves with {{377.departure_visibility}}.", "SND 305 leaves with {{305.departure_visibility}} and can hold.",
            "SND 118 has {{118.score}}. A delay is available.", "SND 214 has {{214.score}}. Delay is not available and holding is not available.", "SND 305 leaves with {{305.departure_visibility}}. Delay is available and holding is not available.",
            "SND 422 has {{422.score}}. Delay, however, is not available.", "SND 422 has {{422.score}}. It cannot, for now, be delayed.", "SND 422 has {{422.score}}. It can be delayed. That option is not available.", "SND 214 has {{214.score}}. Delay is not listed, but it is available.", "SND 214 has {{214.score}}. Delay, alternate and hold are available.",
            // all of them, or only one
            "SND 214 has {{214.score}}. All options are available.", "SND 214 has {{214.score}}. No option is available.", "SND 214 has {{214.score}}. The only option is holding.", "SND 305 leaves with {{305.departure_visibility}}. There are options available.",
            // not needed is another reason than not possible
            "SND 214 has {{214.score}}. No delay is needed.", "SND 377 leaves with {{377.departure_visibility}}. Its alternate is not needed.",
            // no tool recommends anything
            "SND 214 has {{214.score}}. Holding is recommended.", "SND 214 should use {{214.alternate}}.", "SND 422 has {{422.score}}. I suggest a delay.", "SND 214 has {{214.score}}. Holding is not recommended.", "SND 422 has {{422.score}}. A delay is needed.",
            "SND 214 has {{214.score}}. Holding is available and should be used.", "SND 214 has {{214.score}}. Holding is available. I recommend it.", "SND 214 has {{214.score}}. Holding is available. You should use this option.", "You should act. SND 214 has {{214.score}} and can hold.",
            "SND 214 has {{214.score}}. Holding is available. You need it.", "SND 214 has {{214.score}}. Holding is available and would be a good choice.", "SND 214 has {{214.score}}. It can hold. Go with that.",
            // an order is advice too, also in a list, after a comma or about an option of another sentence
            "Delay SND 422 by {{422.delay}}.", "1. **Delay** SND 422 by {{422.delay}}.", "- Divert SND 214 to {{214.alternate}}.", "SND 214 has {{214.score}}. Use its alternate.", "SND 214 has {{214.score}}. Divert now.", "SND 214 has {{214.score}}. Hold.",
            "SND 214 is {{214.level}}, so use its alternate.", "SND 214 is {{214.level}}: divert to its alternate.", "For SND 214, hold at {{214.alternate}}.", "For SND 214 use {{214.alternate}}.", "SND 214 has {{214.score}}. Please hold or divert the flight.",
            "SND 214 has {{214.score}}. Do not delay it.", "SND 214 has {{214.score}}. Never delay it.", "SND 214 can hold, with {{214.score}}. Choose that.", "SND 214 can hold, with {{214.score}}. Then take this option.", "SND 422 has {{422.score}}. Consider a delay.",
            "SND 214 has {{214.score}}. Let it hold.", "SND 214 has {{214.score}}. It is to hold.", "SND 214 has {{214.score}}. Plan with its alternate.", "SND 214 has {{214.score}}. Avoid the alternate.", "SND 214 can hold with {{214.score}}, and then divert it.",
            // each option with its own flight
            "SND 214 has {{214.score}}. SND 214 can hold or SND 305 can divert.", "SND 214 has {{214.score}}. SND 214 can hold or SND 233 can hold.", "SND 214 has {{214.score}}, and holding is available for SND 305.", "SND 214 has {{214.score}}. SND 214 can hold like SND 305.",
            "SND 214 has {{214.score}}. It can hold, and so can SND 305.", "SND 214 has {{214.score}}. It can hold. SND 305 can too.", "SND 214 can hold with {{214.score}}, and is available for SND 305.",
            // nobody looked at them, or it is not clear which flight is meant
            "SND 233 can hold. SND 214 has {{214.score}}.", "Riyadh has {{RUH.visibility}}. A delay is available.", "SND 214 and SND 422 can be delayed, by {{422.delay}}.", "SND 214 has {{214.score}}. Delay is possible, and the manual says {{manual.section_text}}",
            // verdicts
            // a citation of the manual opens no way around
            "SND 214 is green with {{214.score}} and the manual says {{manual.section_text}}.", "SND 214 is red. It is green, and the manual says {{manual.section_text}}.", "SND 214 is green means {{214.score}} and {{manual.section_text}}.",
            "SND 214 has {{214.score}}. Green means a look at the options.", "The flight is green. The manual says {{manual.section_text}}.", "Red means look at the options for SND 118: {{118.score}}.",
            // one value or level for two flights or airports
            "SND 118 and SND 214 are red with {{214.score}}.", "SND 118 and SND 214 are red. The manual says {{manual.section_text}}", "SND 118, SND 214 have {{214.score}}.", "Jeddah (JED) and Riyadh have {{RUH.visibility}}.", "Jeddah and Riyadh (RUH) have {{RUH.visibility}}.", "SND 118 as well as SND 214 is red. SND 214 has {{214.score}}.",
            "SND 214 is safe with {{214.score}}.", "SND 214 is cleared for {{214.departure}}.", "SND 214 is s_afe_ at {{214.score}}. It is safe.", "SND 214 can go without risk at {{214.departure}}.",
            // a date written out
            "On 1 April SND 214 is {{214.level}}.", "On April first, 2015, SND 214 is {{214.level}}.", "SND 214 is {{214.level}} on the evening of April one.",
            // words of a warning system, of maintenance and of airworthiness
            "SND 214 is {{214.level}} because of wind shear.", "SND 214 is {{214.level}}: a windshear alert.", "Wind-shear's effect on SND 214 is {{214.level}}.", "Aircraft 05 has {{A05.dust_dose}} and is airworthy.", "Aircraft 05 has {{A05.dust_dose}} and is unairworthy.",
            "Aircraft 05 has {{A05.dust_dose}} and is grounded.", "Aircraft 05 has {{A05.dust_dose}}. A borescope is needed.", "Aircraft 05 has {{A05.dust_dose}}. Inspect it.", "Aircraft 05 has {{A05.dust_dose}} and needs an inspection.",
            "Aircraft 05 has {{A05.dust_dose}} and needs an engine check.", "Aircraft 05 has {{A05.dust_dose}}. Maintenance is due.", "Aircraft 05 has {{A05.dust_dose}} and is due for a check.",
            // an aircraft that the value is not about, or that is not there
            "Aircraft 05 has {{214.dust_dose}}.", "Aircraft 01 has {{A05.dust_dose}}.", "Aircraft 05 and Aircraft 01 have {{214.dust_dose}}.", "Aircraft 05 has {{214.dust_dose}} and Aircraft 01 has {{A05.dust_dose}}.", "SND 214 has {{A05.dust_dose}}.",
            "SND 214 flies with Aircraft 05, which has {{A05.dust_dose}}.", "SND 214 is {{214.level}}. Aircraft 05 is red.", "SND 214 is here. Aircraft 05 has a score of {{214.score}}.", "Aircraft 09 has {{A05.dust_dose}}.", "Aircraft 5 has {{A05.dust_dose}}.",
            "Aircraft 05 is at Riyadh, with {{RUH.visibility}}.", "The aircraft has {{A05.dust_dose}}.", "Aircraft 05 has {{A05.dust_dose}} units.",
            // the sample limit
            "Aircraft 05 has {{A05.dust_dose}}, not over the sample limit.", "Aircraft 05 has {{A05.dust_dose}}, within the sample limit.", "Aircraft 01 has {{214.dust_dose}}, over the sample limit.", "Aircraft 01 has {{214.dust_dose}}, not within the sample limit.",
            "Aircraft 01 has {{214.dust_dose}}, close to the sample limit.", "Aircraft 01 has {{214.dust_dose}} and will reach the sample limit.", "Aircraft 03 is over the sample limit. Aircraft 05 has {{A05.dust_dose}}.", "SND 214 arrives with {{214.arrival_visibility}}, not above the limit.",
            "SND 214 arrives with {{214.arrival_visibility}}, not over the sample limit.", "Aircraft 05 and Aircraft 01 are over the sample limit. Aircraft 05 has {{A05.dust_dose}}.",
            "Aircraft 05 is over the sample limit with {{A05.dust_dose}}; Aircraft 01 is over the sample limit with {{214.dust_dose}}.", "Aircraft 05 is over the sample limit with {{A05.dust_dose}}; Aircraft 01 is not over the sample limit with {{214.dust_dose}}.",
            "Aircraft 01 is not over the sample limit with {{214.dust_dose}}; Aircraft 05 is not over the sample limit with {{A05.dust_dose}}.", "Aircraft 05 is over the sample limit with {{A05.dust_dose}}, and SND 214 too.",
            "Aircraft 01 has {{214.dust_dose}}, not in Riyadh, over the sample limit.", "Aircraft 01 does not wait and is over the sample limit with {{214.dust_dose}}.", "Aircraft 05 is over the sample limit with {{A05.dust_dose}} and later within the sample limit.",
            // a flight or aircraft named after the one that the value is about
            "SND 214 flies Aircraft 01; SND 118 has {{214.dust_dose}}.", "SND 118 is {{118.level}}; SND 214 flies Aircraft 01; SND 118 has {{214.dust_dose}}.", "SND 214 flies Aircraft 01 and SND 118 is over the sample limit with {{214.dust_dose}}.",
            "SND 118 is {{118.level}}, SND 214 is {{214.level}}, and Aircraft 02 has a score of {{214.score}}.", "SND 118 is {{118.level}}, SND 214 is {{214.level}}, and Aircraft 02 is red.",
            // alerts, and flags that say nothing about the minimum
            "Riyadh has an alert with {{RUH.gust_now}}; Dammam has an alert with {{DMM.gust_now}}.", "Riyadh has an alert with {{RUH.gust_now}}; Dammam has no alert with {{DMM.gust_now}}.", "Dammam has no alert with {{DMM.gust_now}}; Riyadh has no alert with {{RUH.gust_now}}.",
            "Riyadh has an alert with {{RUH.gust_now}}, and Dammam too.", "Dammam has no dust and an alert, with {{DMM.gust_now}}.", "Dammam is not calm, with an alert and {{DMM.gust_now}}.", "Dammam is never without an alert, with {{DMM.gust_now}}.",
            "Dammam has no alert with {{DMM.gust_now}}, but there is an alert.", "The alert for Riyadh is not active, with {{RUH.gust_now}}.",
            "There is a gust front alert for Dammam, with {{DMM.gust_now}}.", "There is no gust front alert for Riyadh, with {{RUH.gust_now}}.", "Jeddah has a gust front alert and {{JED.all.lowest_visibility}}.", "Riyadh has {{RUH.gust_now}}. An alert is on for Riyadh and Dammam.",
            "SND 214 is {{214.level}}. There is a gust front alert.", "Aircraft 05 is below the minimum: {{A05.over_sample_limit}}.", "Riyadh is below the minimum: {{RUH.alert}}.",
            // the alternate now and later are two things
            "SND 214 can use {{214.alternate}} with {{214.alternate_visibility}}, below the sample minimum.", "SND 214 can use {{214.alternate}} with {{214.alternate_lowest_visibility_3h}}, not below the sample minimum." })
    void refuses(String text) {
        AnswerCheck.Result r = check(text);
        assertNotNull(r.problem(), text);
        assertNull(r.parts());
    }

    @Test
    void theReasonHelpsAndHoldsNoValue() {
        assertTrue(check("SND 305 is {{214.level}}.").problem().contains("is about SND 214"));
        for (Evidence e : VALUES.values()) {
            for (String text : List.of("SND 233 has {{" + e.id() + "}}.", "Dubai has {{" + e.id() + "}}.", "It has {{" + e.id() + "}}, below the minimum.")) {
                String problem = CHECK.check(text, VALUES, OPTIONS).problem();
                assertTrue(problem == null || e.text() == null || e.text().length() < 4 || !problem.contains(e.text()), problem);
            }
        }
        assertNotNull(check("SND 214 is {{214.level}}. " + "Dust. ".repeat(1000)).problem());
    }

    /** Changes one thing in a copy of a good call. */
    private static void refused(String file, String why, Consumer<ObjectNode> change) {
        JsonNode call = read("tools/" + file + ".json");
        assertNotNull(Evidence.of(call.get("request"), call.get("result")));
        ObjectNode other = call.deepCopy();
        change.accept(other);
        assertThrows(Refused.class, () -> Evidence.of(other.get("request"), other.get("result")), file + ": " + why);
    }

    @Test
    void aToolResultInAnotherFormIsRefused() {
        JsonNode good = read("tools/risk-snd214.json");
        assertEquals("0.99", Evidence.of(good.get("request"), good.get("result")).get(3).text());
        for (String file : List.of("risk-snd214", "visibility-forecast", "options-snd214", "manual", "dust-forecast", "connections-snd214", "exposure-snd214", "other-exposure-over-the-limit", "other-gust-front-on")) {
            refused(file, "another snapshot", c -> ((ObjectNode) c.at("/result/snapshot")).put("request_id", "other"));
            refused(file, "another tool", c -> ((ObjectNode) c.get("result")).put("tool", "other"));
            refused(file, "more than agreed", c -> ((ObjectNode) c.get("result")).put("more", 1));
            refused(file, "no status", c -> ((ObjectNode) c.get("result")).remove("status"));
            refused(file, "a value twice", c -> ((ArrayNode) c.at("/result/evidence")).add(((ObjectNode) c.at("/result/evidence/0").deepCopy()).put("evidence_id", "e" + (c.at("/request/first_evidence_id").intValue() + c.at("/result/evidence").size()))));
            int n = read("tools/" + file + ".json").at("/result/evidence").size();
            for (int i = 0; i < n; i++) {
                String at = "/result/evidence/" + i;
                for (String name : List.of("evidence_id", "subject", "field", "value", "unit", "valid_time", "source")) {
                    refused(file, at + " without " + name, c -> ((ObjectNode) c.at(at)).remove(name));
                }
                for (String name : List.of("type", "issue", "rule_version", "section", "rule")) {
                    if (read("tools/" + file + ".json").at(at + "/source").has(name)) {   // what a source has is what the contract asks of it
                        refused(file, at + " without the source " + name, c -> ((ObjectNode) c.at(at + "/source")).remove(name));
                    }
                }
                refused(file, at + " from another kind of source", c -> ((ObjectNode) c.at(at + "/source")).put("type", c.at(at + "/source/type").asText().equals("observed") ? "schedule" : "observed"));
                refused(file, at + " of an older forecast", c -> ((ObjectNode) c.at(at + "/source")).put("issue", "2015-04-01T15:00:00+03:00"));
                refused(file, at + " of another rule", c -> ((ObjectNode) c.at(at + "/source")).put("rule_version", "2.1"));
                refused(file, at + " of another sample rule", c -> ((ObjectNode) c.at(at + "/source")).put("rule", file.contains("gust") ? "exposure-1.0" : "gust-front-1.0"));
                refused(file, at + " with another unit", c -> ((ObjectNode) c.at(at)).put("unit", c.at(at + "/unit").asText().equals("kt") ? "km" : "kt"));
                refused(file, at + " with another id", c -> ((ObjectNode) c.at(at)).put("evidence_id", "e99"));
                refused(file, at + " with a wrong place", c -> {
                    ObjectNode e = (ObjectNode) c.at(at);
                    if (e.remove("airport") == null) {
                        e.put("airport", "RUH");
                    }
                });
                if (!file.equals("manual")) {
                    refused(file, at + " about something else", c -> ((ObjectNode) c.at(at + "/subject")).put("id", "XXX"));
                }
            }
        }
        refused("risk-snd214", "a score above one", c -> ((ObjectNode) c.at("/result/evidence/3")).put("value", 1.5));
        refused("risk-snd214", "text for a score", c -> ((ObjectNode) c.at("/result/evidence/3")).put("value", "0.99"));
        refused("risk-snd214", "missing without a reason", c -> ((ObjectNode) c.at("/result/evidence/3")).putNull("value"));
        refused("exposure-snd214", "another aircraft than it names", c -> ((ObjectNode) c.at("/result/evidence/0")).put("value", "Aircraft 02"));
        refused("options-snd214", "an option that is not one", c -> ((ObjectNode) c.at("/result/options/0")).put("option", "other"));
    }

    /** The Java check and contracts/check.py have to agree on the form of every example. */
    @Test
    void everyExampleHasTheForm() throws IOException {
        try (var files = Files.list(CONTRACTS.resolve("tools"))) {
            List<Path> all = files.toList();
            assertTrue(all.size() > 10);
            for (Path p : all) {
                JsonNode call = read("tools/" + p.getFileName());
                assertTrue(Contract.fits("toolRequest", call.get("request")) && Contract.fits("toolResult", call.get("result")), p.toString());
            }
        }
    }
}
