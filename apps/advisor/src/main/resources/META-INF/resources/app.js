/* The dispatcher's page. Every number on it comes from the tool results that the advisor service returns for one moment
   (GET /api/view): nothing is computed here but counts, sorting and where a plane is drawn between two airports. The page asks
   only its own origin. */
'use strict';
(function () {
  const SET = ['Why is SND 214 red?', 'Can SND 214 use Dammam as its alternate?', 'Which airports go below the sample minimum in the next 4 hours?'];
  const LEVEL = {red: ['High', 3], amber: ['Medium', 2], green: ['Low', 1]};
  const MISSING = {landed: 'Landed', not_scored: 'Not scored', arrival_beyond_forecast: 'Not scored yet'};
  const WHY = {not_scored: 'an input is missing', arrival_beyond_forecast: 'it lands after the end of the newest forecast'};
  const DRIVERS = [['contribution_visibility', 'Visibility'], ['contribution_gust', 'Gusts']];
  const REFUSED = {
    one_at_a_time: 'One question at a time, please: the last one is still running.',
    too_fast: 'That is more than five questions in a minute. Please wait a moment.',
    busy: 'The advisor is busy with other questions. Please try again in a moment.',
    day_limit: 'The advisor has answered as many questions as it may today.',
    reset: 'The replay was reset while the advisor was working. Please ask again.',
    tools: 'The tool server does not answer, so the advisor cannot look anything up.',
    not_in_group: 'You are signed in, but not in a group that may use the advisor.',
    other: 'The question could not be asked.'
  };
  const MINIMUM_KM = 1.5;
  /* Why an option is not offered. The 3 km is the sample limit of the options, not the minimum. */
  const NO_OPTION = {
    already_departed: 'not possible, it has departed',
    none_in_forecast_window: 'no delay within the forecast helps',
    delay_not_needed: 'not needed, forecast is at or above the 3 km sample limit at departure and arrival',
    arrival_not_affected: 'not needed, arrival forecast is at or above the 3 km sample limit',
    no_sample_alternate: 'no alternate in the sample data',
    not_scored: 'not known, an input for the score is missing',
    landed: 'not possible, it has landed'
  };

  /* ---------- reading one view: pure, also used by the tests ---------- */
  const hhmm = iso => iso ? iso.slice(11, 16) : '';
  // the replay crosses midnight, so the page names the day: "1 Apr 20:00"
  const day = iso => iso ? Number(iso.slice(8, 10)) + ' ' + ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'][iso.slice(5, 7) - 1] : '';
  const when = iso => iso ? day(iso) + ' ' + hhmm(iso) : '';

  function read(view, scenario) {
    const values = {};   // "type/id/field" -> evidence
    const calls = view.calls || [];
    for (const c of calls) {
      for (const e of (c.result && c.result.evidence) || []) values[e.subject.type + '/' + e.subject.id + '/' + e.field] = e;
    }
    const v = (type, id, field) => values[type + '/' + id + '/' + field];
    const val = (type, id, field) => (v(type, id, field) || {}).value;
    // a yes or no that the tools did not give stays unknown (null), never "no"
    const flag = (type, id, field) => typeof val(type, id, field) === 'boolean' ? val(type, id, field) : null;
    const why = (type, id, field) => (v(type, id, field) || {}).missing_reason || (v(type, id, field) ? null : 'no_sample_data');
    const now = view.snapshot.replay_time;
    const airports = scenario.airports.map(a => ({
      code: a.code, name: a.name,
      visibility: val('airport', a.code, 'visibility'), gust: val('airport', a.code, 'gust'),
      dust: null, below: flag('airport', a.code, 'below_sample_minimum'),
      dustAhead: val('airport', a.code, 'highest_dust_index'), dustAheadAt: hhmm((v('airport', a.code, 'highest_dust_index') || {}).valid_time),
      forecastDust: null,
      lowest: val('airport', a.code, 'lowest_visibility'), lowestAt: hhmm((v('airport', a.code, 'lowest_visibility') || {}).valid_time),
      goesBelow: flag('airport', a.code, 'goes_below_sample_minimum'),
      forecastMissing: typeof val('airport', a.code, 'goes_below_sample_minimum') === 'boolean' ? null : why('airport', a.code, 'goes_below_sample_minimum'),
      firstBelow: hhmm(val('airport', a.code, 'first_below_sample_minimum')), lastBelow: hhmm(val('airport', a.code, 'last_below_sample_minimum')),
      alert: flag('airport', a.code, 'alert'), alertAt: hhmm(val('airport', a.code, 'expected_time')), alertGust: val('airport', a.code, 'gust_expected')
    }));
    // observed and forecast dust index share a field name: the forecast is the one with source type "forecast"
    for (const c of calls) {
      if (c.request.tool !== 'dust_forecast') continue;
      for (const e of (c.result && c.result.evidence) || []) {
        const a = airports.find(x => x.code === e.subject.id);
        if (a && e.field === 'dust_index') a.forecastDust = e.value;
      }
    }
    for (const c of calls) {
      if (c.request.tool !== 'get_airport_report') continue;
      for (const e of (c.result && c.result.evidence) || []) {
        const a = airports.find(x => x.code === e.subject.id);
        if (a && e.field === 'dust_index') a.dust = e.value;
      }
    }
    const aircraft = (scenario.aircraft || []).map(a => ({
      name: a.aircraft, dose: val('aircraft', a.aircraft, 'dust_dose'), limit: val('aircraft', a.aircraft, 'sample_limit'), over: flag('aircraft', a.aircraft, 'over_sample_limit')
    }));
    const options = {};
    for (const c of calls) {
      if (c.request.tool === 'flight_options') options[c.request.arguments.flight] = (c.result && c.result.options) || [];
    }
    const flights = scenario.flights.map(f => {
      const score = v('flight', f.flight, 'score') || {};
      const level = val('flight', f.flight, 'level');
      const status = now < f.departure ? 'Scheduled' : now < f.arrival ? 'Airborne' : 'Landed';
      const out = {
        flight: f.flight, from: f.from, to: f.to, aircraft: f.aircraft, departure: when(f.departure), arrival: when(f.arrival), status,
        level: level || null, score: score.value === undefined ? null : score.value, missing: score.missing_reason || null,
        worstEnd: val('flight', f.flight, 'worst_end'), worstVisibility: val('flight', f.flight, 'worst_end_visibility'),
        worstGust: val('flight', f.flight, 'worst_end_gust'), connections: val('flight', f.flight, 'connections_at_risk'),
        options: options[f.flight] || [], delay: val('flight', f.flight, 'delay'), newDeparture: when(val('flight', f.flight, 'new_departure')), newArrival: when(val('flight', f.flight, 'new_arrival')),
        alternate: val('flight', f.flight, 'alternate'), alternateVisibility: val('flight', f.flight, 'alternate_visibility'), alternateAt: hhmm((v('flight', f.flight, 'alternate_visibility') || {}).valid_time),
        alternateLowest: val('flight', f.flight, 'alternate_lowest_visibility_3h'), alternateLowestAt: hhmm((v('flight', f.flight, 'alternate_lowest_visibility_3h') || {}).valid_time), alternateBelow: flag('flight', f.flight, 'alternate_below_sample_minimum_3h'),
        drivers: DRIVERS.map(([field, label]) => [label, val('flight', f.flight, field)]).filter(d => typeof d[1] === 'number'),
        share: status === 'Airborne' ? (Date.parse(now) - Date.parse(f.departure)) / (Date.parse(f.arrival) - Date.parse(f.departure)) : 0
      };
      return out;
    });
    const rank = f => f.status === 'Landed' ? -2 : f.score === null ? -1 : f.score;
    flights.sort((a, b) => rank(b) - rank(a));
    const ahead = airports.filter(a => typeof a.lowest === 'number').sort((a, b) => a.lowest - b.lowest)[0];
    // a count over airports without a forecast is incomplete, and says so
    const unknown = airports.filter(a => a.goesBelow === null).length, noLowest = airports.filter(a => typeof a.lowest !== 'number').length;
    const noAlert = airports.filter(a => a.alert === null).length, noDose = aircraft.filter(a => a.over === null).length;
    const short = n => n ? ' (' + n + ' of ' + airports.length + ' without a forecast)' : '';
    const unscored = flights.filter(f => f.status !== 'Landed' && f.score === null && !['landed', 'not_scored', 'arrival_beyond_forecast'].includes(f.missing)).length;
    return {
      clock: hhmm(now), day: day(now), asOf: view.as_of, rule: view.snapshot.rule_version, fixed: !!view.fixed, airports, flights, aircraft,
      kpis: [
        [flights.filter(f => f.level === 'red').length, 'flights at high risk on takeoff or landing' + (unscored ? ' (' + unscored + ' without a score)' : '')],
        [airports.filter(a => a.goesBelow === true).length, 'airports forecast below the minimum' + short(unknown)],
        [airports.filter(a => a.alert === true).length, 'gust front alerts now (sample rule)' + short(noAlert)],
        [aircraft.filter(a => a.over === true).length, 'aircraft over the sample dust limit' + (noDose ? ' (' + noDose + ' of ' + aircraft.length + ' not known)' : '')],
        [ahead ? ahead.lowest.toFixed(1) + ' km' : 'No forecast', (ahead ? 'lowest visibility ahead: ' + ahead.name + ' at ' + ahead.lowestAt : 'lowest visibility ahead') + short(noLowest)]
      ]
    };
  }

  /* What changed from one view to the next, for the alerts. Only rises and crossings, as the tools report them. */
  function changes(before, after) {
    if (!before) return [];
    const out = [];
    const was = Object.fromEntries(before.flights.map(f => [f.flight, f]));
    for (const f of after.flights) {
      const b = was[f.flight];
      const rise = b && LEVEL[f.level] && (!LEVEL[b.level] || LEVEL[f.level][1] > LEVEL[b.level][1]);
      if (rise && LEVEL[f.level][1] >= 2 && typeof f.score === 'number') out.push([f.level === 'red' ? 'hi' : '', after.clock, f.flight + ' now ' + LEVEL[f.level][0].toLowerCase() + ' risk, score ' + f.score.toFixed(2)]);
    }
    const had = Object.fromEntries(before.airports.map(a => [a.code, a]));
    for (const a of after.airports) {
      const b = had[a.code];
      if (!b || typeof a.visibility !== 'number' || typeof b.visibility !== 'number') continue;
      if (a.below === true && b.below === false) out.push(['hi', after.clock, a.name + ' visibility down to ' + a.visibility.toFixed(1) + ' km, below the sample minimum']);
      else if (a.below === false && b.below === true) out.push(['ok', after.clock, a.name + ' no longer below the sample minimum, ' + a.visibility.toFixed(1) + ' km']);
      else if (a.goesBelow === true && b.goesBelow === false) out.push(['', after.clock, a.name + ' forecast below the sample minimum from ' + a.firstBelow]);
    }
    for (const a of after.airports) {
      const b = had[a.code];
      if (b && a.alert === true && b.alert === false) out.push(['gf', after.clock, 'Gust front alert (sample rule) for ' + a.name + ': gusts to ' + a.alertGust + ' knots expected at ' + a.alertAt]);
    }
    const flown = Object.fromEntries(before.aircraft.map(a => [a.name, a]));
    for (const a of after.aircraft) {
      const b = flown[a.name];
      if (b && a.over === true && b.over === false) out.push(['hi', after.clock, a.name + ' passed the sample dust limit']);
    }
    return out;
  }

  /* Which view the page wants and which one it shows. The page wants the live replay, or one moment of it (a step of 15 minutes
     from the start of the replay); "want" names that view with the replay it belongs to. A view is shown only if it is still the one wanted when it
     arrives: an answer to an older choice, or from before a reset, is dropped. A view that failed is asked again at the next
     look at the session. The page keeps its last complete view, and its problem says since which replay time that view has
     not been updated, until a view arrives or the page wants the view it shows again. io: call(path, body), session(first, data),
     view(model, alerts, fixed), epoch() when the replay was reset, trouble(kind, text). */
  const atStep = (step, from) => {
    const m = (Number(from.slice(11, 13)) * 60 + Number(from.slice(14, 16)) + step * 15) % (24 * 60);
    return String(Math.floor(m / 60)).padStart(2, '0') + ':' + String(m % 60).padStart(2, '0');
  };
  function viewer(io) {
    const st = {session: null, preview: null, rule: null, shown: null, clock: '', asking: null, pending: null, ticket: 0, previous: null};
    // a look at another rule is a fixed view too: at the chosen time, or at the time of the replay
    const moment = () => st.preview !== null ? atStep(st.preview, st.session.scenario.replay_from) : st.rule ? hhmm(st.session.snapshot.replay_time) : null;
    const want = () => st.session && (moment() === null ? 'live ' + st.session.snapshot.session_epoch + ' ' + st.session.snapshot.replay_time
      : 'at ' + st.session.snapshot.session_epoch + ' ' + moment() + ' ' + (st.rule || ''));
    const forget = () => { st.ticket++; st.asking = null; };

    async function session() {
      const r = await io.call('/api/session');
      if (r.status !== 200) {
        if (r.status !== 401) io.trouble('session', r.status === 403 ? REFUSED.not_in_group : 'The advisor service does not answer. Trying again.');
        return false;
      }
      io.trouble('session', '');
      const first = !st.session;
      if (!first && st.session.snapshot.session_epoch !== r.data.snapshot.session_epoch) { forget(); st.previous = null; io.epoch(); }
      st.session = r.data;
      io.session(first, r.data);
      await view();
      return true;
    }

    /* Resolves when the wanted view has arrived or failed. Whoever asks for a view that is already out waits for that one. */
    async function view() {
      const key = want();
      if (!key) return;
      if (key === st.asking) return st.pending;
      if (key === st.shown) { if (st.asking) forget(); io.trouble('view', ''); return; }   // back to what is shown: what is still out is no longer wanted
      const ticket = ++st.ticket, at = moment(), rule = st.rule, epoch = st.session.snapshot.session_epoch;
      st.asking = key;
      return st.pending = load(key, ticket, at, rule, epoch);
    }

    async function load(key, ticket, at, rule, epoch) {
      const r = await io.call('/api/view' + (at ? '?at=' + encodeURIComponent(at) + (rule ? '&rule=' + encodeURIComponent(rule) : '') : ''));
      if (ticket !== st.ticket) return;            // another choice, or a reset, came after this question
      st.asking = null;
      if (r.status !== 200) {
        if (r.status !== 401) io.trouble('view', (st.clock ? 'Not updated since ' + st.clock + '. ' : '') +
          (r.status === 503 ? REFUSED.tools : 'The view could not be loaded. Trying again.'));
        return;
      }
      if (!r.data.snapshot || r.data.snapshot.session_epoch !== epoch) return;   // a view of a replay that is gone
      io.trouble('view', '');
      const next = read(r.data, st.session.scenario);
      let alerts = [];
      if (at === null) { alerts = changes(st.previous, next); st.previous = next; }
      st.shown = key;
      st.clock = next.clock;
      io.view(next, alerts, at !== null);
    }

    return {
      session, view,
      look(step) { st.preview = step; return view(); },       // a step, or null for the live replay
      compare(rule) { st.rule = rule; return view(); },       // a rule version, or null for the active one
      back() { st.preview = null; st.rule = null; return view(); },
      async reset() {
        forget();
        const r = await io.call('/api/reset', {session_epoch: st.session.snapshot.session_epoch});
        if (r.status === 200) { st.preview = null; st.rule = null; await session(); }
        return r;
      },
      state: () => ({session: st.session, preview: st.preview, rule: st.rule, shown: st.shown})
    };
  }

  /* The text of an answer: parts of text and references. A line break, also one that comes as a part of its own, starts a new
     paragraph. */
  const esc = s => String(s).replace(/[&<>"']/g, c => ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'}[c]));
  function answerBody(a) {
    if (!['answer', 'recorded'].includes(a.outcome)) return '<p>' + esc(a.message || REFUSED.other) + '</p>';
    let html = '', paragraph = '', broken = false;
    const flush = () => { if (paragraph.trim()) html += '<p>' + paragraph.trim() + '</p>'; paragraph = ''; };
    for (const part of a.text || []) {
      String(part.text).split('\n').forEach((bit, i) => {
        if (i > 0) broken = true;
        if (!bit) return;
        if (broken) { flush(); broken = false; }
        paragraph += esc(bit);
      });
      if (part.evidence_id) paragraph += '<span class="ref" data-e="' + esc(part.evidence_id) + '" title="Show the tool result">' + esc(part.evidence_id) + '</span>';
    }
    flush();
    return html;
  }

  window.Dust = {read, changes, viewer, atStep, answerBody, SET, REFUSED};
  if (typeof document === 'undefined' || !document.getElementById('map')) return;

  /* ---------- the page ---------- */
  const $ = id => document.getElementById(id);
  let scenario = null, model = null, playing = null, update = null;
  let selF = 'SND 214', selA = 'RUH', events = [], steps = 0, trial = null, asking = false, pickedFlight = null;
  const problems = {session: '', view: '', replay: ''};

  function trouble(kind, text) {
    problems[kind] = text || '';
    const all = Object.values(problems).filter(Boolean).join(' ');
    $('problem').textContent = all;
    $('problem').classList.toggle('hide', !all);
  }

  /* Same origin only. A sign-in that has ended shows as a redirect to the sign-in page, or as 401. */
  async function call(path, body) {
    let r;
    try {
      r = await fetch(path, {method: body ? 'POST' : 'GET', credentials: 'same-origin', redirect: 'manual', cache: 'no-store',
        headers: body ? {'Content-Type': 'application/json'} : {}, body: body ? JSON.stringify(body) : undefined});
    } catch (e) {
      return {status: 0, data: {}};
    }
    if (r.type === 'opaqueredirect' || r.status === 401) {
      $('signin').classList.remove('hide');
      return {status: 401, data: {}};
    }
    let data = {};
    try { data = await r.json(); } catch (e) { data = {}; }
    return {status: r.status, data};
  }

  const minutes = iso => (Date.parse(iso) - Date.parse(scenario.replay_from)) / 60000;
  const views = viewer({
    call, trouble,
    session(first, data) {
      scenario = data.scenario;
      if (first) setUp(data.snapshot.rule_version);
      for (const id of ['play', 'reset']) $(id).classList.toggle('hide', !data.presenter);
    },
    epoch() { events = []; },
    view(next, alerts, fixed) {
      if (!fixed) { for (const e of alerts) events.unshift(e); events = events.slice(0, 6); }
      model = next;
      draw();
    }
  });

  function setUp(active) {
    $('notice').textContent = scenario.notice + ' Schematic map: there is no coastline. A gust front alert is a sample rule: it adds nothing to an airport\'s own wind shear systems or to cockpit alerts.';
    $('label').textContent = $('label2').textContent = scenario.label;
    steps = minutes(scenario.replay_to) / 15;
    $('t').max = steps;
    // a mark every three hours; the slider is as long as the replay
    const marks = [];
    for (let s = 0; s <= steps; s += 12) marks.push((s === 0 || atStep(s, scenario.replay_from) === '00:00' ? day(s === 0 ? scenario.replay_from : scenario.replay_to) + ' ' : '') + atStep(s, scenario.replay_from));
    $('marks').innerHTML = marks.map(x => '<span>' + esc(x) + '</span>').join('');
    trial = (scenario.rule_versions || []).find(x => x !== active) || null;
    $('trial').classList.toggle('hide', !trial);
    $('trialv').textContent = trial ? 'v' + trial : '';
    update = window.DustMap.create($('map'), scenario.airports, scenario.flights, pick);
    $('aps').innerHTML = scenario.airports.map(a => '<button type="button" data-a="' + esc(a.code) + '">' + esc(a.code) + '</button>').join('');
    $('chips').innerHTML = SET.map((q, i) => '<button type="button" data-q="' + i + '">' + esc(q) + '</button>').join('');
  }

  function pick(p) {
    if (p.flight) { selF = p.flight; selA = (scenario.flights.find(f => f.flight === p.flight) || {}).to || selA; }
    if (p.airport) selA = p.airport;
    draw();
  }

  const km = x => typeof x === 'number' ? x.toFixed(1) + ' km' : 'not known';
  const reason = r => r ? ' (' + String(r).replace(/_/g, ' ') + ')' : '';

  function riskLabel(f) {
    if (LEVEL[f.level]) return '<span class="risk r' + LEVEL[f.level][1] + '">' + LEVEL[f.level][0] + (typeof f.score === 'number' ? ' ' + f.score.toFixed(2) : '') + '</span>';
    return '<span class="risk r0" title="' + esc(WHY[f.missing] || '') + '">' + esc(MISSING[f.missing] || 'No score') + '</span>';
  }

  /* The three options of a flight, as the tools give them. The words "depart with" and "divert to" follow from its status. */
  function optionLines(f) {
    const place = String(f.alternate || '').replace(/ \([A-Z]{3}\)$/, '');
    const offered = {
      delay: () => 'Delay by ' + f.delay + ' min: departs ' + f.newDeparture + ', lands ' + f.newArrival,
      use_alternate: () => (f.status === 'Airborne' ? 'Divert to ' + place : 'Depart with ' + place + ' as alternate') + ': visibility there ' + km(f.alternateVisibility) + (f.alternateAt ? ' at ' + f.alternateAt : '') +
        // the lowest value and the fall below the minimum are two results: a gap in the forecast can hide the first and leave the second
        (typeof f.alternateLowest === 'number' ? ', lowest forecast in the 3 hours after ' + km(f.alternateLowest) + ' at ' + f.alternateLowestAt : ', lowest in the 3 hours after not known') +
        (f.alternateBelow === true ? ', falls below the sample minimum' : f.alternateBelow === false ? '' : ', not known whether it falls below the sample minimum'),
      hold: () => 'Hold'
    };
    const names = {delay: 'Delay', use_alternate: 'Alternate', hold: 'Hold'};
    return f.options.filter(o => offered[o.option]).map(o => o.available ? offered[o.option]() : names[o.option] + ': ' + (NO_OPTION[o.reason] || 'not known' + reason(o.reason)));
  }

  function draw() {
    if (!model) return;
    const m = model;
    $('clock').textContent = m.day + ' ' + m.clock;
    $('ptime').textContent = 'Replay ' + m.day + ' ' + m.clock;
    $('atime').textContent = 'Replay ' + m.day + ' ' + m.clock;
    $('asof').textContent = $('asof2').textContent = m.asOf + (m.fixed ? ' (a look at another time; the replay goes on)' : '');
    const rule = views.state().rule;
    $('prule').textContent = 'Sample scenario · Risk rule v' + m.rule + (rule ? ', a stricter trial rule for comparison' : '');
    $('lrule').checked = !!rule;
    $('plive').classList.toggle('hide', m.fixed);
    $('live').classList.toggle('hide', !m.fixed);
    const now = views.state();
    $('t').value = now.preview !== null ? now.preview : minutes(now.session.snapshot.replay_time) / 15;
    $('kpis').innerHTML = m.kpis.map(k => '<div><b>' + esc(k[0]) + '</b><span>' + esc(k[1]) + '</span></div>').join('');
    $('tick').textContent = 'SAMPLE  ' + m.airports.map(a => a.code + ' ' + m.clock + ' visibility ' + (typeof a.visibility === 'number' ? a.visibility.toFixed(1) + ' km' : 'no report') +
      (typeof a.gust === 'number' ? ', gusts to ' + a.gust + ' knots' : '') + (typeof a.dust === 'number' ? ', dust index ' + a.dust.toFixed(2) : '')).join('      ');
    $('feed').innerHTML = events.length && !m.fixed ? events.map((e, i) => '<li class="' + e[0] + (i === 0 ? ' new' : '') + '"><b>' + esc(e[1]) + '</b> ' + esc(e[2]) + '</li>').join('')
      : '<li class="ok">' + (m.fixed ? 'Alerts follow the replay.' : 'Watching ' + m.airports.length + ' airports.') + '</li>';
    $('flist').innerHTML = m.flights.map(f => '<tr data-f="' + esc(f.flight) + '" class="' + (f.flight === selF ? 'sel' : '') + '"><td><b>' + esc(f.flight) + '</b></td><td>' + esc(f.from) + ' to ' + esc(f.to) +
      '</td><td>' + esc(f.status) + '</td><td>' + riskLabel(f) + '</td></tr>').join('');
    const f = m.flights.find(x => x.flight === selF) || m.flights[0];
    const name = code => (m.airports.find(a => a.code === code) || {name: code}).name;
    let why = WHY[f.missing] && f.status !== 'Landed' ? 'because ' + WHY[f.missing] : '';
    if (f.worstEnd) why = (f.worstEnd === 'arrival' ? 'At ' + name(f.to) + ' on arrival' : 'At ' + name(f.from) + ' on departure') + ': visibility ' + km(f.worstVisibility) +
      ', gusts ' + (typeof f.worstGust === 'number' ? 'to ' + f.worstGust + ' knots' : 'not known');
    const lines = f.status !== 'Landed' && LEVEL[f.level] && LEVEL[f.level][1] >= 2 ? optionLines(f) : [];
    $('fdet').innerHTML = '<b>' + esc(f.flight) + '</b> ' + esc(name(f.from)) + ' to ' + esc(name(f.to)) + ', ' + esc(f.aircraft || '') + ', departs ' + esc(f.departure) + ', lands ' + esc(f.arrival) + '<br>' + riskLabel(f) + ' ' + esc(why) +
      (lines.length ? '<ul>' + lines.map(x => '<li>' + esc(x) + '</li>').join('') + '</ul><span class="small">Illustrative options, not a dispatch clearance.</span>' : '') +
      (f.status !== 'Landed' && LEVEL[f.level] && LEVEL[f.level][1] >= 2 ? '<br><a href="#assistant" id="askabout">Ask the advisor about this flight</a>' : '');
    document.querySelectorAll('#aps button').forEach(b => b.setAttribute('aria-pressed', b.dataset.a === selA));
    const a = m.airports.find(x => x.code === selA);
    const rows = [['Now', a.visibility, m.clock], ['Lowest', a.lowest, a.lowestAt]];
    $('vbars').innerHTML = rows.map(r => '<div class="vrow"><span>' + esc(r[0]) + '</span><div class="vtrack"><div class="vfill"></div><span class="vmin"></span></div><span>' +
      (typeof r[1] === 'number' ? r[1].toFixed(1) + ' km' : r[0] === 'Now' ? 'no report' : 'no forecast') + '</span></div>').join('');
    $('vbars').querySelectorAll('.vrow').forEach((row, i) => {
      const value = rows[i][1], fill = row.querySelector('.vfill');
      fill.style.width = (typeof value === 'number' ? Math.min(100, value * 10) : 0) + '%';
      fill.style.background = typeof value !== 'number' ? 'transparent' : value < MINIMUM_KM ? '#d63f26' : value < 5 ? '#e3a21a' : '#2f8f8a';
      row.querySelector('.vmin').style.left = MINIMUM_KM * 10 + '%';
    });
    $('vnote').textContent = 'White line: ' + MINIMUM_KM + ' km planning minimum (sample value). ' + a.name + ': ' +
      (a.goesBelow === true ? 'forecast below it from ' + a.firstBelow + ' to ' + a.lastBelow : a.goesBelow === false ? 'not forecast below it' : 'no forecast' + reason(a.forecastMissing)) +
      (a.lowestAt && typeof a.lowest === 'number' ? ', lowest at ' + a.lowestAt : '') + '.' +
      (a.alert === true ? ' GF: gust front alert (sample rule), gusts to ' + a.alertGust + ' knots expected at ' + a.alertAt + '.' : '');
    // the bars share one scale, at least twice the limit, so that the limit line stands at the same place in each
    const limit = (m.aircraft.find(x => typeof x.limit === 'number') || {}).limit;
    const scale = Math.max(2 * (limit || 0), ...m.aircraft.map(x => typeof x.dose === 'number' ? x.dose : 0)) || 1;
    $('xbars').innerHTML = m.aircraft.map(x => '<div class="vrow wide"><span>' + esc(x.name) + '</span><div class="vtrack"><div class="vfill"></div><span class="vmin"></span></div><span>' +
      (typeof x.dose === 'number' ? x.dose.toFixed(1) : 'not known') + '</span></div>').join('');
    $('xbars').querySelectorAll('.vrow').forEach((row, i) => {
      const x = m.aircraft[i], fill = row.querySelector('.vfill');
      fill.style.width = (typeof x.dose === 'number' ? 100 * x.dose / scale : 0) + '%';
      fill.style.background = x.over === true ? '#d63f26' : '#c4842f';
      row.querySelector('.vmin').style.left = (limit ? 100 * limit / scale : 0) + '%';
      row.querySelector('.vmin').style.display = limit ? '' : 'none';
    });
    $('xnote').textContent = 'White line: sample dust limit' + (limit ? ', ' + limit + ' sample dust units' : '') + '. Counted from the sample reports while an aircraft is on the ground and at each departure and arrival.';
    update({
      clock: m.day + ' ' + m.clock, layers: {dust: $('ldust').checked, routes: $('lroute').checked, peak: $('lpeak').checked},
      dust: Object.fromEntries(m.airports.filter(x => typeof x.forecastDust === 'number').map(x => [x.code, x.forecastDust])),
      peak: Object.fromEntries(m.airports.filter(x => typeof x.dustAhead === 'number').map(x => [x.code, x.dustAhead])),
      unknown: m.airports.filter(x => typeof x.forecastDust !== 'number').map(x => x.code),
      alerts: m.airports.filter(x => x.alert === true).map(x => x.code),
      below: m.airports.filter(x => x.below === true).map(x => x.code),
      flights: m.flights.map(x => ({flight: x.flight, level: x.level || 'none', airborne: x.status === 'Airborne', done: x.status === 'Landed', share: Math.max(0, Math.min(1, x.share)), selected: x.flight === selF}))
    });
  }

  /* ---------- the replay ---------- */
  let stepping = false;   // a step waits for its view: a slow or failing view is heard, not overtaken by the next step
  async function step() {
    const session = views.state().session;
    if (!session || !playing || stepping) return;
    stepping = true;
    try { await advance(session); } finally { stepping = false; }
  }
  async function advance(session) {
    const now = minutes(session.snapshot.replay_time) / 15;
    if (now >= steps) { stop(); return; }
    const r = await call('/api/clock', {session_epoch: session.snapshot.session_epoch, time: atStep(now + 1, scenario.replay_from)});
    if (r.status !== 200) { stop(); if (r.status && r.status !== 401) trouble('replay', r.data.message || 'The replay cannot move on.'); return; }
    await views.session();
  }
  function stop() { clearInterval(playing); playing = null; $('play').textContent = 'Play'; }

  $('play').addEventListener('click', () => {
    if (playing) { stop(); return; }
    trouble('replay', '');
    views.back();                                            // Play shows the live replay on the active rule
    $('play').textContent = 'Pause';
    playing = setInterval(step, 1250);
  });
  $('reset').addEventListener('click', async () => {
    if (!views.state().session || !confirm('Start the replay again at ' + when(scenario.replay_from) + ' for everybody?')) return;
    stop();
    trouble('replay', '');
    const r = await views.reset();
    if (r.status !== 200 && r.status !== 401) trouble('replay', r.data.message || 'The replay could not be reset.');
  });
  $('t').addEventListener('change', e => {
    const s = +e.target.value;
    views.look(s);
  });
  $('live').addEventListener('click', () => { views.back(); });
  $('lrule').addEventListener('change', e => { views.compare(e.target.checked ? trial : null); });
  for (const id of ['ldust', 'lroute', 'lpeak']) $(id).addEventListener('change', draw);
  $('flist').addEventListener('click', e => { const r = e.target.closest('tr'); if (r) pick({flight: r.dataset.f}); });
  $('aps').addEventListener('click', e => { const b = e.target.closest('button'); if (b) pick({airport: b.dataset.a}); });
  $('fdet').addEventListener('click', e => { if (e.target.id === 'askabout') { pickedFlight = selF; showPicked(); } });

  /* ---------- the assistant ---------- */
  function showPicked() {
    $('about').classList.toggle('hide', !pickedFlight);
    $('aboutf').textContent = pickedFlight || '';
  }
  $('unpick').addEventListener('click', () => { pickedFlight = null; showPicked(); });

  async function loadAssistant() {
    const r = await call('/api/assistant');
    if (r.status !== 200) return;
    const ready = r.data.ready, names = (r.data.models || []).map(x => x.model).filter(Boolean);
    $('model').textContent = ready ? names.join(', then ') : 'Not ready' + (r.data.reason ? ': ' + r.data.reason.replace(/_/g, ' ') : '');
  }

  /* Every answer keeps its own evidence. The panel shows the one picked: the newest, or the one whose bubble or reference was
     clicked. */
  const answers = [];
  let asked = 0;
  function showEvidence(number) {
    const a = answers[number - 1];
    if (!a) return;
    document.querySelectorAll('#msgs .m.a').forEach(b => b.classList.toggle('picked', b.dataset.n === String(number)));
    evidencePanel(a.answer, a.cited, number);
  }

  function evidencePanel(answer, cited, number) {
    const calls = answer.calls || [];
    let html = '<h3>Evidence for this answer</h3>';
    if (!calls.length) html += '<p class="small">No tool was called.</p>';
    for (const c of calls) {
      const args = Object.values(c.request.arguments || {}).map(x => Array.isArray(x) ? x.join(', ') : x).join(' · ');
      const ev = (c.result && c.result.evidence) || [];
      const status = (c.result && c.result.status) || '';
      const line = e => '<li data-e="' + esc(e.evidence_id) + '" class="' + (cited.has(e.evidence_id) ? 'hit' : '') + '">' + esc(e.evidence_id) + ' ' + esc(e.subject.id) + ' ' + esc(e.field.replace(/_/g, ' ')) + ': ' +
        esc(e.value === null ? 'none (' + String(e.missing_reason || 'missing').replace(/_/g, ' ') + ')' : e.unit === 'time' && /^\d{4}-\d\d-\d\dT/.test(e.value) ? hhmm(e.value) : e.value) +
        (e.unit && !['flag', 'text', 'time', 'count'].includes(e.unit) ? ' ' + esc(e.unit === 'dust_units' ? 'sample dust units' : e.unit) : '') + '</li>';
      const used = ev.filter(e => cited.has(e.evidence_id)), rest = ev.filter(e => !cited.has(e.evidence_id));
      html += '<div class="tool done' + (used.length ? ' hit' : '') + '"><span class="st">' + esc(status === 'ok' ? 'Done' : status) + '</span><b>' + esc(c.request.tool) + '</b> · ' + esc(args) +
        (used.length ? '<ul>' + used.map(line).join('') + '</ul>' : '') +
        (rest.length ? '<details' + (used.length ? '' : ' open') + '><summary>' + rest.length + (used.length ? ' more results' : ' results') + '</summary><ul>' + rest.map(line).join('') + '</ul></details>' : '') + '</div>';
    }
    const drivers = [];
    for (const c of calls) {
      if (c.request.tool !== 'flight_risk_score') continue;
      for (const e of (c.result && c.result.evidence) || []) {
        const d = DRIVERS.find(x => x[0] === e.field);
        if (d && typeof e.value === 'number') drivers.push([c.request.arguments.flight + ', ' + d[1].toLowerCase(), e.value]);
      }
    }
    if (drivers.length) {
      html += '<h3>What drives the score</h3>' + drivers.map(d => '<div class="drv"><span>' + esc(d[0]) + '</span><div class="t"><i></i></div><span>' + d[1].toFixed(2) + '</span></div>').join('');
    }
    if (['answer', 'recorded'].includes(answer.outcome)) html += '<div class="guard on">Numbers matched to tool results</div>';
    if (asked > 1) html = '<p class="small">Answer ' + esc(number) + ' of ' + asked + ': ' + esc(answer.question) + '</p>' + html;
    $('ev').innerHTML = html;
    $('ev').querySelectorAll('.drv i').forEach((i, k) => { i.style.width = Math.min(100, drivers[k][1] * 100) + '%'; });
  }

  async function ask(question) {
    if (asking || !question) return;
    asking = true;
    document.querySelectorAll('#chips button').forEach(b => { b.disabled = true; });
    const msgs = $('msgs');
    msgs.insertAdjacentHTML('beforeend', '<div class="m u">' + esc(question) + (pickedFlight ? '<span class="label">' + esc(pickedFlight) + '</span>' : '') + '</div>');
    const b = document.createElement('div');
    b.className = 'm a';
    b.innerHTML = '<span class="who">Advisor</span><div class="body"><span class="dots"><i></i><i></i><i></i></span> Looking it up</div>';
    msgs.appendChild(b);
    msgs.scrollTop = msgs.scrollHeight;
    const r = await call('/api/ask', pickedFlight ? {question, flight: pickedFlight} : {question});
    const body = b.querySelector('.body');
    if (r.status === 200) {
      const a = r.data;
      if (a.outcome === 'recorded') b.querySelector('.who').insertAdjacentHTML('beforeend', '<span class="label">Recorded answer</span>');
      body.innerHTML = answerBody(a) + '<p class="small">' + esc(a.as_of || '') + '</p>';
      answers.push({answer: Object.assign({question}, a), cited: new Set((a.text || []).map(p => p.evidence_id).filter(Boolean))});
      asked = answers.length;
      b.dataset.n = String(asked);
      showEvidence(asked);
    } else {
      const code = r.status === 409 ? 'reset' : r.status === 503 ? 'tools' : r.status === 403 ? 'not_in_group' : r.data.error;
      body.innerHTML = '<p>' + esc(REFUSED[code] || (r.status === 401 ? 'Your sign-in has ended.' : REFUSED.other)) + '</p>';
    }
    msgs.scrollTop = msgs.scrollHeight;
    asking = false;
    document.querySelectorAll('#chips button').forEach(x => { x.disabled = false; });
    loadAssistant();
  }
  $('chips').addEventListener('click', e => { const b = e.target.closest('button'); if (b && !b.disabled) ask(SET[+b.dataset.q]); });
  $('askf').addEventListener('submit', e => { e.preventDefault(); const q = $('askq').value.trim(); $('askq').value = ''; ask(q); });
  $('msgs').addEventListener('click', e => {
    const bubble = e.target.closest('.m.a[data-n]');
    if (!bubble) return;
    showEvidence(+bubble.dataset.n);
    const ref = e.target.closest('.ref');
    const li = ref && $('ev').querySelector('li[data-e="' + CSS.escape(ref.dataset.e) + '"]');
    if (li) { const folded = li.closest('details'); if (folded) folded.open = true; li.scrollIntoView({block: 'nearest'}); }
  });

  /* ---------- views ---------- */
  const tabs = ['dashboard', 'assistant'];
  function route() {
    const v = tabs.includes(location.hash.slice(1)) ? location.hash.slice(1) : 'dashboard';
    tabs.forEach(n => $('v-' + n).classList.toggle('on', n === v));
    document.querySelectorAll('#tabs a').forEach(a => a.toggleAttribute('aria-current', a.getAttribute('href') === '#' + v));
    if (v === 'assistant') { showPicked(); loadAssistant(); }
  }
  addEventListener('hashchange', route);
  route();
  (async function poll() {
    await views.session();
    setTimeout(poll, playing ? 1250 : 3000);
  })();
})();
