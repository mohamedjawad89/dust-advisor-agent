#!/usr/bin/env node
/* The page without a browser and without a network: app.js runs in a small stand-in for the document, against answers that
   the test hands out in the order it chooses. It checks that a late answer never replaces a newer choice, that a view that
   failed is asked again and its problem stays until one arrives, that a reset drops what was asked before it, and that a
   value the tools did not give stays unknown on the page. Run: node scripts/test/page_test.js */
'use strict';
const assert = require('assert');
const fs = require('fs');
const path = require('path');
const vm = require('vm');

const APP = fs.readFileSync(path.join(__dirname, '../../apps/advisor/src/main/resources/META-INF/resources/app.js'), 'utf8');
const FROM = '2026-04-15T06:00:00+03:00';
const SCENARIO = {
  replay_from: FROM, notice: 'Sample data.',
  airports: [{code: 'RUH', name: 'Riyadh', lat: 24.9, lon: 46.7}, {code: 'DMM', name: 'Dammam', lat: 26.5, lon: 49.8}],
  flights: [{flight: 'SND 214', from: 'DMM', to: 'RUH', departure: '2026-04-15T09:00:00+03:00', arrival: '2026-04-15T10:10:00+03:00'}]
};
const time = hm => '2026-04-15T' + hm + ':00+03:00';
const snapshot = (hm, epoch) => ({replay_time: time(hm), forecast_issue: time('06:00'), rule_version: '1.0', session_epoch: epoch});
const session = (hm, epoch = 'one') => ({snapshot: snapshot(hm, epoch), scenario: SCENARIO, presenter: true});
const ev = (type, id, field, value, extra = {}) => Object.assign({evidence_id: 'E' + Math.random().toString(16).slice(2, 6), subject: {type, id}, field, value,
  unit: 'km', valid_time: null, source: {type: 'forecast'}, missing_reason: null}, extra);
const gone = (type, id, field, why = 'missing_input') => ev(type, id, field, null, {missing_reason: why});
function view(hm, epoch = 'one', airport = {}) {
  const a = code => Object.assign({
    visibility: ev('airport', code, 'visibility', 6), below: ev('airport', code, 'below_sample_minimum', false),
    goes: ev('airport', code, 'goes_below_sample_minimum', false), lowest: ev('airport', code, 'lowest_visibility', 4),
    dust: ev('airport', code, 'dust_index', 0.4)
  }, airport[code] || {});
  const calls = [];
  for (const code of ['RUH', 'DMM']) {
    const x = a(code);
    calls.push({request: {tool: 'get_airport_report', arguments: {airport: code}}, result: {status: 'ok', evidence: [x.visibility, x.below]}});
    calls.push({request: {tool: 'visibility_forecast', arguments: {airport: code}}, result: {status: 'ok', evidence: [x.goes, x.lowest]}});
    calls.push({request: {tool: 'dust_forecast', arguments: {airport: code}}, result: {status: 'ok', evidence: [x.dust]}});
  }
  return {as_of: 'Replay ' + hm, snapshot: snapshot(hm, epoch), fixed: false, calls};
}

/* answers on demand: each call waits until the test answers it */
function server() {
  const asked = [];
  const call = (p, body) => new Promise(done => asked.push({path: p, body, answer: (status, data) => done({status, data})}));
  const take = prefix => {
    const i = asked.findIndex(a => a.path.startsWith(prefix));
    assert.ok(i >= 0, 'nothing asked for ' + prefix + '; asked: ' + asked.map(a => a.path).join(', '));
    return asked.splice(i, 1)[0];
  };
  return {call, asked, take};
}
const plain = x => JSON.parse(JSON.stringify(x));   // arrays made inside the page's context compare as plain arrays
const settle = () => new Promise(r => setImmediate(r));

/* the stand-in for the browser */
function page() {
  const nodes = {};
  const element = id => ({
    id, textContent: '', innerHTML: '', value: '', checked: true, dataset: {}, style: {},
    classList: {set: new Set(), toggle(c, on) { on === undefined ? (this.set.has(c) ? this.set.delete(c) : this.set.add(c)) : on ? this.set.add(c) : this.set.delete(c); }, remove(c) { this.set.delete(c); }, add(c) { this.set.add(c); }},
    addEventListener() {}, querySelectorAll: () => [], querySelector: () => null, setAttribute() {}, toggleAttribute() {}, insertAdjacentHTML() {}, appendChild() {}
  });
  const net = server();
  const maps = [];
  const ctx = {
    console, setImmediate, Promise, Date, JSON, Math, Object, String, Set,
    document: {getElementById: id => nodes[id] || (nodes[id] = element(id)), querySelectorAll: () => []},
    location: {hash: ''}, addEventListener() {}, setTimeout() {}, setInterval() { return 1; }, clearInterval() {}, confirm: () => true,
    DustMap: {create: () => state => maps.push(state)},
    fetch: (p, o) => net.call(p, o.body).then(r => ({type: 'basic', status: r.status, json: async () => r.data}))
  };
  ctx.window = ctx;
  vm.createContext(ctx);
  vm.runInContext(APP, ctx);
  return {ctx, net, nodes, maps};
}

/* the viewer alone, with its io recorded */
function viewer() {
  const net = server();
  const seen = {views: [], trouble: {}, epochs: 0};
  const ctx = {console};
  ctx.window = ctx;
  vm.createContext(ctx);
  vm.runInContext(APP, ctx);
  const v = ctx.Dust.viewer({
    call: net.call, session() {}, epoch() { seen.epochs++; },
    view(model, alerts, fixed) { seen.views.push({clock: model.clock, fixed, alerts, rule: model.rule}); },
    trouble(kind, text) { seen.trouble[kind] = text; }
  });
  return {v, net, seen};
}

const tests = {
  async 'a view that failed is asked again, and its problem stays until one arrives'() {
    const {v, net, seen} = viewer();
    let poll = v.session(); net.take('/api/session').answer(200, session('06:00')); await settle();
    net.take('/api/view').answer(503, {}); await poll;
    assert.deepStrictEqual(seen.views, []);
    assert.match(seen.trouble.view, /tool server/);
    poll = v.session(); net.take('/api/session').answer(200, session('06:00')); await settle();
    assert.match(seen.trouble.view, /tool server/, 'a good session does not hide the failed view');
    net.take('/api/view').answer(500, {}); await poll;
    assert.match(seen.trouble.view, /could not be loaded/);
    poll = v.session(); net.take('/api/session').answer(200, session('06:00')); await settle();
    net.take('/api/view').answer(200, view('06:00')); await poll;
    assert.deepStrictEqual(seen.views.map(x => x.clock), ['06:00']);
    assert.strictEqual(seen.trouble.view, '');
    poll = v.session(); net.take('/api/session').answer(200, session('06:00')); await poll;
    assert.strictEqual(net.asked.length, 0, 'a view already shown is not asked again');
  },

  async 'a late answer never replaces a newer choice'() {
    const {v, net, seen} = viewer();
    const poll = v.session(); net.take('/api/session').answer(200, session('11:00')); await settle();
    net.take('/api/view').answer(200, view('11:00')); await poll;
    const nine = v.look(12), eleven = v.look(20);
    const [first, second] = [net.take('/api/view?at=09%3A00'), net.take('/api/view?at=11%3A00')];
    second.answer(200, Object.assign(view('11:00'), {fixed: true})); await eleven;
    first.answer(200, Object.assign(view('09:00'), {fixed: true})); await nine;
    assert.deepStrictEqual(seen.views.map(x => x.clock), ['11:00', '11:00']);
    assert.strictEqual(v.state().preview, 20);
    // back to the live replay while a look at another time is still out
    const late = v.look(4), live = v.look(null);
    const out = net.take('/api/view?at=07%3A00');
    net.take('/api/view').answer(200, view('11:00')); await live;
    out.answer(200, Object.assign(view('07:00'), {fixed: true})); await late;
    assert.deepStrictEqual(seen.views.map(x => [x.clock, x.fixed]), [['11:00', false], ['11:00', true], ['11:00', false]]);
    // back to the live view that is already shown, while a look at another time is still out
    const away = v.look(12), back = v.look(null);
    await back;
    assert.strictEqual(net.asked.length, 1, 'the live view on the page is not asked again');
    net.take('/api/view?at=09%3A00').answer(200, Object.assign(view('09:00'), {fixed: true})); await away;
    assert.deepStrictEqual(seen.views.map(x => x.clock), ['11:00', '11:00', '11:00'], 'the old look is not shown');
  },

  async 'the trial rule is a fixed view at the time of the replay, and back to the replay drops it'() {
    const {v, net, seen} = viewer();
    const poll = v.session(); net.take('/api/session').answer(200, session('11:00')); await settle();
    net.take('/api/view').answer(200, view('11:00')); await poll;
    const trial = v.compare('1.1');
    const ruled = Object.assign(view('11:00'), {fixed: true});
    ruled.snapshot.rule_version = '1.1';
    net.take('/api/view?at=11%3A00&rule=1.1').answer(200, ruled); await trial;
    assert.deepStrictEqual(seen.views.map(x => [x.fixed, x.rule]), [[false, '1.0'], [true, '1.1']]);
    const at = v.look(12);
    net.take('/api/view?at=09%3A00&rule=1.1').answer(200, Object.assign(view('09:00'), {fixed: true})); await at;
    const back = v.back();
    assert.strictEqual(v.state().rule, null);
    net.take('/api/view').answer(200, view('11:00')); await back;
    assert.deepStrictEqual(seen.views.map(x => [x.clock, x.fixed]), [['11:00', false], ['11:00', true], ['09:00', true], ['11:00', false]]);
  },

  async 'a reset goes back to the active rule and the live replay'() {
    const {v, net, seen} = viewer();
    const poll = v.session(); net.take('/api/session').answer(200, session('11:00')); await settle();
    net.take('/api/view').answer(200, view('11:00')); await poll;
    const trial = v.compare('1.1');
    net.take('/api/view?at=11%3A00&rule=1.1').answer(200, Object.assign(view('11:00'), {fixed: true})); await trial;
    const reset = v.reset(); await settle();
    net.take('/api/reset').answer(200, {}); await settle();
    net.take('/api/session').answer(200, session('06:00', 'two')); await settle();
    net.take('/api/view').answer(200, view('06:00', 'two')); await reset;
    assert.strictEqual(v.state().rule, null);
    assert.deepStrictEqual(seen.views.map(x => [x.clock, x.fixed]), [['11:00', false], ['11:00', true], ['06:00', false]]);
  },

  async 'a reset drops what was asked before it'() {
    const {v, net, seen} = viewer();
    let poll = v.session(); net.take('/api/session').answer(200, session('09:00')); await settle();
    net.take('/api/view').answer(200, view('09:00')); await poll;
    poll = v.session(); net.take('/api/session').answer(200, session('09:15')); await settle();
    const before = net.take('/api/view');                       // still out when the reset comes
    const reset = v.reset(); await settle();
    const asked = net.take('/api/reset');
    assert.strictEqual(asked.body.session_epoch, 'one');
    before.answer(200, view('09:15')); await poll;
    assert.deepStrictEqual(seen.views.map(x => x.clock), ['09:00'], 'the answer from before the reset is dropped');
    asked.answer(200, {}); await settle();
    net.take('/api/session').answer(200, session('06:00', 'two')); await settle();
    assert.strictEqual(seen.epochs, 1);
    net.take('/api/view').answer(200, view('06:00', 'two')); await reset;
    assert.deepStrictEqual(seen.views.map(x => [x.clock, x.alerts.length]), [['09:00', 0], ['06:00', 0]]);
    assert.strictEqual(v.state().preview, null);
  },

  async 'a reset by someone else drops the view of the old replay'() {
    const {v, net, seen} = viewer();
    let poll = v.session(); net.take('/api/session').answer(200, session('09:00')); await settle();
    net.take('/api/view').answer(200, view('09:15')); await poll;
    poll = v.session(); net.take('/api/session').answer(200, session('09:30')); await settle();
    const old = net.take('/api/view');
    const next = v.session(); net.take('/api/session').answer(200, session('06:00', 'two')); await settle();
    assert.strictEqual(seen.epochs, 1);
    old.answer(200, view('09:30')); await poll;
    net.take('/api/view').answer(200, view('09:45')); await next;   // the server moved on to the old epoch's view: not shown
    assert.deepStrictEqual(seen.views.map(x => x.clock), ['09:15']);
    const again = v.session(); net.take('/api/session').answer(200, session('06:00', 'two')); await settle();
    net.take('/api/view').answer(200, view('06:00', 'two')); await again;
    assert.deepStrictEqual(seen.views.map(x => x.clock), ['09:15', '06:00']);
    assert.deepStrictEqual(plain(seen.views[1].alerts), [], 'no alerts across a reset');
  },

  async 'a value the tools did not give stays unknown'() {
    const ctx = {console};
    ctx.window = ctx;
    vm.createContext(ctx);
    vm.runInContext(APP, ctx);
    const m = ctx.Dust.read(view('11:00', 'one', {RUH: {goes: gone('airport', 'RUH', 'goes_below_sample_minimum'),
      below: gone('airport', 'RUH', 'below_sample_minimum', 'no_report_yet'), lowest: gone('airport', 'RUH', 'lowest_visibility')}}), SCENARIO);
    const ruh = m.airports.find(a => a.code === 'RUH');
    assert.strictEqual(ruh.goesBelow, null);
    assert.strictEqual(ruh.below, null);
    assert.strictEqual(ruh.forecastMissing, 'missing_input');
    assert.deepStrictEqual([m.kpis[1][0], m.kpis[1][1]], [0, 'airports forecast under minimum (1 of 2 without a forecast)']);
    assert.match(m.kpis[3][1], /Dammam visibility ahead \(1 of 2 without a forecast\)/);
    // nothing to compare is no change: no "back above" for an airport whose report went missing
    const before = ctx.Dust.read(view('10:45', 'one', {RUH: {below: ev('airport', 'RUH', 'below_sample_minimum', true)}}), SCENARIO);
    assert.deepStrictEqual(plain(ctx.Dust.changes(before, m).filter(a => /Riyadh/.test(a[2]))), []);
    const none = ctx.Dust.read(view('11:00', 'one', {RUH: {lowest: gone('airport', 'RUH', 'lowest_visibility')}, DMM: {lowest: gone('airport', 'DMM', 'lowest_visibility')}}), SCENARIO);
    assert.deepStrictEqual([none.kpis[2][0], none.kpis[3][0]], ['No forecast', 'No forecast']);
  },

  async 'a line break in an answer starts a paragraph, also when it comes as a part of its own'() {
    const ctx = {console};
    ctx.window = ctx;
    vm.createContext(ctx);
    vm.runInContext(APP, ctx);
    const html = ctx.Dust.answerBody({outcome: 'answer', text: [{text: 'SND 214 is '}, {text: 'red', evidence_id: 'e4'}, {text: '.'}, {text: '\n'}, {text: '\n'},
      {text: 'The parts <of> the score.\n\nThe end.'}]});
    assert.strictEqual(html, '<p>SND 214 is red<span class="ref" data-e="e4" title="Show the tool result">e4</span>.</p><p>The parts &lt;of&gt; the score.</p><p>The end.</p>');
    assert.strictEqual(ctx.Dust.answerBody({outcome: 'withheld', message: 'No <b>'}), '<p>No &lt;b&gt;</p>');
  },

  async 'the page shows what is missing as missing'() {
    const {net, nodes, maps} = page();
    net.take('/api/session').answer(200, session('09:30')); await settle();
    const missing = view('09:30', 'one', {RUH: {goes: gone('airport', 'RUH', 'goes_below_sample_minimum'), lowest: gone('airport', 'RUH', 'lowest_visibility'),
      dust: gone('airport', 'RUH', 'dust_index'), visibility: gone('airport', 'RUH', 'visibility', 'no_report_yet')}});
    missing.calls.push({request: {tool: 'flight_risk_score', arguments: {flight: 'SND 214'}}, result: {status: 'ok', evidence: [
      ev('flight', 'SND 214', 'score', 0.81), ev('flight', 'SND 214', 'level', 'red'), ev('flight', 'SND 214', 'worst_end', 'arrival'),
      gone('flight', 'SND 214', 'worst_end_visibility'), gone('flight', 'SND 214', 'worst_end_gust')]}});
    net.take('/api/view').answer(200, missing); await settle(); await settle();
    assert.strictEqual(nodes.problem.textContent, '');
    assert.match(nodes.vnote.textContent, /Riyadh: no forecast \(missing input\)\./);
    assert.match(nodes.vbars.innerHTML, /no report/);
    assert.match(nodes.vbars.innerHTML, /no forecast/);
    assert.match(nodes.kpis.innerHTML, /1 of 2 without a forecast/);
    assert.match(nodes.fdet.innerHTML, /visibility not known, gusts not known/);
    assert.match(nodes.tick.textContent, /RUH 09:30 visibility no report/);
    const map = maps[maps.length - 1];
    assert.deepStrictEqual(plain(map.unknown), ['RUH']);
    assert.ok(!('RUH' in map.dust), 'no dust drawn where the tools gave none');
    assert.strictEqual(map.dust.DMM, 0.4);
  }
};

// a test that never ends leaves nothing for node to wait on, and node would stop with 0
process.on('exit', code => { if (!finished && !code) { console.log('FAIL a test never finished'); process.exitCode = 1; } });
let finished = false;
(async () => {
  let failed = 0;
  for (const [name, test] of Object.entries(tests)) {
    try { await test(); console.log('ok   ' + name); } catch (e) { failed++; console.log('FAIL ' + name + '\n' + e.stack); }
  }
  console.log(failed ? failed + ' of ' + Object.keys(tests).length + ' failed' : 'OK: ' + Object.keys(tests).length + ' tests');
  process.exitCode = failed ? 1 : 0;
  finished = true;
})();
