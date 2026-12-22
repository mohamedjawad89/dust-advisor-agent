/* The map, and only the map: a plain grid of latitude and longitude with the airports at their real positions. There is no
   coastline. A coastline from a source with known terms can replace drawGround() later without touching anything else.
   The dust is drawn as sample shapes around the airports, from the dust index that the tools report there. */
'use strict';
(function () {
  const W = 780, H = 600, NS = 'http://www.w3.org/2000/svg';
  const P = (lon, lat) => [(lon - 34) * 30, (33 - lat) * 30];
  const COL = {red: '#d63f26', amber: '#e3a21a', green: '#2f8f8a', none: '#5c4a36'};

  /* Dammam, Bahrain and Doha lie close together: their names go left, above and below, so that none covers another. */
  const LABELS = {DMM: 'left', BAH: 'above', DOH: 'below'};

  function el(name, attrs, parent, text) {
    const e = document.createElementNS(NS, name);
    for (const k in attrs) e.setAttribute(k, attrs[k]);
    if (text !== undefined) e.textContent = text;
    if (parent) parent.appendChild(e);
    return e;
  }

  function drawGround(svg) {
    el('rect', {width: W, height: H, fill: '#16222a'}, svg);
    const g = el('g', {stroke: '#20303a', 'stroke-width': 1}, svg);
    const t = el('g', {fill: '#5f7b86', 'font-size': 12}, svg);
    for (let lon = 36; lon <= 58; lon += 4) {
      const x = P(lon, 0)[0];
      el('line', {x1: x, y1: 0, x2: x, y2: H}, g);
      el('text', {x: x + 4, y: H - 8}, t, lon + '°E');
    }
    for (let lat = 16; lat <= 32; lat += 4) {
      const y = P(0, lat)[1];
      el('line', {x1: 0, y1: y, x2: W, y2: y}, g);
      el('text', {x: 6, y: y - 4}, t, lat + '°N');
    }
  }

  /* Builds the map once. Returns update(state), which redraws what moves. */
  function create(svg, airports, flights, onPick) {
    svg.textContent = '';
    const defs = el('defs', {}, svg);
    const grad = el('radialGradient', {id: 'dg'}, defs);
    el('stop', {offset: 0, 'stop-color': '#d9913a', 'stop-opacity': '.85'}, grad);
    el('stop', {offset: '.55', 'stop-color': '#c4842f', 'stop-opacity': '.45'}, grad);
    el('stop', {offset: 1, 'stop-color': '#c4842f', 'stop-opacity': 0}, grad);
    const grad2 = el('radialGradient', {id: 'dg2'}, defs);
    el('stop', {offset: 0, 'stop-color': '#f3e7d3', 'stop-opacity': '.3'}, grad2);
    el('stop', {offset: 1, 'stop-color': '#f3e7d3', 'stop-opacity': 0}, grad2);
    drawGround(svg);
    const layers = {};
    for (const n of ['peak', 'dust', 'routes', 'warn', 'airports', 'planes']) layers[n] = el('g', {}, svg);
    const clock = el('text', {x: W - 16, y: H - 30, 'text-anchor': 'end', fill: '#f3e7d3', 'font-size': 30, 'font-weight': 800}, svg, '');
    const sample = el('text', {x: W - 16, y: 26, 'text-anchor': 'end', fill: '#b9a585', 'font-size': 13}, svg, 'Sample dust, schematic map');

    const at = {};
    for (const a of airports) {
      const [x, y] = P(a.lon, a.lat);
      at[a.code] = [x, y];
      el('ellipse', {cx: x, cy: y, rx: 0, ry: 0, fill: 'url(#dg)', 'data-dust': a.code}, layers.dust);
      el('ellipse', {cx: x, cy: y, rx: 0, ry: 0, fill: 'url(#dg2)', 'data-peak': a.code}, layers.peak);
      const g = el('g', {'data-ap': a.code, class: 'ap'}, layers.airports);
      el('circle', {cx: x, cy: y, r: 14, fill: 'transparent'}, g);
      el('circle', {cx: x, cy: y, r: 5, fill: '#f3e7d3'}, g);
      const side = LABELS[a.code], left = side === 'left', line = side === 'above' ? -8 : 18;
      const code = {x: left ? x - 9 : x + 9, y: side === 'below' ? y + 18 : y - 8, fill: '#f3e7d3', 'font-size': 14, 'font-weight': 700, 'text-anchor': left ? 'end' : 'start'};
      el('text', code, g, a.code);
      el('text', {x: side === 'above' || side === 'below' ? x + 46 : code.x, y: y + line, fill: '#b9a585', 'font-size': 12, 'text-anchor': code['text-anchor']}, g, a.name);
    }
    const plane = {};
    for (const f of flights) {
      const a = at[f.from], b = at[f.to];
      if (!a || !b) continue;
      const route = el('line', {x1: a[0], y1: a[1], x2: b[0], y2: b[1], 'stroke-dasharray': '5 6'}, layers.routes);
      const g = el('g', {'data-f': f.flight}, layers.planes);
      const trail = el('line', {x1: a[0], y1: a[1], 'stroke-width': 2.5, 'stroke-linecap': 'round'}, g);
      const halo = el('circle', {r: 12, 'fill-opacity': '.25'}, g);
      const shape = el('path', {d: 'M-8 -7 L10 0 L-8 7 L-4 0Z'}, g);
      const label = el('text', {fill: '#f3e7d3', 'font-size': 12}, g, f.flight);
      plane[f.flight] = {route, g, trail, halo, shape, label, a, b, angle: Math.atan2(b[1] - a[1], b[0] - a[0]) * 180 / Math.PI};
    }
    svg.addEventListener('click', e => {
      const g = e.target.closest('[data-f],[data-ap]');
      if (g) onPick(g.dataset.f ? {flight: g.dataset.f} : {airport: g.dataset.ap});
    });

    /* state: clock, layers {dust, routes, peak}, dust {code: index}, peak {code: index}, below [codes], alerts [codes with a gust front alert], unknown [codes
       without a dust forecast: a dashed ring, never an empty sky], flights [{flight, level, airborne, share 0..1, selected, done}] */
    return function update(s) {
      clock.textContent = s.clock;
      layers.dust.style.display = s.layers.dust ? '' : 'none';
      layers.peak.style.display = s.layers.peak ? '' : 'none';
      for (const e of layers.dust.children) {
        const r = 25 + 110 * (s.dust[e.dataset.dust] || 0);
        e.setAttribute('rx', (s.dust[e.dataset.dust] || 0) > 0.05 ? r.toFixed(1) : 0);
        e.setAttribute('ry', (s.dust[e.dataset.dust] || 0) > 0.05 ? (r / 1.3).toFixed(1) : 0);
        e.setAttribute('opacity', Math.min(1, (s.dust[e.dataset.dust] || 0) * 1.15).toFixed(2));
      }
      for (const e of layers.peak.children) {
        const v = s.peak[e.dataset.peak] || 0, r = 25 + 110 * v;
        e.setAttribute('rx', v > 0.05 ? r.toFixed(1) : 0);
        e.setAttribute('ry', v > 0.05 ? (r / 1.3).toFixed(1) : 0);
      }
      layers.warn.textContent = '';
      for (const code of s.below) {
        if (at[code]) el('circle', {class: 'ring', cx: at[code][0], cy: at[code][1], r: 16, fill: 'none', stroke: '#d63f26', 'stroke-width': 3}, layers.warn);
      }
      for (const code of s.alerts || []) {
        if (!at[code]) continue;
        el('circle', {cx: at[code][0], cy: at[code][1], r: 22, fill: 'none', stroke: '#b9a7ff', 'stroke-width': 2.5, 'stroke-dasharray': '6 4'}, layers.warn);
        el('text', {x: at[code][0], y: at[code][1] - 27, fill: '#b9a7ff', 'font-size': 14, 'font-weight': 800, 'text-anchor': 'middle'}, layers.warn, 'GF');
      }
      for (const code of s.layers.dust ? s.unknown || [] : []) {
        if (!at[code]) continue;
        el('circle', {cx: at[code][0], cy: at[code][1], r: 24, fill: 'none', stroke: '#b9a585', 'stroke-width': 1.5, 'stroke-dasharray': '3 4'}, layers.warn);
        el('text', {x: at[code][0] + 9, y: at[code][1] + 34, fill: '#b9a585', 'font-size': 11}, layers.warn, 'no dust forecast');
      }
      for (const f of s.flights) {
        const o = plane[f.flight];
        if (!o) continue;
        const c = COL[f.level] || COL.none;
        o.route.style.display = s.layers.routes && !f.done ? '' : 'none';
        o.route.setAttribute('stroke', c);
        o.route.setAttribute('stroke-opacity', f.selected ? '.9' : '.4');
        o.route.setAttribute('stroke-width', f.selected ? 3 : 1.5);
        o.g.style.display = f.airborne ? '' : 'none';
        if (!f.airborne) continue;
        const x = o.a[0] + (o.b[0] - o.a[0]) * f.share, y = o.a[1] + (o.b[1] - o.a[1]) * f.share;
        o.trail.setAttribute('x2', x); o.trail.setAttribute('y2', y);
        o.trail.setAttribute('stroke', c); o.trail.setAttribute('stroke-opacity', f.selected ? '.8' : '.45');
        o.halo.setAttribute('cx', x); o.halo.setAttribute('cy', y); o.halo.setAttribute('fill', c);
        o.halo.setAttribute('r', f.selected ? 16 : 12); o.halo.setAttribute('stroke', f.selected ? '#f3e7d3' : 'none');
        o.shape.setAttribute('fill', c); o.shape.setAttribute('transform', 'translate(' + x + ' ' + y + ') rotate(' + o.angle + ')');
        o.label.setAttribute('x', x + 12); o.label.setAttribute('y', y + 17);
      }
    };
  }

  window.DustMap = {create};
})();
