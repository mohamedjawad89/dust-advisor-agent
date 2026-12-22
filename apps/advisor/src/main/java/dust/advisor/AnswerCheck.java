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
    private static final Pattern NEAR = words("near(?:s|ed|ing|ly)?|close|closing|almost|approach(?:es|ed|ing)?|nowhere|soon|will|at");
    private static final Pattern EXTREME = words("lowest|highest|worst|peaks?|minimal|maximum|maximal");
    private static final Pattern LEVEL = words("red|amber|green");
    private static final Pattern DEFINED = words("(?:red|amber|green) (?:means|stands for)");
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

    /** evidence: every value of this answer, by id. */
    Result check(String answer, Map<String, Evidence> evidence) {
        try {
            return new Result(new Reading(evidence).read(answer), null, "accepted");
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

        Reading(Map<String, Evidence> evidence) {
            this.evidence = evidence;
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
                    if (!e.subject().equals(owner(flightAt, v.getKey(), about, s))) {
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
            levels(words, flightAt, about, values, s);
            limit(words, values, aircraftAt, flightAt, s);
            alert(words, values, airportAt, where, s);
            minimum(words, values, about, where);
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

        /** The aircraft that a value or word at this place is about: one that the sentence names, else that of the flight, else the one of the sentence before. */
        private String aircraftOf(TreeMap<Integer, String> aircraftAt, TreeMap<Integer, String> flightAt, int at, String s) {
            if (!aircraftAt.isEmpty()) {
                return owner(aircraftAt, at, new LinkedHashSet<>(aircraftAt.values()), s);
            }
            if (flightAt.isEmpty() && !lastAircraft.isEmpty()) {
                return owner(aircraftAt, at, lastAircraft, s);
            }
            String flight = owner(flightAt, at, flightAt.isEmpty() ? lastFlights : new LinkedHashSet<>(flightAt.values()), s);
            return flight == null ? null : flights.get(flight).aircraft();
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
            if (over == within || within && none) {
                throw new Problem("limit", "say over or not over the sample limit, or leave the comparison out");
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
            boolean none = NONE.matcher(words).find();
            String airport = owner(airportAt, m.start(), where, s);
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

        private void levels(String words, TreeMap<Integer, String> flightAt, Set<String> about, Collection<Evidence> values, String s) throws Problem {
            if (flightAt.isEmpty() && values.stream().anyMatch(e -> e.subjectType().equals("manual"))) {
                words = blank(words, DEFINED);   // what a level means, not which one a flight has
            }
            Matcher m = LEVEL.matcher(words);
            while (m.find()) {
                String flight = owner(flightAt, m.start(), about, s), level = m.group().toLowerCase(java.util.Locale.ROOT);
                if (evidence.values().stream().noneMatch(e -> e.is("level") && e.subject().equals(flight) && level.equals(e.text()))) {
                    throw new Problem("level", "it gives a level that no tool result states for that flight. Cite the level");
                }
            }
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

    /** The same text with spaces where the pattern was, so that places stay the same. */
    private static String blank(String s, Pattern p) {
        return p.matcher(s).replaceAll(m -> " ".repeat(m.end() - m.start()));
    }
}
