// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0
'use strict';

// The map: a live picture of the AWS resources behind a scene, laid out on lanes and columns.
// A node lights when one of the console's own calls matches it, or, for work only AWS does,
// when the console reads back the fact it produced (an "observed" event). Nothing animates
// that did not happen.
const Pitch = (() => {
  const SVG_NS = 'http://www.w3.org/2000/svg';
  const LANE_H = 72, COL_W = 236, LABEL_W = 110, PAD_T = 10, PAD_B = 6, NODE_W = 212, NODE_H = 52, CORNER = 10;

  function svg(tag, attrs = {}, ...children) {
    const el = document.createElementNS(SVG_NS, tag);
    for (const [k, v] of Object.entries(attrs)) if (v !== undefined && v !== null && v !== false) el.setAttribute(k, String(v));
    for (const c of children) el.append(c instanceof Node ? c : document.createTextNode(String(c)));
    return el;
  }
  function html(tag, attrs = {}, ...children) {
    const el = document.createElement(tag);
    for (const [k, v] of Object.entries(attrs)) {
      if (v === undefined || v === null || v === false) continue;
      if (k === 'class') el.className = v;
      else if (k === 'on') for (const [ev, fn] of Object.entries(v)) el.addEventListener(ev, fn);
      else el.setAttribute(k, v === true ? '' : String(v));
    }
    for (const c of children.flat()) if (c !== undefined && c !== null && c !== false) el.append(c instanceof Node ? c : document.createTextNode(String(c)));
    return el;
  }
  const clip = (t, max) => (t.length > max ? `${t.slice(0, max - 1)}\u2026` : t);
  const clock = (s) => new Date(s * 1000).toLocaleTimeString([], { hour12: false });

  // Does an event match a node? The most specific rule wins; observed events match observed rules only.
  function score(node, event) {
    const rules = event.observed ? node.observed : node.match;
    let best = 0;
    for (const rule of rules) {
      if (rule.service && rule.service !== event.service) continue;
      if (rule.operation && !String(event.operation).startsWith(rule.operation)) continue;
      if (rule.resource && !String(event.resource || '').includes(rule.resource)) continue;
      best = Math.max(best, Object.keys(rule).length + 1);
    }
    return best;
  }

  function rounded(points) {
    const parts = [`M ${points[0].x} ${points[0].y}`];
    for (let i = 1; i < points.length - 1; i += 1) {
      const p = points[i - 1], h = points[i], n = points[i + 1];
      const r = Math.min(CORNER, Math.hypot(h.x - p.x, h.y - p.y) / 2, Math.hypot(n.x - h.x, n.y - h.y) / 2);
      const ix = Math.sign(h.x - p.x), iy = Math.sign(h.y - p.y), ox = Math.sign(n.x - h.x), oy = Math.sign(n.y - h.y);
      parts.push(`L ${h.x - ix * r} ${h.y - iy * r}`, `Q ${h.x} ${h.y} ${h.x + ox * r} ${h.y + oy * r}`);
    }
    const l = points[points.length - 1];
    parts.push(`L ${l.x} ${l.y}`);
    return parts.join(' ');
  }

  class Board {
    constructor(mount, flow, lanes) {
      this.flow = flow;
      this.mount = mount;
      this.laneDefs = lanes.filter((l) => flow.nodes.some((n) => n.lane === l.id));
      this.lanes = this.laneDefs.map((l) => l.id);
      this.nodes = new Map(flow.nodes.map((n) => [n.id, { spec: n, calls: 0, ms: 0, state: 'idle', events: [], failed: false }]));
      this.cols = Math.max(...flow.nodes.map((n) => n.col)) + 1;
      this.occupied = new Set(flow.nodes.map((n) => `${n.lane}:${n.col}`));
      this.timers = new Map();
      this.selected = null;
      this.calls = 0;
      mount.replaceChildren();
      mount.classList.add('pitch');
      this.head = html('div', { class: 'pitch-head' },
        html('div', { class: 'pitch-title' }, flow.title),
        html('div', { class: 'pitch-live off' }, html('span', { class: 'pitch-dot' }), 'waiting'),
        html('div', { class: 'pitch-meta' }, `${flow.nodes.length} resources \u00b7 `, html('span', { class: 'pitch-count' }, '0 calls')),
        html('button', { class: 'ghost small', type: 'button', on: { click: () => this.onReplay?.() } }, 'Replay last run'),
        html('button', { class: 'ghost small pitch-toggle', type: 'button', 'aria-expanded': 'true', on: { click: () => this.toggle() } }, 'Hide map'));
      this.svg = this.draw();
      this.caption = html('div', { class: 'pitch-caption' }, 'Select any resource to see what it is and what touched it.');
      this.table = html('table', { class: 'pitch-trace' }, html('tbody'));
      this.inspector = html('aside', { class: 'pitch-inspector', hidden: true, 'aria-label': 'Resource details' });
      mount.append(this.head, this.svg, this.caption, html('div', { class: 'pitch-trace-wrap' }, this.table), this.inspector);
      this.liveLabel = this.head.querySelector('.pitch-live');
      this.countLabel = this.head.querySelector('.pitch-count');
      mount.addEventListener('keydown', (e) => { if (e.key === 'Escape') this.closeInspector(); });
    }

    toggle(open = this.mount.classList.contains('collapsed')) {
      this.mount.classList.toggle('collapsed', !open);
      const b = this.head.querySelector('.pitch-toggle');
      b.textContent = open ? 'Hide map' : 'Show map';
      b.setAttribute('aria-expanded', String(open));
      if (!open) this.closeInspector();
    }

    laneY(lane) { return PAD_T + this.lanes.indexOf(lane) * LANE_H + LANE_H / 2; }
    colX(col) { return LABEL_W + col * COL_W + COL_W / 2; }
    gapX(col) { return LABEL_W + (col + 1) * COL_W; }
    free(lane, from, to) { for (let c = from; c <= to; c += 1) if (this.occupied.has(`${lane}:${c}`)) return false; return true; }

    // Orthogonal routing that avoids nodes: straight, else one bend pair, else a detour through an empty lane.
    route(a, b) {
      const ax = this.colX(a.col), ay = this.laneY(a.lane), bx = this.colX(b.col), by = this.laneY(b.lane);
      const right = { x: ax + NODE_W / 2, y: ay }, left = { x: bx - NODE_W / 2, y: by };
      if (a.lane === b.lane && b.col > a.col && this.free(a.lane, a.col + 1, b.col - 1)) return [right, left];
      if (a.col === b.col) {
        const down = by > ay;
        return [{ x: ax, y: ay + (down ? NODE_H / 2 : -NODE_H / 2) }, { x: bx, y: by + (down ? -NODE_H / 2 : NODE_H / 2) }];
      }
      if (b.col > a.col) {
        const afterA = this.gapX(a.col), beforeB = this.gapX(b.col - 1);
        if (this.free(b.lane, a.col + 1, b.col - 1)) return [right, { x: afterA, y: ay }, { x: afterA, y: by }, left];
        if (this.free(a.lane, a.col + 1, b.col - 1)) return [right, { x: beforeB, y: ay }, { x: beforeB, y: by }, left];
        const ai = this.lanes.indexOf(a.lane);
        const order = [...this.lanes.keys()].filter((i) => i !== ai).sort((p, q) => Math.abs(p - ai) - Math.abs(q - ai));
        for (const li of order) {
          const lane = this.lanes[li];
          const between = [...this.lanes.keys()].filter((i) => i > Math.min(ai, li) && i < Math.max(ai, li));
          if (!this.free(lane, a.col, b.col - 1) || !between.every((i) => this.free(this.lanes[i], a.col, a.col))) continue;
          const ly = this.laneY(lane), down = li > ai;
          return [{ x: ax, y: ay + (down ? NODE_H / 2 : -NODE_H / 2) }, { x: ax, y: ly }, { x: beforeB, y: ly }, { x: beforeB, y: by }, left];
        }
      }
      if (a.lane !== b.lane) {
        // Backward (or otherwise blocked) between lanes: leave A through its top or bottom, run along the
        // lane boundary next to B, where no node sits, and enter B from above or below. Never a diagonal.
        const down = by > ay;
        const edgeY = by + (down ? -LANE_H / 2 : LANE_H / 2);
        return [{ x: ax, y: ay + (down ? NODE_H / 2 : -NODE_H / 2) }, { x: ax, y: edgeY }, { x: bx, y: edgeY },
          { x: bx, y: by + (down ? -NODE_H / 2 : NODE_H / 2) }];
      }
      return [right, left];
    }

    draw() {
      const width = LABEL_W + this.cols * COL_W, height = PAD_T + this.lanes.length * LANE_H + PAD_B;
      const root = svg('svg', { viewBox: `0 0 ${width} ${height}`, class: 'pitch-svg', role: 'img', 'aria-label': this.flow.title });
      root.style.maxWidth = `${width}px`;
      root.append(svg('defs', {}, svg('marker', { id: 'pitch-arrow', viewBox: '0 0 10 10', refX: 8, refY: 5, markerWidth: 6, markerHeight: 6, orient: 'auto-start-reverse' },
        svg('path', { d: 'M 0 0 L 10 5 L 0 10 z', class: 'pitch-arrowhead' }))));
      this.laneDefs.forEach((lane, i) => {
        const y = PAD_T + i * LANE_H;
        root.append(svg('rect', { x: 0, y, width, height: LANE_H, class: `pitch-lane ${i % 2 ? 'alt' : ''}` }));
        if (i) root.append(svg('line', { x1: 0, y1: y, x2: width, y2: y, class: 'pitch-lane-line' }));
        root.append(svg('text', { x: 12, y: y + LANE_H / 2, class: 'pitch-lane-label' }, lane.label));
      });
      this.edgeEls = new Map();
      for (const e of this.flow.edges) {
        const d = rounded(this.route(this.nodes.get(e.from).spec, this.nodes.get(e.to).spec));
        const g = svg('g', { class: 'pitch-edge' }, svg('path', { d, class: 'pitch-edge-base', 'marker-end': 'url(#pitch-arrow)' }), svg('path', { d, class: 'pitch-edge-pulse' }));
        root.append(g);
        this.edgeEls.set(`${e.from}>${e.to}`, g);
      }
      for (const entry of this.nodes.values()) {
        const s = entry.spec, x = this.colX(s.col), y = this.laneY(s.lane);
        const observedOnly = s.observed.length && !s.match.length;
        const g = svg('g', { class: `pitch-node idle ${observedOnly ? 'observed' : ''}`, tabindex: 0, role: 'button',
          'aria-label': `${s.label}${s.serviceName ? `, ${s.serviceName}` : ''}`, transform: `translate(${x - NODE_W / 2} ${y - NODE_H / 2})` });
        const icon = `/icons/${s.icon}.${s.icon === 'email' ? 'png' : 'svg'}`;
        g.append(
          svg('rect', { width: NODE_W, height: NODE_H, rx: 12, class: 'pitch-node-box' }),
          svg('image', { href: icon, x: 9, y: 9, width: 34, height: 34, class: 'pitch-icon' }),
          svg('text', { x: 52, y: s.serviceName ? 22 : 31, class: 'pitch-node-label' }, clip(s.label, 24)),
          s.serviceName ? svg('text', { x: 52, y: 38, class: 'pitch-node-sub' }, clip(s.serviceName, 28)) : '',
          svg('g', { class: 'pitch-pill', visibility: 'hidden' }, svg('rect', { height: 17, rx: 8.5, y: -9 }), svg('text', { y: 3.5 }, '')),
        );
        const select = () => this.select(s.id);
        g.addEventListener('click', select);
        g.addEventListener('keydown', (e) => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); select(); } });
        root.append(g);
        entry.el = g;
        entry.pill = g.querySelector('.pitch-pill');
      }
      return root;
    }

    setLive(state, text) { this.liveLabel.className = `pitch-live ${state}`; this.liveLabel.lastChild.textContent = text; }

    reset() {
      for (const t of this.timers.values()) clearTimeout(t);
      this.timers.clear();
      this.calls = 0;
      this.countLabel.textContent = '0 calls';
      for (const e of this.nodes.values()) { e.calls = 0; e.ms = 0; e.state = 'idle'; e.events = []; e.failed = false; e.held = false; this.paint(e); }
      for (const g of this.edgeEls.values()) g.classList.remove('live', 'done');
      this.table.tBodies[0].replaceChildren();
      this.closeInspector();
    }

    paint(e) {
      e.el.classList.remove('idle', 'active', 'done', 'seen', 'error', 'held');
      e.el.classList.add(e.state);
      const text = !e.calls ? '' : e.spec.service === 'actor' ? 'tap' : e.held ? 'held' : e.calls > 1 ? `${e.calls}\u00d7 \u00b7 ${e.ms} ms` : e.ms ? `${e.ms} ms` : 'seen';
      const w = text.length * 6.2 + 14;
      e.pill.firstChild.setAttribute('width', w);
      e.pill.firstChild.setAttribute('x', NODE_W - w - 6);
      e.pill.lastChild.setAttribute('x', NODE_W - 6 - w / 2);
      e.pill.lastChild.textContent = text;
      e.pill.setAttribute('visibility', text ? 'visible' : 'hidden');
    }

    arrive(id) {
      for (const edge of this.flow.edges) {
        if (edge.to !== id) continue;
        if (this.nodes.get(edge.from).state === 'idle') continue;
        const g = this.edgeEls.get(`${edge.from}>${edge.to}`);
        g.classList.add('live');
        setTimeout(() => { g.classList.remove('live'); g.classList.add('done'); }, 1100);
      }
    }

    activate(e, state, hold = 900) {
      this.arrive(e.spec.id);
      e.state = 'active';
      this.paint(e);
      clearTimeout(this.timers.get(e.spec.id));
      this.timers.set(e.spec.id, setTimeout(() => { e.state = state; this.paint(e); }, hold));
    }

    consume(event) {
      const hits = [...this.nodes.values()].map((e) => [e, score(e.spec, event)]).filter(([, s]) => s > 0).sort((a, b) => b[1] - a[1]);
      if (!event.observed) { this.calls += 1; this.countLabel.textContent = `${this.calls} call${this.calls === 1 ? '' : 's'}`; }
      this.log(event, hits[0]?.[0].spec.label);
      for (const [e] of hits) {
        e.calls += 1;
        if (!event.observed) e.ms = Math.round(event.ms);
        e.events.unshift(event);
        e.events.length = Math.min(e.events.length, 8);
        if (event.outcome.startsWith('error')) e.failed = true;
        if (event.outcome === 'held') e.held = true;
        this.activate(e, e.failed ? 'error' : e.held ? 'held' : event.observed ? 'seen' : 'done');
        if (this.selected === e.spec.id) this.describe(e);
      }
    }

    tap() {
      for (const e of this.nodes.values()) if (e.spec.service === 'actor') { e.calls += 1; this.activate(e, 'done', 600); }
    }

    log(event, label) {
      const body = this.table.tBodies[0];
      body.prepend(html('tr', { class: event.outcome.startsWith('error') ? 'error' : event.observed ? 'fact' : '' },
        html('td', {}, clock(event.at)),
        html('td', {}, html('span', { class: `persona ${event.observed ? 'aws' : ''}` }, event.observed ? 'AWS' : event.role)),
        html('td', {}, `${event.service}.${event.operation}`),
        html('td', { class: 'mono' }, clip(event.resource || '\u2014', 44)),
        html('td', { class: 'num' }, event.observed ? '' : `${Math.round(event.ms)} ms`),
        html('td', { class: 'hit' }, label || '')));
      while (body.children.length > 60) body.lastChild.remove();
    }

    select(id) {
      if (this.selected === id && !this.inspector.hidden) { this.closeInspector(); return; }
      this.selected = id;
      for (const e of this.nodes.values()) e.el.classList.toggle('selected', e.spec.id === id);
      this.describe(this.nodes.get(id));
    }
    closeInspector() { this.inspector.hidden = true; this.selected = null; for (const e of this.nodes.values()) e.el.classList.remove('selected'); }

    describe(e) {
      const s = e.spec;
      const how = s.match.length && s.observed.length ? 'Called by the console in this run, and confirmed by reading the result back from AWS.'
        : s.match.length ? 'Called directly by the console, as the operator role shown on each call.'
        : s.observed.length ? 'Touched by AWS, not by the console. It lights only once the console reads back the result it produced.'
        : 'The presenter\u2019s click stands in for the person.';
      const row = (k, ...v) => html('div', { class: 'insp-row' }, html('div', { class: 'insp-k' }, k), html('div', { class: 'insp-v' }, ...v));
      this.inspector.replaceChildren(...[
        html('div', { class: 'insp-head' },
          html('img', { class: 'insp-chip', src: `/icons/${s.icon}.${s.icon === 'email' ? 'png' : 'svg'}`, alt: '' }),
          html('div', {}, html('div', { class: 'insp-title' }, s.label), html('div', { class: 'insp-sub' }, s.serviceName || 'Person')),
          html('button', { class: 'ghost small insp-close', type: 'button', 'aria-label': 'Close', on: { click: () => this.closeInspector() } }, '\u00d7')),
        html('p', { class: 'insp-detail' }, s.detail),
        s.resource ? row('Resource', html('code', {}, s.resource)) : null,
        row('How we know', how),
        e.events.length ? row('This run', html('ul', { class: 'insp-calls' }, e.events.slice(0, 6).map((ev) =>
          html('li', { class: ev.outcome.startsWith('error') ? 'error' : '' }, `${ev.service}.${ev.operation}`, html('span', {}, ev.observed ? 'observed' : `${Math.round(ev.ms)} ms`))))) : null,
        s.console ? html('a', { class: 'insp-link', href: s.console, target: '_blank', rel: 'noopener noreferrer' }, 'Open in the AWS console \u2197') : null,
      ].filter(Boolean));
      this.inspector.hidden = false;
    }
  }

  return { Board };
})();
