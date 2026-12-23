package dust.advisor;

import java.text.Normalizer;
import java.util.ArrayList;
import java.util.Collection;
import java.util.HashMap;
import java.util.LinkedHashSet;
import java.util.List;
import java.util.Map;
import java.util.Set;
import java.util.TreeMap;
import java.util.function.Predicate;
import java.util.regex.MatchResult;
import java.util.regex.Matcher;
import java.util.regex.Pattern;

import com.fasterxml.jackson.databind.JsonNode;

/**
 * "Numbers matched to tool results": a limited check of a model's text. The model writes a reference such as {{e12}} where a
 * value belongs, and this puts the value in. It refuses numbers of the model's own, values of another flight, airport or
 * aircraft, and comparisons and alerts that no tool result states. It works on words, not on meaning: a wrong explanation with the right values passes.
 */
final class AnswerCheck {
    /** Text of the model, or a value with the id of its evidence. */
    record Part(String text, String evidence) {
    }

    /** Either the parts to show, or the reason for the model, with a fixed word for it. The reason never holds a value. */
    record Result(List<Part> parts, String problem, String code) {
        String text() {
            StringBuilder out = new StringBuilder();
            parts.forEach(p -> out.append(p.text()));
            return out.toString();
        }
    }

    private static final class Problem extends Exception {
        private static final long serialVersionUID = 1;

        final String code;

        Problem(String code, String reason) {
            super(reason, null, false, false);
            this.code = code;
        }
    }

    private record Ends(String from, String to, String aircraft) {
        boolean has(String airport) {
            return airport.equals(from) || airport.equals(to);
        }
    }

    private static final int LONGEST = 4000;
    private static final Pattern REFERENCE = Pattern.compile("\\{\\{(e[1-9]\\d{0,3})}}");
    private static final Pattern LIST_MARK = Pattern.compile("^\\s*(\\d{1,2})[.)]\\s+");
    private static final Pattern FLIGHT = Pattern.compile("\\bSND \\d{3}\\b");
    private static final Pattern AIRCRAFT = Pattern.compile("\\b[Aa]ircraft (\\d\\d)\\b");
    private static final Pattern NUMBER = words("(?:zero|one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|thirteen|fourteen|fifteen|sixteen|seventeen|eighteen|nineteen|"
            + "twenty|thirty|forty|fifty|sixty|seventy|eighty|ninety|hundred|thousand|million|billion|dozen)+s?|half|halves|quarters?|second|thirds?|"
            + "(?:four|fif|six|seven|eigh|nin|ten|eleven|twelf|hundred|thousand)ths?|twice|thrice|doubled?|doubles|tripled?|triples|couple|noon|midday|midnight");
    private static final Pattern UNIT = words("km|kms|kilomet(?:er|re)s?|met(?:er|re)s?|miles?|feet|foot|knots?|kts?|mph|kph|minutes?|mins?|hours?|hrs?|per ?cent|percentage|units?");
    private static final Pattern VERDICT = words("(?:un)?safe(?:ly|r|st|ty)?|cleared|clear to|clearance|airworthy|approved?|authori[sz]ed|permitted|guaranteed?|risk-free|no risk|without risk");
    /** Words of airport warning systems, of maintenance and of airworthiness. This sample is none of them. */
    private static final Pattern NOT_OURS = words("(?:wind[ -]?shears?|(?:un)?airworth(?:y|iness)|grounded|borescop\\w*|(?:re-?)?inspect\\w*|maintenance|(?:engine|probe|sensor|pitot|dust|safety) checks?|checks? (?:is |are )?due|due (?:for )?(?:a |an )?checks?)(?:'s)?");
    private static final Pattern ARITHMETIC = words("plus|minus|sum|total|difference|average|multiplied|divided|adds? up|added");
    /** Comparisons that no field of any tool states. */
    private static final Pattern COMPARES = words("than|earlier|sooner|longer|shorter|higher|lower|greater|fewer|bigger|smaller|larger|better|worse|stronger|weaker|best|most(?:ly)?|main(?:ly)?|biggest|largest|"
            + "smallest|greatest|strongest|improv(?:e|es|ed|ing|ement)|increas(?:e|es|ed|ing)|decreas(?:e|es|ed|ing)|deteriorat(?:e|es|ed|ing)|worsen(?:s|ed|ing)?|twofold|at most|up to");
    private static final Pattern LIMIT = words("below|above|beneath|less|more|at least|exceed(?:s|ed|ing)?");
    private static final Pattern NOT_BELOW = words("not|never|no longer|cannot|nor|neither|without|above|over|at least|exceed(?:s|ed|ing)?|\\w+n't");
    private static final Pattern BELOW = words("below|under|beneath|less than|lower than");
    private static final Pattern ALERT = words("alerts?");
    private static final Pattern NONE = words("no|not|never|no longer|cannot|nor|neither|without|\\w+n't");
    private static final Pattern DUST_LIMIT = words("limits?");
    private static final Pattern OVER = words("over|above|beyond|past|pass(?:es|ed)?|exceed(?:s|ed|ing)?|more than|reach(?:es|ed)?");
    private static final Pattern WITHIN = words("within|under|below|beneath|less than|inside");
    /** The one form in which a sentence may say that an aircraft is over its limit, or not: the words next to each other. */
    private static final String THE_LIMIT = "(?:(?:the|its|this|a|sample|dust|exposure)\\s+){0,4}limits?";
    private static final Pattern SAYS_OVER = words("(?:over|above|beyond|past|pass(?:es|ed)?|exceed(?:s|ed)?|more than|reach(?:es|ed)?)\\s+" + THE_LIMIT);
    private static final Pattern SAYS_WITHIN = words("(?:within|under|below|beneath|less than|inside)\\s+" + THE_LIMIT);
    private static final Pattern SAYS_NOT_OVER = words("(?:not|never|no longer|\\w+n't)\\s+(?:(?:yet|currently|now|been|gone|go|is|has)\\s+){0,2}(?:over|above|beyond|past|pass(?:ed)?|exceed(?:ed)?|more than|reach(?:ed)?)\\s+" + THE_LIMIT);
    /** The same for an alert: "no gust front alert", "does not have an alert", "the alert for Riyadh is not active". */
    private static final Pattern SAYS_NO_ALERT = words("(?:no|not|never|no longer|without|\\w+n't)\\s+(?:(?:have|has|had|be|been|under|in|there|a|an|any|the|active|current|currently|sample|gust|front)\\s+){0,6}alerts?"
            + "|alerts?\\s+(?:(?:for|at|in|now|\\w+)\\s+){0,2}(?:(?:is|was|has)\\s+(?:not|no longer)|isn't|wasn't)\\s+(?:active|raised|given|current|in force|on|there)");
    private static final Pattern NEAR = words("near(?:s|ed|ing|ly)?|close|closing|almost|approach(?:es|ed|ing)?|nowhere|soon|will|at");
    private static final Pattern EXTREME = words("lowest|highest|worst|peaks?|minimal|maximum|maximal");
    private static final Pattern LEVEL = words("red|amber|green");
    /** The words of the page for the same levels. They also describe a forecast, as in "low visibility": see saysLevel. */
    private static final Map<String, String> PAGE_LEVELS = Map.of("high", "red", "medium", "amber", "low", "green");
    private static final Pattern PAGE_LEVEL = words("low|medium|high");
    private static final String FORECAST = "(?:visibility|gusts?|winds?|dust|index|exposure|dose|values?|forecasts?)";
    private static final Pattern OF_RISK = Pattern.compile("(?i)[\\s-]+(?:(?:\\w+\\s+)?risk|levels?)\\b.*");
    private static final Pattern OF_FORECAST = Pattern.compile("(?i)\\s+(?:(?:sample|forecast|gust|expected)\\s+){0,2}" + FORECAST + "\\b.*");
    /** "Visibility for SND 214 is", up to the word: nothing in between that could be what the word is about. */
    private static final Pattern FORECAST_IS = Pattern.compile("(?i).*\\b" + FORECAST + "(?:\\s+|\\b(?:for|of) SND \\d{3}\\b|\\b(?:is|are|was|were|be|will|stays?|remains?|too|very|quite|also|still|at|in|there|forecast|expected|the)\\b)*");
    private static final Pattern DEFINED = words("(?:red|amber|green|(?:low|medium|high)(?: risk)?) (?:means|stands for)");
    /** Anywhere before a level these may deny it, also across "however" and commas. */
    private static final Pattern DENIES_LEVEL = words("no|not|never|no longer|cannot|nor|neither|none|without|\\w+n't|hardly|barely|scarcely|far from|anything but|false|untrue|wrong");
    private static final Pattern LEVEL_IS_NOT = Pattern.compile("(?i)[\\w-]+(?:\\s+(?:risk|level))?\\s+(?:(?:is|was|does|did|has|can|would)\\s+(?:not|never|no longer)|cannot|\\w+n't)\\b.*");
    private static final String OPTION = "(?:delay(?:s|ed|ing)?|postpon(?:e|es|ed|ing|ement)|alternates?|alternative airports?|divert(?:s|ed|ing)?|diversions?|hold(?:s|ing)?)";
    /** One option, or several that are joined: "the alternate and holding". */
    private static final Pattern OPTIONS = words(OPTION + "(?:(?:\\s+options?)?(?:\\s*,\\s*(?:(?:and|or|nor)\\s+)?|\\s+(?:and|or|nor)\\s+)(?:(?:the|a|an|its|to|for|be|use|using|sample)\\s+)*" + OPTION + ")*");
    private static final Pattern ONE_OPTION = words(OPTION);
    private static final Pattern ANY_OPTION = words("options?");
    /** Where one claim about options ends. Not at "or": "cannot be delayed or divert" denies both. */
    private static final Pattern OPTION_CLAUSE_END = Pattern.compile("(?i)[,;:]|\\b(?:and|but|because|so|while|although|though|whereas|however|then)\\b");
    private static final Pattern NOT_BELOW_IT = words("(?:not|never|no longer|\\w+n't)\\s+(?:(?:go|goes|fall|falls|drop|drops|be|stay|forecast)\\s+){0,2}(?:below|above|over|under)");
    private static final Pattern DENIES = words("none|unavailable|impossible|unnecessary|unable|ruled out|rules out|out of the question|inapplicable|excluded|closed|lacks?");
    private static final Pattern RECOMMENDS = words("recommend\\w*|advis(?:e|es|ed|able)|inadvisable|suggest\\w*|should|shouldn't|must|mustn't|ought|prefer\\w*|(?:has|have|is|are) to|urg(?:e|es|ed)|propos(?:e|es|ed)|(?:un)?wise|ideal|opt for|go (?:with|for)|(?:good|right|sensible|smart|bad|wrong|poor) (?:choice|option|idea|move)");
    /** An order: a clause that starts with one of these, after words that may lead in. */
    private static final Pattern LEAD_IN = Pattern.compile("(?i)(?:[\\s\"'()-]|[,;:]|\\b(?:so|and|but|or|then|because|while|please|now|first|next|instead|also|just|simply|therefore|always|never|do|not|don't|in this case|(?:for|with) SND \\d{3})\\b)*");
    private static final Pattern ORDER = Pattern.compile("(?i)(?:use(?! of\\b)|take(?![ -]?offs?\\b)|choose|pick|select|consider|plan|try|avoid|skip|cancel|let|have|send|tell|ask|make|land|switch|go|re-?route|wait)\\b(?!\\s+(?:is|are|was|can|has)\\b).*");
    private static final Pattern OPTION_ORDER = Pattern.compile("(?i)(?:delay|postpone|divert|hold)\\b.*");
    /** After the name of an option: it is what the sentence is about, as in "delay is not available". */
    private static final String VERB = "(?:is|are|was|were|can|could|cannot|does|do|did|has|have|had|would|will|may|might|helps?|works?|remains?|stays?|looks?|appl(?:y|ies)|\\w+n't)\\b";
    private static final Pattern NOT_AN_ORDER = Pattern.compile("(?i)(?:\\s+options?)?(?:\\s*[,;:(]|\\s*$|\\s+" + VERB + "|\\s+(?:for|of|at|in|by)\\b.*\\b" + VERB + ").*");
    private static final Pattern MAY = words("can|could|cannot|may|might|to|able");
    /** "So can SND 305", "SND 305 too": the claim before, about another flight. */
    private static final Pattern THE_SAME = Pattern.compile("(?i).*\\b(?:too|also|likewise|similarly|as well|same)\\b.*|.*\\b(?:can|could|may|might|cannot|is|does|has|not|\\w+n't)\\s*(?:SND \\d{3}\\s*)?[.!?\\s]*");
    private static final Pattern NEEDS = words("needs?|needed|necessary|unnecessary|required?|requires");
    private static final Pattern OFFERS = words("available|unavailable|possible|impossible|offered|open|feasible|viable|suitable|options?|helps?|works?|needed|necessary|unnecessary|inapplicable|appl(?:y|ies)|ruled out|excluded");
    private static final Pattern SAYS_IT = Pattern.compile("(?i)\\s*(?:it|this|that|these|those|they|both)(?:\\s+options?)?\\s+(?:is|are|was|were|would|could|can|cannot|will|does|do|\\w+n't)\\b.*");
    private static final Pattern NO_OPTION = words("(?:no|none of (?:the|its|these)|without|without any|not any)\\s+(?:other\\s+)?options?");
    private static final Pattern ALL = words("all|every|each|any|both");
    private static final Pattern ONLY = words("only|sole|just");
    private static final String ADVICE = "it recommends something, advises against it or gives an order. Say which options are available and leave the decision to the dispatcher, without words such as should, must or recommend";
    private static final Set<String> NOT_NEEDED = Set.of("delay_not_needed", "arrival_not_affected");
    /** From one name to the next with nothing in between but words that join them. */
    private static final Pattern JOINED = Pattern.compile("(?i)(?:SND \\d{3}|aircraft \\d\\d|\\{\\{e\\d+}}|\\w+)(?:[\\s,(/&-]|\\)|\\b(?:and|or|nor|both|like|with|as well as|also)\\b)*");

    private final Map<String, Ends> flights = new HashMap<>();
    private final Map<String, Pattern> airports = new TreeMap<>();
    private final Set<String> aircraft = new LinkedHashSet<>();

    AnswerCheck(Scenario scenario) {
        for (JsonNode f : scenario.raw().path("flights")) {
            flights.put(f.path("flight").asText(), new Ends(f.path("from").asText(), f.path("to").asText(), f.path("aircraft").asText()));
        }
        scenario.raw().path("aircraft").forEach(a -> aircraft.add(a.path("aircraft").asText()));
        for (JsonNode a : scenario.raw().path("airports")) {
            String code = a.path("code").asText();
            airports.put(code, Pattern.compile("\\b(?:" + Pattern.quote(code) + "|(?i:" + Pattern.quote(a.path("name").asText()) + "))\\b"));
        }
    }

    private static Pattern words(String alternatives) {
        return Pattern.compile("(?<![\\w'])(?:" + alternatives + ")(?![\\w'])", Pattern.CASE_INSENSITIVE);
    }

    /** evidence: every value of this answer, by id. options: what flight_options said, by flight. See Evidence.options. */
    Result check(String answer, Map<String, Evidence> evidence, Map<String, Map<String, String>> options) {
        try {
            return new Result(new Reading(evidence, options).read(answer), null, "accepted");
        } catch (Problem p) {
            return new Result(null, p.getMessage(), p.code);
        }
    }

    /** One pass over one answer. A sentence that names no flight, airport or aircraft is about the one named last. */
    private final class Reading {
        private final Map<String, Evidence> evidence;
        private final List<Part> parts = new ArrayList<>();
        private Set<String> lastFlights = Set.of(), lastAirports = Set.of(), lastAircraft = Set.of();
        private boolean cites;
        private final Map<String, Map<String, String>> options;
        /** The options that the last claim was about, for "it is not available", and their flight. */
        private Set<String> lastOptions = Set.of();
        private String lastOptionsOf;
        /** Advice in one sentence can be about an option in another. */
        private boolean speaksOfOptions, advises;

        Reading(Map<String, Evidence> evidence, Map<String, Map<String, String>> options) {
            this.evidence = evidence;
            this.options = options;
        }

        List<Part> read(String answer) throws Problem {
            String text = Normalizer.normalize(answer, Normalizer.Form.NFKC).replaceAll("[\u2018\u2019]", "'").replaceAll("[\u201c\u201d]", "\"").replaceAll("[\u2010-\u2015]", "-").replace('\u2022', '-')
                    .replaceAll("[*`#]|(?<!\\w)_+|_+(?!\\w)", "").replace("\r\n", "\n").strip();   // shown as plain text, so marks for bold or a title only hide words
            if (text.isEmpty() || text.length() > LONGEST) {
                throw new Problem("length", "it is empty or too long");
            }
            if (!text.matches("[\\n\\x20-\\x7e]*")) {
                throw new Problem("characters", "it holds characters other than plain English text");
            }
            int number = 0;
            for (String line : text.split("\n")) {
                if (!parts.isEmpty()) {
                    parts.add(new Part("\n", null));
                }
                Matcher mark = LIST_MARK.matcher(line);
                if (mark.find() && (mark.group(1).equals("1") || mark.group(1).equals(String.valueOf(number + 1)))) {
                    number = Integer.parseInt(mark.group(1));
                    parts.add(new Part(mark.group(), null));
                    line = line.substring(mark.end());
                }
                int from = 0;
                Matcher end = Pattern.compile("[.!?]+[\")]*(?:\\s+|$)|$").matcher(line);
                while (from < line.length() && end.find(from)) {
                    sentence(line.substring(from, end.end()));
                    from = end.end();
                }
            }
            if (!cites) {
                throw new Problem("no_evidence", "it names no evidence. Write a reference such as {{e1}} for each value you use");
            }
            if (speaksOfOptions && advises) {
                throw new Problem("option", ADVICE);
            }
            return parts;
        }

        private void sentence(String s) throws Problem {
            // where each flight, airport, aircraft and value stands
            TreeMap<Integer, String> flightAt = new TreeMap<>(), airportAt = new TreeMap<>(), aircraftAt = new TreeMap<>();
            TreeMap<Integer, Evidence> valueAt = new TreeMap<>();
            Matcher m = REFERENCE.matcher(s);
            int from = 0;
            while (m.find()) {
                Evidence e = evidence.get(m.group(1));
                if (e == null) {
                    throw new Problem("unknown_evidence", "there is no evidence " + m.group(1));
                }
                if (e.text() == null) {
                    throw new Problem("no_value", m.group(1) + " has no value. Say that it is missing, without a reference");
                }
                if (m.start() > 0 && !" (\"'/".contains(s.substring(m.start() - 1, m.start())) || m.end() < s.length() && !" .,;:!?)\"'/".contains(s.substring(m.end(), m.end() + 1))) {
                    throw new Problem("spacing", "put a space before and after " + m.group());
                }
                valueAt.put(m.start(), e);
                parts.add(new Part(s.substring(from, m.start()), null));
                parts.add(new Part(e.text(), e.id()));
                from = m.end();
            }
            parts.add(new Part(s.substring(from), null));
            cites |= !valueAt.isEmpty();
            Collection<Evidence> values = valueAt.values();
            String words = blank(s, REFERENCE);
            m = FLIGHT.matcher(words);
            while (m.find()) {
                if (!flights.containsKey(m.group())) {
                    throw new Problem("unknown_flight", "there is no flight " + m.group() + " in the schedule");
                }
                flightAt.put(m.start(), m.group());
            }
            words = blank(words, FLIGHT);
            m = AIRCRAFT.matcher(words);
            while (m.find()) {
                String name = "Aircraft " + m.group(1);
                if (!aircraft.contains(name)) {
                    throw new Problem("unknown_aircraft", "there is no " + name + " in the sample");
                }
                aircraftAt.put(m.start(), name);
            }
            words = blank(words, AIRCRAFT);
            Set<String> written = Set.copyOf(aircraftAt.values());
            for (Map.Entry<String, Pattern> a : airports.entrySet()) {
                m = a.getValue().matcher(words);
                while (m.find()) {
                    airportAt.put(m.start(), a.getKey());
                }
            }
            valueAt.forEach((at, e) -> {
                if (e.is("alternate") && e.airport() != null) {
                    airportAt.put(at, e.airport());   // its text is the name of an airport
                }
                if (e.is("aircraft")) {
                    aircraftAt.put(at, e.text());
                }
            });
            ownWords(words, s, values);

            Set<String> named = new LinkedHashSet<>(flightAt.values()), places = new LinkedHashSet<>(airportAt.values());
            Set<String> about = !named.isEmpty() ? named : written.isEmpty() ? lastFlights : Set.of();   // "Aircraft 05 is red" is not about the flight before
            if (!named.isEmpty() && written.stream().anyMatch(a -> named.stream().noneMatch(f -> flights.get(f).aircraft().equals(a)))) {
                throw new Problem("other_aircraft", "a sentence about a flight names an aircraft that does not fly it");
            }
            for (String place : named.isEmpty() ? Set.<String>of() : places) {
                if (named.stream().noneMatch(f -> flights.get(f).has(place))
                        && values.stream().noneMatch(e -> e.field().startsWith("alternate") && named.contains(e.subject()) && place.equals(e.airport()))) {
                    throw new Problem("other_airport", "a sentence about a flight names " + place + ", which is not its departure or arrival airport. For its alternate, cite the alternate");
                }
            }
            Set<String> where = !places.isEmpty() ? places : named.isEmpty() ? lastAirports : Set.of();
            for (Map.Entry<Integer, Evidence> v : valueAt.entrySet()) {
                Evidence e = v.getValue();
                if (e.subjectType().equals("flight")) {
                    if (!e.subject().equals(flightOf(aircraftAt, flightAt, v.getKey(), about, s))) {
                        throw new Problem("other_subject", "{{" + e.id() + "}} is about " + e.subject() + ". Name that flight before the value, in the same sentence or as the only flight of the one before");
                    }
                    if (e.airport() != null && !places.isEmpty() && !places.contains(e.airport())) {
                        throw new Problem("other_airport", "{{" + e.id() + "}} was read at " + e.airport() + ", and the sentence names another airport");
                    }
                } else if (e.subjectType().equals("aircraft")) {
                    if (!e.subject().equals(aircraftOf(aircraftAt, flightAt, v.getKey(), s))) {
                        throw new Problem("other_subject", "{{" + e.id() + "}} is about " + e.subject() + ". Name that aircraft, or the flight it flies, before the value, in the same sentence or as the only one of the sentence before");
                    }
                } else if (e.subjectType().equals("airport")) {
                    if (!written.isEmpty() && named.isEmpty()) {
                        throw new Problem("other_subject", "a sentence about an aircraft uses {{" + e.id() + "}}, which is about an airport. Make a sentence of its own for the airport");
                    }
                    if (!e.subject().equals(owner(airportAt, v.getKey(), where, s))) {
                        throw new Problem("other_subject", "{{" + e.id() + "}} is about " + e.subject() + ". Name that airport before the value, in the same sentence or as the only airport of the one before");
                    }
                    if (!named.isEmpty() && named.stream().noneMatch(f -> flights.get(f).has(e.subject()))) {
                        throw new Problem("other_airport", "{{" + e.id() + "}} is not about the departure or arrival airport of the flight in the sentence");
                    }
                }
            }
            levels(words, aircraftAt, flightAt, about, valueAt, s);
            limit(words, values, aircraftAt, flightAt, s);
            alert(words, values, airportAt, where, s);
            minimum(words, values, about, where);
            options(words, valueAt, aircraftAt, flightAt, about, s);
            if (!named.isEmpty()) {
                lastFlights = named;
                lastAirports = places;
                lastAircraft = Set.copyOf(aircraftAt.values());
            } else if (!written.isEmpty()) {
                lastFlights = lastAirports = Set.of();
                lastAircraft = written;
            } else if (!places.isEmpty()) {
                lastAirports = places;
            }
        }

        /** The flight or airport that a value or a level at this place belongs to: the only one, or with several the last one before it. Null when that is not clear, as after "A and B are". */
        private String owner(TreeMap<Integer, String> named, int at, Set<String> candidates, String s) {
            if (new LinkedHashSet<>(named.values()).size() > 1) {
                Map.Entry<Integer, String> before = named.floorEntry(at);
                if (before == null) {
                    return null;
                }
                Map.Entry<Integer, String> other = named.lowerEntry(before.getKey());
                while (other != null && other.getValue().equals(before.getValue())) {
                    before = other;   // the same one twice, as in "Riyadh (RUH)"
                    other = named.lowerEntry(before.getKey());
                }
                return other != null && JOINED.matcher(s.substring(other.getKey(), before.getKey())).matches() ? null : before.getValue();
            }
            return candidates.size() == 1 ? candidates.iterator().next() : null;
        }

        /** The flight that a value or a level at this place is about. An aircraft named after the flight takes its place, unless it is the one that flies it. */
        private String flightOf(TreeMap<Integer, String> aircraftAt, TreeMap<Integer, String> flightAt, int at, Set<String> candidates, String s) {
            String flight = owner(flightAt, at, candidates, s);
            Map.Entry<Integer, String> plane = aircraftAt.floorEntry(at - 1), before = flightAt.floorEntry(at);
            boolean other = flight != null && plane != null && (before == null || before.getKey() < plane.getKey()) && !plane.getValue().equals(flights.get(flight).aircraft());
            return other ? null : flight;
        }

        /** The aircraft that a value or word at this place is about: the one named last before it, by its own name or by a flight it flies, else the one of the sentence before. */
        private String aircraftOf(TreeMap<Integer, String> aircraftAt, TreeMap<Integer, String> flightAt, int at, String s) {
            TreeMap<Integer, String> named = new TreeMap<>(aircraftAt);
            flightAt.forEach((where, flight) -> named.put(where, flights.get(flight).aircraft()));
            Set<String> candidates = new LinkedHashSet<>(named.values());
            if (candidates.isEmpty()) {
                candidates.addAll(lastAircraft);
            }
            if (candidates.isEmpty()) {
                lastFlights.forEach(f -> candidates.add(flights.get(f).aircraft()));
            }
            return owner(named, at, candidates, s);
        }

        /** "Over the sample limit" and its opposite, about the dust of one aircraft: a tool result has to say so. */
        private void limit(String words, Collection<Evidence> values, TreeMap<Integer, String> aircraftAt, TreeMap<Integer, String> flightAt, String s) throws Problem {
            Matcher m = DUST_LIMIT.matcher(words);
            if (!m.find()) {
                return;
            }
            boolean over = OVER.matcher(words).find(), within = WITHIN.matcher(words).find(), none = NONE.matcher(words).find();
            if (!over && !within && !none && !NEAR.matcher(words).find()) {
                return;   // names the limit and compares nothing
            }
            if (aircraftAt.isEmpty() && !words.matches("(?is).*\\b(?:sample|dust) limits?\\b.*") || values.stream().anyMatch(e -> !e.subjectType().equals("aircraft") && !e.is("aircraft"))) {
                throw new Problem("limit", "it compares something other than the dust of an aircraft with the sample limit");
            }
            String about = aircraftOf(aircraftAt, flightAt, m.start(), s);
            // one claim about one aircraft, in words that stand together: a second claim or a "not" elsewhere could be about something else
            Set<String> subjects = new LinkedHashSet<>(aircraftAt.values());
            flightAt.values().forEach(f -> subjects.add(flights.get(f).aircraft()));
            boolean notOver = SAYS_NOT_OVER.matcher(words).find();
            if (subjects.size() > 1 || new LinkedHashSet<>(flightAt.values()).size() > 1 || count(over ? OVER : WITHIN, words) != 1 || over == within || count(NONE, words) != (notOver ? 1 : 0)
                    || !(over ? SAYS_OVER : SAYS_WITHIN).matcher(words).find()) {
                throw new Problem("limit", "say of one aircraft in a sentence of its own that it is over the sample limit, or not over the sample limit, or leave the comparison out");
            }
            if (about == null || find(f -> f.is("over_sample_limit") && f.text() != null && f.subject().equals(about) && f.isTrue() == (over && !none)).isEmpty()) {
                throw new Problem("limit", "no tool result states this about the sample limit for one aircraft. Name the aircraft and make a sentence of its own for it");
            }
        }

        /** That there is an alert for an airport, or none: the alert of that airport has to say so. */
        private void alert(String words, Collection<Evidence> values, TreeMap<Integer, String> airportAt, Set<String> where, String s) throws Problem {
            Matcher m = ALERT.matcher(words);
            if (!m.find() || airportAt.isEmpty() && values.stream().anyMatch(e -> e.subjectType().equals("manual"))) {
                return;   // the second: what an alert means
            }
            boolean none = SAYS_NO_ALERT.matcher(words).find();
            String airport = owner(airportAt, m.start(), where, s);
            // one claim about one airport: a second alert or airport, or a "not" elsewhere, could make another claim
            if (count(ALERT, words) != 1 || new LinkedHashSet<>(airportAt.values()).size() > 1 || count(NONE, words) != (none ? 1 : 0)) {
                throw new Problem("alert", "say of one airport in a sentence of its own that it has an alert, or that it has no alert");
            }
            if (find(f -> f.is("alert") && f.text() != null && f.subject().equals(airport) && f.isTrue() != none).isEmpty()) {
                throw new Problem("alert", "no tool result states this about an alert for one airport. Name the airport and make a sentence of its own for it");
            }
        }

        /** What the model may not write itself, whatever it cites. */
        private void ownWords(String words, String s, Collection<Evidence> values) throws Problem {
            if (words.matches(".*\\d.*") || NUMBER.matcher(words).find()) {
                throw new Problem("own_number", "it writes a number itself, as digits or as a word. Write only references such as {{e1}} for values. Flight names must be written as in SND 214");
            }
            if (UNIT.matcher(words).find()) {
                throw new Problem("own_unit", "it writes a unit. The unit comes with the value of a reference");
            }
            if (words.matches(".*[{}<>=+%~|\\\\^\\[\\]].*") || ARITHMETIC.matcher(words).find()) {
                throw new Problem("calculates", "it calculates, or holds signs that are not plain text");
            }
            if (VERDICT.matcher(words).find()) {
                throw new Problem("verdict", "it judges safety or gives a clearance. The dispatcher decides");
            }
            if (NOT_OURS.matcher(words).find()) {
                throw new Problem("not_ours", "it speaks of wind shear, of inspections or of the state of an aircraft. The sample has only a gust front alert and a sample dust limit");
            }
            if (Pattern.compile("(?i)\\b(?:about|around|nearly|almost|roughly|approximately|over|under|above|below|beyond|only|until past|negative)\\s+\\{\\{").matcher(s).find()) {
                throw new Problem("changed_value", "a word before a reference changes its value. Give the value as it is");
            }
            if (COMPARES.matcher(words.replaceAll("(?i)\\b(?:worse (?=(?:end|departure|arrival)\\b)|(?:less|lower) than (?=(?:the )?(?:sample )?minimum\\b))", "")).find()) {
                throw new Problem("compares", "it compares or ranks values. Give the values and leave the comparison out");
            }
            if (words.matches("(?is).*\\blater\\b.*") && values.stream().noneMatch(e -> e.is("delay", "new_departure", "new_arrival"))) {
                throw new Problem("later", "later needs the delay or the new times in the same sentence");
            }
            if (EXTREME.matcher(words).find() && values.stream().noneMatch(e -> e.field().startsWith("lowest_") || e.field().startsWith("highest_") || e.is("alternate_lowest_visibility_3h") || e.field().startsWith("worst_end"))) {
                throw new Problem("extreme", "lowest, highest and worst need a value that says so in the same sentence");
            }
        }

        private void levels(String words, TreeMap<Integer, String> aircraftAt, TreeMap<Integer, String> flightAt, Set<String> about, TreeMap<Integer, Evidence> valueAt, String s) throws Problem {
            if (flightAt.isEmpty() && valueAt.values().stream().anyMatch(e -> e.subjectType().equals("manual"))) {
                words = blank(words, DEFINED);   // what a level means, not which one a flight has
            }
            TreeMap<Integer, String> levelAt = new TreeMap<>();
            LEVEL.matcher(words).results().forEach(m -> levelAt.put(m.start(), m.group().toLowerCase(java.util.Locale.ROOT)));
            for (MatchResult m : PAGE_LEVEL.matcher(words).results().toList()) {
                if (saysLevel(s, m)) {
                    levelAt.put(m.start(), PAGE_LEVELS.get(m.group().toLowerCase(java.util.Locale.ROOT)));
                }
            }
            for (Map.Entry<Integer, String> l : levelAt.entrySet()) {
                String flight = flightOf(aircraftAt, flightAt, l.getKey(), about, s), level = l.getValue();
                if (evidence.values().stream().noneMatch(e -> e.is("level") && e.subject().equals(flight) && level.equals(e.text()))) {
                    throw new Problem("level", "it gives a level that no tool result states for that flight. Cite the level");
                }
            }
            valueAt.forEach((at, e) -> {
                if (e.is("level")) {
                    levelAt.put(at, e.text());
                }
            });
            for (int at : levelAt.keySet()) {
                if (DENIES_LEVEL.matcher(words.substring(0, at)).find() || LEVEL_IS_NOT.matcher(words.substring(at)).matches()) {
                    throw new Problem("level", "it may deny a level. Cite the level that the flight has, in a sentence without not or no before it");
                }
            }
        }

        /** Whether low, medium or high is the level of a flight here. It is, unless it clearly describes a forecast. */
        private boolean saysLevel(String s, MatchResult word) {
            String before = blank(s, REFERENCE).substring(0, word.start()), after = s.substring(word.end());
            for (Pattern airport : airports.values()) {
                before = blank(before, airport);
            }
            return OF_RISK.matcher(after).matches() || !OF_FORECAST.matcher(after).matches() && !FORECAST_IS.matcher(before).matches();
        }

        /** "Below the sample minimum" and its opposite: a tool result has to say so for exactly the values of the sentence. */
        private void minimum(String words, Collection<Evidence> values, Set<String> about, Set<String> where) throws Problem {
            if (!words.matches("(?is).*\\bminimum\\b.*")) {
                if (LIMIT.matcher(words).find() && !DUST_LIMIT.matcher(words).find()) {   // limit() has looked at the dust limit
                    throw new Problem("limit", "it compares with something other than the sample minimum");
                }
                return;
            }
            boolean opposite = NOT_BELOW.matcher(words).find();
            if (!opposite && !BELOW.matcher(words).find()) {
                throw new Problem("minimum_unclear", "say below or not below the sample minimum, or leave the minimum out");
            }
            List<Evidence> states = new ArrayList<>();
            boolean asked = false;
            for (Evidence e : values) {
                if (e.is("first_below_sample_minimum", "last_below_sample_minimum")) {
                    asked = true;
                    states.addAll(find(f -> f.is("goes_below_sample_minimum") && f.subject().equals(e.subject())));
                } else if (e.unit().equals("km") || e.unit().equals("flag")) {
                    asked = true;
                    List<Evidence> own = minimumFlag(e) ? List.of(e) : find(f -> flagOf(f, e));
                    if (own.isEmpty()) {
                        throw new Problem("minimum_not_stated", "no tool result says whether {{" + e.id() + "}} is below the sample minimum");
                    }
                    states.addAll(own);
                }
            }
            if (!asked) {
                states = find(f -> minimumFlag(f) && f.text() != null
                        && (f.subjectType().equals("flight") ? about.size() == 1 && about.contains(f.subject()) && (where.isEmpty() || where.contains(f.airport())) : where.size() == 1 && where.contains(f.subject())));
            }
            if (states.isEmpty() || states.stream().anyMatch(f -> f.text() == null || f.isTrue() == opposite)) {
                throw new Problem("minimum_not_stated", "no tool result states this about the sample minimum. Make a sentence of its own for each value and cite it");
            }
        }

        /** Which of the three options a flight has: flight_options has to say so for that flight. Looks at one clause after the other. */
        private void options(String words, TreeMap<Integer, Evidence> valueAt, TreeMap<Integer, String> aircraftAt, TreeMap<Integer, String> flightAt, Set<String> about, String s) throws Problem {
            StringBuilder text = new StringBuilder(words);
            valueAt.forEach((at, e) -> {   // a reference to the option is as good as its name, and is longer than these words
                if (e.is("alternate")) {
                    text.replace(at, at + 6, "divert");
                } else if (e.is("delay", "new_departure", "new_arrival")) {
                    text.replace(at, at + 5, "delay");
                }
            });
            List<MatchResult> groups = OPTIONS.matcher(text).results().toList();
            speaksOfOptions |= !groups.isEmpty() || ANY_OPTION.matcher(text).find();
            advises |= RECOMMENDS.matcher(text).find();
            Set<String> last = lastOptions;
            String lastOf = lastOptionsOf;
            lastOptions = Set.of();
            boolean denied = false;   // "it cannot, for now, be delayed"
            int from = 0;
            List<Integer> ends = new ArrayList<>(OPTION_CLAUSE_END.matcher(text).results().filter(c -> groups.stream().noneMatch(g -> g.start() < c.start() && c.end() < g.end())).map(MatchResult::start).toList());
            ends.add(text.length());
            for (int end : ends) {
                String before = lastOf;
                int start = from;
                from = end;
                String clause = text.substring(start, end).replaceFirst("^[,;:]", " ");
                advises |= order(s.substring(start, end), s.substring(0, start), end == text.length());
                List<MatchResult> here = groups.stream().filter(g -> g.start() >= start && g.start() < end).toList();
                String plain = NOT_BELOW_IT.matcher(clause).replaceAll(" ");
                boolean none = NONE.matcher(plain).find() || denied, denies = DENIES.matcher(plain).find();
                Set<String> named = new LinkedHashSet<>();
                here.forEach(g -> ONE_OPTION.matcher(g.group()).results().forEach(o -> named.add(option(o.group()))));
                Matcher any = ANY_OPTION.matcher(clause);
                Set<String> flightsHere = new LinkedHashSet<>(flightAt.subMap(start, end).values());
                String flight;
                if (!named.isEmpty()) {
                    flight = flightOf(aircraftAt, flightAt, here.get(0).start(), about, s);
                } else if (!last.isEmpty() && OFFERS.matcher(clause).find() && (!lastOptions.isEmpty() || SAYS_IT.matcher(clause).matches())) {
                    named.addAll(last);
                    flight = lastOf;
                } else if (any.find()) {
                    flight = flightOf(aircraftAt, flightAt, start + any.start(), about, s);
                    advises |= NEEDS.matcher(clause).find();
                    allOptions(clause, flightsHere.isEmpty() || flightsHere.equals(Set.of(String.valueOf(flight))) ? options.get(String.valueOf(flight)) : null, none || denies);
                    continue;
                } else {
                    if (!last.isEmpty() && flightsHere.stream().anyMatch(f -> !f.equals(before)) && THE_SAME.matcher(s.substring(start, end)).matches()) {
                        throw new Problem("option", "it says the same about the options of another flight. Make a sentence of its own for each flight, and name the option");
                    }
                    advises |= NEEDS.matcher(clause).find();
                    denied |= Pattern.compile("(?i)(?:" + NONE.pattern() + ")\\s*$").matcher(clause).find();
                    continue;
                }
                denied = false;
                last = lastOptions = named;
                lastOf = lastOptionsOf = flight;
                boolean needs = NEEDS.matcher(clause).find(), not = none || denies;
                if (needs && !not) {
                    throw new Problem("option", ADVICE);
                }
                // a clause that names a flight is about that one alone: not "SND 214 can hold or SND 305 can divert"
                Map<String, String> known = flightsHere.isEmpty() || flightsHere.equals(Set.of(String.valueOf(flight))) ? options.get(String.valueOf(flight)) : null;
                if (known == null) {
                    throw new Problem("option", "it speaks of a delay, an alternate or holding, and flight_options was not asked for that flight, or the flight is not clear. Name one flight in the sentence");
                }
                if (none && denies || not && here.size() > 1 && named.size() > 1) {
                    throw new Problem("option", "it is not clear which option is available and which is not. Make a sentence of its own for each");
                }
                if (named.stream().anyMatch(o -> known.getOrDefault(o, "unknown").isEmpty() == not)
                        || ONLY.matcher(clause).find() && known.values().stream().filter(why -> why.isEmpty() != not).count() != named.size()) {
                    throw new Problem("option", "it says that an option is available, or not available, and flight_options says something else for that flight");
                }
                if (needs && !named.stream().allMatch(o -> NOT_NEEDED.contains(known.get(o)))) {
                    throw new Problem("option", "it says that an option is not needed, and flight_options gives another reason");
                }
            }
        }

        /** "Divert now", "so use its alternate", "do not delay it". Not "it can divert and hold", where the clause goes on with what came before. */
        private boolean order(String clause, String before, boolean last) {
            Matcher lead = LEAD_IN.matcher(clause);
            int at = lead.lookingAt() ? lead.end() : 0;
            String rest = clause.substring(at);
            if (clause.matches("(?i)\\s*and\\b(?!\\s+then\\b).*") && MAY.matcher(before).find()) {
                return false;
            }
            if (!OPTION_ORDER.matcher(rest).matches()) {
                return ORDER.matcher(rest).matches();
            }
            Matcher named = OPTIONS.matcher(rest);
            // at the end of a clause that is not the end of the sentence it can be a title, as in "Delay: not available"
            return !named.lookingAt() || !NOT_AN_ORDER.matcher(rest.substring(named.end())).matches() || last && rest.substring(named.end()).isBlank();
        }

        /** A clause about "the options" that names none of them. known is null when nobody looked at them. */
        private void allOptions(String clause, Map<String, String> known, boolean not) throws Problem {
            boolean all = ALL.matcher(clause).find(), offers = OFFERS.matcher(ANY_OPTION.matcher(clause).replaceAll(" ")).find();
            if (!(not ? offers || NO_OPTION.matcher(clause).find() : offers)) {
                return;   // "look at the options"
            }
            long available = known == null ? -1 : known.values().stream().filter(String::isEmpty).count();
            if (known == null || (not ? available > 0 : all ? available < known.size() : available == 0)) {
                throw new Problem("option", "no tool result states this about the options of that flight. Name each option and say whether it is available");
            }
        }

        private static String option(String word) {
            String w = word.toLowerCase(java.util.Locale.ROOT);
            return w.startsWith("delay") || w.startsWith("postpon") ? "delay" : w.startsWith("hold") ? "hold" : "use_alternate";
        }

        private boolean minimumFlag(Evidence e) {
            return e.unit().equals("flag") && e.field().contains("below_sample_minimum");
        }

        private boolean flagOf(Evidence flag, Evidence value) {
            if (!minimumFlag(flag) || !flag.subject().equals(value.subject())) {
                return false;
            }
            if (value.is("lowest_visibility")) {
                return flag.is("goes_below_sample_minimum");
            }
            if (value.is("alternate_lowest_visibility_3h")) {
                return flag.is("alternate_below_sample_minimum_3h");
            }
            return !flag.is("goes_below_sample_minimum", "alternate_below_sample_minimum_3h") && java.util.Objects.equals(flag.airport(), value.airport()) && value.validTime() != null && value.validTime().equals(flag.validTime());
        }

        private List<Evidence> find(Predicate<Evidence> which) {
            return evidence.values().stream().filter(which).toList();
        }
    }

    private static long count(Pattern p, String s) {
        return p.matcher(s).results().count();
    }

    /** The same text with spaces where the pattern was, so that places stay the same. */
    private static String blank(String s, Pattern p) {
        return p.matcher(s).replaceAll(m -> " ".repeat(m.end() - m.start()));
    }
}
