/* The dispatcher's page. Every number on it comes from the tool results that the advisor service returns for one moment
   (GET /api/view): nothing is computed here but counts, sorting and where a plane is drawn between two airports. The page asks
   only its own origin. */
'use strict';
(function () {
  const SET = ['Why is SND 214 red?', 'Should I delay or divert SND 214?', 'Which airports go under minimum in the next 4 hours?'];
  const LEVEL = {red: ['High', 3], amber: ['Medium', 2], green: ['Low', 1]};
  const MISSING = {landed: 'Landed', not_scored: 'Not scored', arrival_beyond_forecast: 'After the forecast'};
  const DRIVERS = [['contribution_visibility', 'Visibility'], ['contribution_gust', 'Gusts'], ['contribution_route_dust', 'Dust on the route']];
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

  /* ---------- reading one view: pure, also used by the tests ---------- */
  const hhmm = iso => iso ? iso.slice(11, 16) : '';

  function read(view, scenario) {
    const values = {};   // "type/id/field" -> evidence
    const calls = view.calls || [];
    for (const c of calls) {
      for (const e of (c.result && c.result.evidence) || []) values[e.subject.type + '/' + e.subject.id + '/' + e.field] = e;
    }
    const v = (type, id, field) => values[type + '/' + id + '/' + field];
    const val = (type, id, field) => (v(type, id, field) || {}).value;
    const now = view.snapshot.replay_time;
    const airports = scenario.airports.map(a => ({
      code: a.code, name: a.name,
      visibility: val('airport', a.code, 'visibility'), gust: val('airport', a.code, 'gust'),
      dust: null, below: val('airport', a.code, 'below_sample_minimum') === true,
      dustAhead: val('airport', a.code, 'highest_dust_index'), dustAheadAt: hhmm((v('airport', a.code, 'highest_dust_index') || {}).valid_time),
      forecastDust: null,
      lowest: val('airport', a.code, 'lowest_visibility'), lowestAt: hhmm((v('airport', a.code, 'lowest_visibility') || {}).valid_time),
      goesBelow: val('airport', a.code, 'goes_below_sample_minimum') === true,
      firstBelow: hhmm(val('airport', a.code, 'first_below_sample_minimum')), lastBelow: hhmm(val('airport', a.code, 'last_below_sample_minimum'))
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
    const flights = scenario.flights.map(f => {
      const score = v('flight', f.flight, 'score') || {};
      const level = val('flight', f.flight, 'level');
      const status = now < f.departure ? 'Scheduled' : now < f.arrival ? 'Airborne' : 'Landed';
      const out = {
        flight: f.flight, from: f.from, to: f.to, departure: hhmm(f.departure), arrival: hhmm(f.arrival), status,
        level: level || null, score: score.value === undefined ? null : score.value, missing: score.missing_reason || null,
        worstEnd: val('flight', f.flight, 'worst_end'), worstVisibility: val('flight', f.flight, 'worst_end_visibility'),
        worstGust: val('flight', f.flight, 'worst_end_gust'), connections: val('flight', f.flight, 'connections_at_risk'),
        drivers: DRIVERS.map(([field, label]) => [label, val('flight', f.flight, field)]).filter(d => typeof d[1] === 'number'),
        share: status === 'Airborne' ? (Date.parse(now) - Date.parse(f.departure)) / (Date.parse(f.arrival) - Date.parse(f.departure)) : 0
      };
      return out;
    });
    const rank = f => f.status === 'Landed' ? -2 : f.score === null ? -1 : f.score;
    flights.sort((a, b) => rank(b) - rank(a));
    const ahead = airports.filter(a => typeof a.lowest === 'number').sort((a, b) => a.lowest - b.lowest)[0];
    return {
      clock: hhmm(now), asOf: view.as_of, rule: view.snapshot.rule_version, fixed: !!view.fixed, airports, flights,
      kpis: [
        [flights.filter(f => f.level === 'red').length, 'flights at high risk'],
        [airports.filter(a => a.goesBelow).length, 'airports forecast under minimum'],
        [ahead ? ahead.lowest.toFixed(1) + ' km' : 'None', ahead ? 'lowest visibility ahead, ' + ahead.name : 'lowest visibility ahead'],
        [ahead ? ahead.lowestAt : 'None', 'when it is lowest']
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
      if (rise && LEVEL[f.level][1] >= 2) out.push([f.level === 'red' ? 'hi' : '', after.clock, f.flight + ' now ' + LEVEL[f.level][0].toLowerCase() + ' risk, score ' + f.score.toFixed(2)]);
    }
    const had = Object.fromEntries(before.airports.map(a => [a.code, a]));
    for (const a of after.airports) {
      const b = had[a.code];
      if (!b || typeof a.visibility !== 'number' || typeof b.visibility !== 'number') continue;
      if (a.below && !b.below) out.push(['hi', after.clock, a.name + ' visibility down to ' + a.visibility.toFixed(1) + ' km, under the sample minimum']);
      else if (!a.below && b.below) out.push(['ok', after.clock, a.name + ' back above the sample minimum, ' + a.visibility.toFixed(1) + ' km']);
      else if (a.goesBelow && !b.goesBelow) out.push(['', after.clock, a.name + ' forecast under the sample minimum from ' + a.firstBelow]);
    }
    return out;
  }

  window.Dust = {read, changes, SET, REFUSED};
  if (typeof document === 'undefined' || !document.getElementById('map')) return;

  /* ---------- the page ---------- */
  const $ = id => document.getElementById(id);
  const esc = s => String(s).replace(/[&<>"']/g, c => ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'}[c]));
  let session = null, scenario = null, model = null, previous = null, preview = null, playing = null, update = null;
  let selF = 'SND 214', selA = 'RUH', events = [], asking = false, pickedFlight = null;

  function trouble(text) {
    $('problem').textContent = text || '';
    $('problem').classList.toggle('hide', !text);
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
  const atStep = step => {
    const m = 6 * 60 + step * 15;
    return String(Math.floor(m / 60)).padStart(2, '0') + ':' + String(m % 60).padStart(2, '0');
  };

  async function loadSession() {
    const r = await call('/api/session');
    if (r.status !== 200) {
      if (r.status !== 401) trouble(r.status === 403 ? REFUSED.not_in_group : 'The advisor service does not answer. Trying again.');
      return false;
    }
    trouble('');
    const first = !session;
    const moved = !session || session.snapshot.replay_time !== r.data.snapshot.replay_time || session.snapshot.session_epoch !== r.data.snapshot.session_epoch;
    if (session && session.snapshot.session_epoch !== r.data.snapshot.session_epoch) { previous = null; events = []; }
    session = r.data;
    scenario = r.data.scenario;
    if (first) setUp();
    for (const id of ['play', 'reset']) $(id).classList.toggle('hide', !session.presenter);
    if (moved && !preview) await loadView();
    return true;
  }

  async function loadView(at) {
    const r = await call('/api/view' + (at ? '?at=' + encodeURIComponent(at) : ''));
    if (r.status !== 200) {
      if (r.status === 503) trouble(REFUSED.tools);
      return;
    }
    const next = read(r.data, scenario);
    if (!at) {
      for (const e of changes(previous, next)) events.unshift(e);
      events = events.slice(0, 4);
      previous = next;
    }
    model = next;
    draw();
  }

  function setUp() {
    $('notice').textContent = scenario.notice + ' Schematic map: there is no coastline.';
    update = window.DustMap.create($('map'), scenario.airports, scenario.flights, pick);
    $('aps').innerHTML = scenario.airports.map(a => '<button type="button" data-a="' + esc(a.code) + '">' + esc(a.code) + '</button>').join('');
    $('chips').innerHTML = SET.map((q, i) => '<button type="button" data-q="' + i + '">' + esc(q) + '</button>').join('');
  }

  function pick(p) {
    if (p.flight) { selF = p.flight; selA = (scenario.flights.find(f => f.flight === p.flight) || {}).to || selA; }
    if (p.airport) selA = p.airport;
    draw();
  }

  function riskLabel(f) {
    if (LEVEL[f.level]) return '<span class="risk r' + LEVEL[f.level][1] + '">' + LEVEL[f.level][0] + ' ' + f.score.toFixed(2) + '</span>';
    return '<span class="risk r0">' + esc(MISSING[f.missing] || 'No score') + '</span>';
  }

  function draw() {
    if (!model) return;
    const m = model;
    $('clock').textContent = m.clock;
    $('ptime').textContent = 'Replay ' + m.clock;
    $('atime').textContent = 'Replay ' + m.clock;
    $('asof').textContent = $('asof2').textContent = m.asOf + (m.fixed ? ' (a look at another time; the replay goes on)' : '');
    $('prule').textContent = 'Sample scenario · Risk rule v' + m.rule;
    $('plive').classList.toggle('hide', m.fixed);
    $('live').classList.toggle('hide', !m.fixed);
    $('t').value = preview ? preview.step : minutes(session.snapshot.replay_time) / 15;
    $('kpis').innerHTML = m.kpis.map(k => '<div><b>' + esc(k[0]) + '</b><span>' + esc(k[1]) + '</span></div>').join('');
    $('tick').textContent = 'SAMPLE  ' + m.airports.map(a => a.code + ' ' + m.clock + ' visibility ' + (typeof a.visibility === 'number' ? a.visibility.toFixed(1) + ' km' : 'no report') +
      (typeof a.gust === 'number' ? ', gusts to ' + a.gust + ' knots' : '') + (typeof a.dust === 'number' ? ', dust index ' + a.dust.toFixed(2) : '')).join('      ');
    $('feed').innerHTML = events.length && !m.fixed ? events.map((e, i) => '<li class="' + e[0] + (i === 0 ? ' new' : '') + '"><b>' + esc(e[1]) + '</b> ' + esc(e[2]) + '</li>').join('')
      : '<li class="ok">' + (m.fixed ? 'Alerts follow the replay.' : 'Watching ' + m.airports.length + ' airports.') + '</li>';
    $('flist').innerHTML = m.flights.map(f => '<tr data-f="' + esc(f.flight) + '" class="' + (f.flight === selF ? 'sel' : '') + '"><td><b>' + esc(f.flight) + '</b></td><td>' + esc(f.from) + ' to ' + esc(f.to) +
      '</td><td>' + esc(f.status) + '</td><td>' + riskLabel(f) + '</td></tr>').join('');
    const f = m.flights.find(x => x.flight === selF) || m.flights[0];
    const name = code => (m.airports.find(a => a.code === code) || {name: code}).name;
    let why = '';
    if (f.worstEnd) why = (f.worstEnd === 'arrival' ? 'At ' + name(f.to) + ' on arrival' : 'At ' + name(f.from) + ' on departure') + ': visibility ' + f.worstVisibility.toFixed(1) + ' km, gusts to ' + f.worstGust + ' knots';
    $('fdet').innerHTML = '<b>' + esc(f.flight) + '</b> ' + esc(name(f.from)) + ' to ' + esc(name(f.to)) + ', departs ' + esc(f.departure) + ', lands ' + esc(f.arrival) + '<br>' + riskLabel(f) + ' ' + esc(why) +
      (f.status !== 'Landed' && LEVEL[f.level] && LEVEL[f.level][1] >= 2 ? '<br><a href="#assistant" id="askabout">Ask the advisor about this flight</a>' : '');
    document.querySelectorAll('#aps button').forEach(b => b.setAttribute('aria-pressed', b.dataset.a === selA));
    const a = m.airports.find(x => x.code === selA);
    const rows = [['Now', a.visibility, m.clock], ['Lowest', a.lowest, a.lowestAt]];
    $('vbars').innerHTML = rows.map(r => '<div class="vrow"><span>' + esc(r[0]) + '</span><div class="vtrack"><div class="vfill"></div><span class="vmin"></span></div><span>' +
      (typeof r[1] === 'number' ? r[1].toFixed(1) + ' km' : '') + '</span></div>').join('');
    $('vbars').querySelectorAll('.vrow').forEach((row, i) => {
      const value = rows[i][1], fill = row.querySelector('.vfill');
      fill.style.width = (typeof value === 'number' ? Math.min(100, value * 10) : 0) + '%';
      fill.style.background = typeof value !== 'number' ? 'transparent' : value < MINIMUM_KM ? '#d63f26' : value < 5 ? '#e3a21a' : '#2f8f8a';
      row.querySelector('.vmin').style.left = MINIMUM_KM * 10 + '%';
    });
    $('vnote').textContent = 'White line: ' + MINIMUM_KM + ' km planning minimum (sample value). ' + a.name + ': ' +
      (a.goesBelow ? 'forecast under it from ' + a.firstBelow + ' to ' + a.lastBelow : 'not forecast under it') + (a.lowestAt ? ', lowest at ' + a.lowestAt : '') + '.';
    update({
      clock: m.clock, layers: {dust: $('ldust').checked, routes: $('lroute').checked, peak: $('lpeak').checked},
      dust: Object.fromEntries(m.airports.map(x => [x.code, typeof x.forecastDust === 'number' ? x.forecastDust : 0])),
      peak: Object.fromEntries(m.airports.map(x => [x.code, typeof x.dustAhead === 'number' ? x.dustAhead : 0])),
      below: m.airports.filter(x => x.below).map(x => x.code),
      flights: m.flights.map(x => ({flight: x.flight, level: x.level || 'none', airborne: x.status === 'Airborne', done: x.status === 'Landed', share: Math.max(0, Math.min(1, x.share)), selected: x.flight === selF}))
    });
  }

  /* ---------- the replay ---------- */
  async function step() {
    if (!session || !playing) return;
    const now = minutes(session.snapshot.replay_time) / 15;
    if (now >= 48) { stop(); return; }
    const r = await call('/api/clock', {session_epoch: session.snapshot.session_epoch, time: atStep(now + 1)});
    if (r.status !== 200) { stop(); if (r.status && r.status !== 401) trouble(r.data.message || 'The replay cannot move on.'); return; }
    await loadSession();
  }
  function stop() { clearInterval(playing); playing = null; $('play').textContent = 'Play'; }

  $('play').addEventListener('click', () => {
    if (playing) { stop(); return; }
    preview = null;
    $('play').textContent = 'Pause';
    playing = setInterval(step, 1250);
  });
  $('reset').addEventListener('click', async () => {
    if (!session || !confirm('Start the replay again at 06:00 for everybody?')) return;
    stop();
    const r = await call('/api/reset', {session_epoch: session.snapshot.session_epoch});
    if (r.status === 200) { previous = null; events = []; preview = null; await loadSession(); await loadView(); }
  });
  $('t').addEventListener('change', e => {
    const s = +e.target.value;
    preview = {step: s};
    loadView(atStep(s));
  });
  $('live').addEventListener('click', () => { preview = null; loadView(); });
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

  function evidencePanel(answer, cited) {
    const calls = answer.calls || [];
    let html = '<h3>Evidence for this answer</h3>';
    if (!calls.length) html += '<p class="small">No tool was called.</p>';
    for (const c of calls) {
      const args = Object.values(c.request.arguments || {}).map(x => Array.isArray(x) ? x.join(', ') : x).join(' · ');
      const ev = (c.result && c.result.evidence) || [];
      html += '<div class="tool done' + (ev.some(e => cited.has(e.evidence_id)) ? ' hit' : '') + '"><span class="st">' + esc((c.result && c.result.status) || '') + '</span><b>' + esc(c.request.tool) + '</b> · ' + esc(args) + '<ul>' +
        ev.map(e => '<li data-e="' + esc(e.evidence_id) + '" class="' + (cited.has(e.evidence_id) ? 'hit' : '') + '">' + esc(e.evidence_id) + ' ' + esc(e.subject.id) + ' ' + esc(e.field.replace(/_/g, ' ')) + ': ' +
          esc(e.value === null ? 'none (' + (e.missing_reason || 'missing') + ')' : e.value) + (e.unit && !['flag', 'text', 'time', 'count'].includes(e.unit) ? ' ' + esc(e.unit) : '') + '</li>').join('') + '</ul></div>';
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
    $('ev').innerHTML = html;
    $('ev').querySelectorAll('.drv i').forEach((i, k) => { i.style.width = Math.min(100, drivers[k][1] * 100) + '%'; });
  }

  function answerBody(a) {
    if (!['answer', 'recorded'].includes(a.outcome)) return '<p>' + esc(a.message || REFUSED.other) + '</p>';
    let html = '', paragraph = '';
    for (const part of a.text || []) {
      const pieces = String(part.text).split(/\n\n+/);
      pieces.forEach((p, i) => {
        if (i > 0) { html += '<p>' + paragraph + '</p>'; paragraph = ''; }
        paragraph += esc(p);
      });
      if (part.evidence_id) paragraph += '<span class="ref" data-e="' + esc(part.evidence_id) + '" title="Show the tool result">' + esc(part.evidence_id) + '</span>';
    }
    if (paragraph) html += '<p>' + paragraph + '</p>';
    return html;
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
      evidencePanel(a, new Set((a.text || []).map(p => p.evidence_id).filter(Boolean)));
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
    const ref = e.target.closest('.ref');
    if (!ref) return;
    const li = $('ev').querySelector('li[data-e="' + CSS.escape(ref.dataset.e) + '"]');
    if (li) li.scrollIntoView({block: 'nearest'});
  });

  /* ---------- views ---------- */
  const views = ['dashboard', 'assistant'];
  function route() {
    const v = views.includes(location.hash.slice(1)) ? location.hash.slice(1) : 'dashboard';
    views.forEach(n => $('v-' + n).classList.toggle('on', n === v));
    document.querySelectorAll('#tabs a').forEach(a => a.toggleAttribute('aria-current', a.getAttribute('href') === '#' + v));
    if (v === 'assistant') { showPicked(); loadAssistant(); }
  }
  addEventListener('hashchange', route);
  route();
  (async function poll() {
    await loadSession();
    setTimeout(poll, playing ? 1250 : 3000);
  })();
})();
