// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0
'use strict';

// The scene app: one sport at a time, one scene at a time, each lit by the console's own AWS calls.
const $ = (id) => document.getElementById(id);
const LANES = [{ id: 'people', label: 'People' }, { id: 'ingest', label: 'Ingest' }, { id: 'flow', label: 'Journeys' }, { id: 'data', label: 'Fan 360 and data' }, { id: 'trust', label: 'Security' }];

const state = {
  catalog: null, flows: null, token: '', sport: null, sceneIndex: 0, seq: 0, run: null, lastRun: null,
  board: null, phone: null, results: {}, running: null, watchStart: 0, watchTimer: null,
};

function h(tag, cls, text) { const el = document.createElement(tag); if (cls) el.className = cls; if (text !== undefined) el.textContent = text; return el; }
function sport() { return state.catalog.sports.find((s) => s.id === state.sport); }
function scene() { return sport().scenes[state.sceneIndex]; }

async function post(path, body = {}) {
  const res = await fetch(path, { method: 'POST', headers: { 'Content-Type': 'application/json', 'X-Console-Token': state.token }, body: JSON.stringify(body) });
  const data = await res.json();
  if (!res.ok) throw new Error(data.error || res.statusText);
  return data;
}

// ---------------------------------------------------------------- navigation
function renderSports() {
  const nav = $('sports');
  nav.replaceChildren(...state.catalog.sports.map((s) => {
    const b = h('button', `sport ${s.id === state.sport ? 'on' : ''}`, s.name);
    b.type = 'button';
    b.setAttribute('aria-pressed', String(s.id === state.sport));
    b.addEventListener('click', () => { state.sport = s.id; show(Math.min(state.sceneIndex, s.scenes.length - 1)); renderSports(); });
    return b;
  }));
}

function renderNav() {
  const ol = $('scene-nav');
  ol.replaceChildren(...sport().scenes.map((sc, i) => {
    const li = h('li');
    const b = h('button', '');
    b.type = 'button';
    b.append(h('span', 'num', String(i + 1)), document.createTextNode(sc.nav));
    if (i === state.sceneIndex) b.setAttribute('aria-current', 'step');
    const r = state.results[sc.id];
    if (r) b.classList.add(r.ok ? 'done' : 'failed');
    b.addEventListener('click', () => show(i));
    li.append(b);
    return li;
  }));
}

function show(index) {
  state.sceneIndex = index;
  const sc = scene();
  const sp = sport();
  $('eyebrow').textContent = sc.eyebrow;
  $('h-scene').textContent = sc.title;
  $('lede').textContent = sc.lede;
  $('run').textContent = sc.action;
  $('run-title').textContent = sc.kind === 'trust' ? 'The guardrails' : sc.kind === 'identity' ? 'Resolve the fan' : sc.kind === 'ingest' ? 'The latest run' : 'The dry run';
  $('run-note').textContent = sc.kind === 'trust' ? '' : sc.channel === 'email' ? `Only ${sc.hero} is in the send segment.` : sc.channel === 'push' ? `Only ${sc.hero} is in the push send segment.` : '';
  $('notice').textContent = `${sp.competition} \u00b7 ${sp.notice}`;
  renderNav();
  const flow = state.flows?.[sp.id]?.[sc.kind];
  if (flow) {
    state.board = new Pitch.Board($('pitch'), flow, LANES);
    state.board.onReplay = () => replay();
  }
  state.phone.lock(sc.kind === 'trust' ? 'A real fan\u2019s phone stays like this.' : sc.kind === 'ingest' ? 'Loading data sends nothing. Phones stay quiet.' : `Run the scene to see what ${sc.hero} would receive.`);
  renderResult(state.results[sc.id]);
  $('stage').focus({ preventScroll: true });
}

// ---------------------------------------------------------------- results
function stepEl(s, i) {
  const li = h('li', `step s${Math.min(i + 1, 8)} ${s.state}`);
  li.append(h('span', 'n', s.state === 'done' ? '\u2713' : s.state === 'fail' ? '!' : String(i + 1)), h('span', 't', s.name), h('span', 'note', s.note));
  return li;
}

const ICON_FILE = (icon) => `/icons/${icon}.${icon === 'email' ? 'png' : 'svg'}`;

// One card per architecture step, revealed in order: what it is, the number that proves it, the detail.
function renderStages(stages) {
  const wrap = $('stages');
  wrap.replaceChildren(...(stages || []).map((st, i) => {
    const card = h('div', 'stage');
    card.style.animationDelay = `${i * 0.18}s`;
    const head = h('div', 'stage-head');
    const img = document.createElement('img'); img.src = ICON_FILE(st.icon); img.alt = ''; img.className = 'stage-icon';
    head.append(img, h('span', 'stage-n', String(i + 1)));
    const body = h('div', 'stage-body');
    body.append(h('div', 'stage-title', st.title), h('div', 'stage-sub', st.sub));
    const big = h('div', 'stage-big'); big.append(h('b', '', st.big), h('span', '', st.unit));
    body.append(big, h('ul', 'stage-lines'));
    for (const line of st.lines || []) body.lastChild.append(h('li', '', line));
    card.append(head, body);
    return card;
  }));
  wrap.hidden = !(stages && stages.length);
}

// The identity story, animated: records arrive one by one from each system, each sends a packet along a
// wire into the join, the rule stamps the match, then the one profile builds itself and the ledger resolves.
const wait = (ms) => new Promise((r) => setTimeout(r, ms));
const reduced = () => window.matchMedia('(prefers-reduced-motion: reduce)').matches;
let mergeSeq = 0;

function renderMerge(m) {
  const wrap = $('merge');
  mergeSeq += 1;
  if (!m) { wrap.hidden = true; wrap.replaceChildren(); return; }
  wrap.hidden = false;
  const seq = mergeSeq;
  const fast = reduced();
  const t = (ms) => (fast ? 0 : ms);

  // Columns.
  const left = h('div', 'merge-col records');
  left.append(h('h2', '', `${m.records.length} records, ${new Set(m.records.map((r) => r.system)).size} systems`));
  const mid = h('div', 'merge-col join');
  const wires = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
  wires.setAttribute('class', 'wires');
  wires.setAttribute('aria-hidden', 'true');
  const stamp = h('div', 'join-stamp');
  const ruleChips = h('div', 'join-rules');
  for (const rule of m.rules) ruleChips.append(h('div', `join-rule rule-${rule}`, rule));
  if (!m.rules.length) ruleChips.append(h('div', 'join-rule', 'no rule matched'));
  stamp.append(ruleChips,
    h('div', 'join-note', m.note),
    h('div', 'join-id', m.match_id ? `match ${m.match_id.slice(0, 8)}\u2026` : ''));
  mid.append(wires, stamp);
  const right = h('div', 'merge-col profile');
  const prof = h('div', 'prof');
  prof.append(h('div', 'prof-label', 'One profile in Customer Profiles'), h('div', 'prof-name', m.profile.name));
  if (m.profile.club) prof.append(h('div', 'prof-club', m.profile.club));
  prof.append(h('code', 'prof-id', m.profile.fan_id));
  // Profile facts as labelled cells, in plain words.
  const CHANNEL = { email: 'Email', sms: 'SMS', push: 'Push' };
  const PURPOSE = { marketing: 'Marketing', partner_offers: 'Partner offers' };
  const cap = (t) => (t ? t.charAt(0).toUpperCase() + t.slice(1) : t);
  const a = m.profile.attributes;
  const facts = [
    ['Membership', [cap(a.membership_status), a.membership_tier].filter(Boolean).join(' \u00b7 ')],
    ['Member since', a.member_since],
    ['Juniors', a.juniors],
    ['Games this season', a.games_this_season],
    ['Club app', a.app_user === 'true' ? 'Yes' : a.app_user === 'false' ? 'No' : ''],
  ].filter(([, v]) => v !== undefined && v !== '');
  const grid = h('dl', 'prof-facts');
  for (const [k, v] of facts) {
    const cell = h('div', 'fact build');
    cell.append(h('dt', '', k), h('dd', '', v));
    grid.append(cell);
  }
  prof.append(grid);

  // The preference ledger: every record, newest first; the latest per channel and purpose wins.
  prof.append(h('div', 'prof-label', `Preference records \u00b7 ${m.ledger.length} \u00b7 latest wins`));
  const ledger = h('ul', 'ledger');
  for (const item of m.ledger) {
    const li = h('li', `pending ${item.state}`);
    li.dataset.wins = item.wins ? '1' : '0';
    li.append(h('span', 'lg-ch', CHANNEL[item.channel] || item.channel),
      h('span', 'lg-pu', PURPOSE[item.purpose] || item.purpose),
      h('span', `pill ${item.state}`, item.state === 'opted_in' ? 'Opted in' : 'Opted out'),
      h('span', 'lg-src', `${cap(item.source)} \u00b7 ${String(item.updated_at).slice(0, 10)}`));
    ledger.append(li);
  }
  prof.append(ledger);

  // What segments read: one can_<channel>_<purpose> flag per cell, as a small matrix.
  prof.append(h('div', 'prof-label', 'What segments read'));
  const flags = h('table', 'flags');
  const head = h('tr');
  head.append(h('th', ''), ...Object.values(PURPOSE).map((p) => h('th', '', p)));
  flags.append(head);
  for (const [ch, label] of Object.entries(CHANNEL)) {
    const row = h('tr');
    row.append(h('th', '', label));
    for (const pu of Object.keys(PURPOSE)) {
      const v = m.profile.flags[`can_${ch}_${pu}`];
      const cell = h('td', `flag build ${v === 'true' ? 'yes' : 'no'}`, v === 'true' ? '\u2713 Yes' : '\u2715 No');
      cell.title = `can_${ch}_${pu} = ${v || 'false'}`;
      row.append(cell);
    }
    flags.append(row);
  }
  prof.append(flags);
  right.append(prof);
  wrap.replaceChildren(left, mid, right);

  // Record cards, built now but revealed in sequence.
  const cards = m.records.map((r) => {
    const card = h('div', 'rec pending');
    const head = h('div', 'rec-head');
    head.append(h('b', '', r.system), h('code', '', r.id));
    card.append(head);
    if (r.rule && r.rule !== 'NoRule') card.append(h('div', `rec-rule rule-${r.rule}`, `joined by ${r.rule_label || r.rule}`));
    const dl = h('dl', 'rec-fields');
    for (const [k, v] of Object.entries(r.fields)) {
      dl.append(h('dt', '', k.replace(/_/g, ' ')), h('dd', m.differs.includes(k) ? 'differs' : '', v || '\u2014'));
    }
    card.append(dl);
    left.append(card);
    return card;
  });

  // Wires from each card's right edge to the stamp, drawn after layout so the geometry is real.
  const drawWires = () => {
    const box = mid.getBoundingClientRect();
    const target = stamp.querySelector('.join-rule').getBoundingClientRect();
    const ty = target.top + target.height / 2 - box.top;
    wires.setAttribute('viewBox', `0 0 ${box.width} ${box.height}`);
    wires.setAttribute('width', box.width);
    wires.setAttribute('height', box.height);
    wires.replaceChildren();
    return cards.map((card, i) => {
      const r = card.getBoundingClientRect();
      const sy = r.top + r.height / 2 - box.top;
      const sx = r.right - box.left; // from the card's own right edge
      const endX = Math.max(sx + 40, target.left - box.left - 6); // to the stamp's left edge
      const mx = (sx + endX) / 2;
      const d = `M ${sx} ${sy} C ${mx} ${sy}, ${mx} ${ty}, ${endX} ${ty}`;
      const path = document.createElementNS('http://www.w3.org/2000/svg', 'path');
      path.setAttribute('d', d);
      path.setAttribute('class', `wire rule-${m.records[i].rule}`);
      const packet = document.createElementNS('http://www.w3.org/2000/svg', 'circle');
      packet.setAttribute('r', '6');
      packet.setAttribute('class', 'packet');
      packet.style.offsetPath = `path("${d}")`;
      wires.append(path, packet);
      return { path, packet };
    });
  };

  (async () => {
    await wait(t(80));
    if (seq !== mergeSeq) return;
    let drawn = drawWires();
    const redraw = () => { if (seq === mergeSeq) drawn = drawWires(); };
    window.addEventListener('resize', redraw, { once: true });
    // 1. Records arrive, one system at a time.
    for (let i = 0; i < cards.length; i += 1) {
      if (seq !== mergeSeq) return;
      cards[i].classList.remove('pending');
      cards[i].classList.add('arrive');
      await wait(t(420));
    }
    drawn = drawWires();
    // 2. Each record sends its packet down the wire into the join.
    for (let i = 0; i < drawn.length; i += 1) {
      if (seq !== mergeSeq) return;
      drawn[i].path.classList.add('lit');
      drawn[i].packet.classList.add('go');
      cards[i].classList.add('sent');
      await wait(t(380));
    }
    await wait(t(500));
    if (seq !== mergeSeq) return;
    // 3. The rule stamps the match.
    stamp.classList.add('stamped');
    for (const w of drawn) w.path.classList.add('joined');
    await wait(t(550));
    if (seq !== mergeSeq) return;
    // 4. The profile builds itself.
    prof.classList.add('arrive');
    await wait(t(300));
    for (const el of prof.querySelectorAll('.build')) {
      if (seq !== mergeSeq) return;
      el.classList.add('on');
      await wait(t(60));
    }
    // 5. The ledger resolves: every record shows, then the older ones fall away.
    for (const li of ledger.children) {
      if (seq !== mergeSeq) return;
      li.classList.remove('pending');
      await wait(t(120));
    }
    await wait(t(500));
    for (const li of ledger.children) li.classList.add(li.dataset.wins === '1' ? 'wins' : 'older');
    await wait(t(300));
    if (seq !== mergeSeq) return;
    flags.classList.add('settled');
  })();
}

// The ingest story, animated from the real run: each system's export lands at its real offset and
// sends a packet into the delivery bucket, the gate counts deliveries until all are in, then the
// pipeline's steps light in order with their measured durations and the Fan 360 counter fills.
let ingestSeq = 0;
function renderIngest(m) {
  const wrap = $('ingest');
  ingestSeq += 1;
  if (!m) { wrap.hidden = true; wrap.replaceChildren(); return; }
  wrap.hidden = false;
  const seq = ingestSeq;
  const fast = reduced();
  const t = (ms) => (fast ? 0 : ms);
  const fmt = (sec) => (sec >= 90 ? `${(sec / 60).toFixed(1)} min` : `${Math.round(sec)} s`);

  const left = h('div', 'ing-col ing-systems');
  left.append(h('h2', '', `${m.systems.length} systems deliver`));
  const cards = m.systems.map((x) => {
    const c = h('div', 'ing-sys');
    const img = document.createElement('img'); img.src = ICON_FILE('sources'); img.alt = '';
    const body = h('div', 'ing-sys-body');
    body.append(h('b', '', x.label), h('span', 'ing-sys-files', `${x.landing || `${x.files.length} files`}${x.mode === 'delta' ? ' \u00b7 changes only' : ''}`));
    const n = h('div', 'ing-sys-n'); n.append(h('b', '', '0'), h('span', '', x.mode === 'delta' ? 'changed' : 'records'));
    const at = h('code', 'ing-sys-at', `+${Math.round(x.at)} s`);
    c.append(img, body, n, at);
    left.append(c);
    return { el: c, n: n.firstChild, x };
  });

  const mid = h('div', 'ing-col ing-gate');
  const bucket = h('div', 'ing-bucket');
  const bimg = document.createElement('img'); bimg.src = ICON_FILE('s3'); bimg.alt = '';
  const bcount = h('b', '', '0');
  bucket.append(bimg, h('div', 'ing-label', 'Raw zone, then Transform'), bcount, h('span', 'ing-unit', m.systems.some((x) => x.mode === 'delta') ? 'records changed' : 'records standardised'));
  const gate = h('div', 'ing-gatebox');
  const gimg = document.createElement('img'); gimg.src = ICON_FILE('sfn'); gimg.alt = '';
  const dots = h('div', 'ing-dots');
  m.systems.forEach(() => dots.append(h('i', '')));
  const gnote = h('div', 'ing-gnote', 'waiting for every system');
  gate.append(gimg, h('div', 'ing-label', 'Gate'), dots, gnote);
  mid.append(bucket, h('div', 'ing-arrow', '\u2193'), gate);

  const right = h('div', 'ing-col ing-run');
  right.append(h('h2', '', 'Fan pipeline'));
  const rows = m.timeline.map((st) => {
    const r = h('div', 'ing-step');
    r.append(h('span', 'ing-dot', ''), h('b', '', st.label), h('code', '', fmt(st.seconds)), h('span', 'ing-note', st.note));
    right.append(r);
    return r;
  });
  const fan = h('div', 'ing-fan');
  const fimg = document.createElement('img'); fimg.src = ICON_FILE('connect'); fimg.alt = '';
  const fcount = h('b', '', '0');
  fan.append(fimg, h('div', 'ing-label', 'Fan 360'), fcount,
    h('span', 'ing-unit', `fans, from ${m.records} records held (${m.duplicates} duplicates resolved)`));
  right.append(fan);
  wrap.replaceChildren(left, mid, right);

  const tick = async (el, to, ms) => {
    const steps = fast ? 1 : 14;
    for (let i = 1; i <= steps; i += 1) { if (seq !== ingestSeq) return; el.textContent = String(Math.round((to * i) / steps)); await wait(ms / steps); }
  };
  (async () => {
    let landed = 0;
    const span = Math.max(1, ...m.systems.map((x) => x.at));
    for (const [i, c] of cards.entries()) {
      if (seq !== ingestSeq) return;
      await wait(t(i === 0 ? 300 : Math.min(1400, Math.max(450, ((c.x.at - cards[i - 1].x.at) / span) * 2600))));
      c.el.classList.add('in');
      const packet = h('span', 'ing-packet', ''); c.el.append(packet);
      await tick(c.n, c.x.records, t(500));
      landed += c.x.records; bcount.textContent = String(landed);
      dots.children[i].classList.add('on');
      gnote.textContent = i + 1 < cards.length ? `${i + 1} of ${cards.length} delivered: waiting` : `all ${cards.length} delivered: run started`;
    }
    gate.classList.add('open');
    const longest = Math.max(1, ...m.timeline.map((st) => st.seconds));
    for (const r of rows) {
      if (seq !== ingestSeq) return;
      r.classList.add('on');
      await wait(t(350 + 900 * (m.timeline[rows.indexOf(r)].seconds / longest)));
      r.classList.add('done');
    }
    fan.classList.add('in');
    await tick(fcount, m.fans, t(900));
  })();
}

function renderResult(r) {
  const sc = scene();
  $('steps').replaceChildren();
  $('audience').hidden = true;
  $('headline').hidden = true;
  $('send-gate').hidden = true;
  renderMerge(null);
  renderIngest(null);
  renderStages(null);
  setWatch(0, 's', 'Run the scene');
  if (!r) return;
  renderMerge(r.merge);
  renderIngest(r.ingest);
  renderStages(r.stages);
  $('steps').replaceChildren(...(r.steps || []).map(stepEl));
  if (r.audience && !['identity', 'trust', 'ingest'].includes(sc.kind)) {
    $('audience').hidden = false;
    $('aud-business').textContent = String(r.audience.business);
    $('aud-send').textContent = String(r.audience.send);
  }
  if (r.headline) {
    const el = $('headline');
    el.hidden = false;
    el.className = `headline ${r.ok ? 'ok' : 'bad'}`;
    el.textContent = r.error ? `${r.headline}: ${r.error}` : r.headline;
  }
  if (r.send && sc.kind !== 'trust') { $('send-gate').hidden = false; $('send-command').textContent = r.send.command; }
  if (r.stopwatch) setWatch(r.stopwatch.ms / 1000, r.stopwatch.unit, r.stopwatch.target, true);
  if (r.phone) {
    if (r.phone.type === 'push') state.phone.notify({ app: r.phone.app, title: r.phone.title, body: r.phone.body, meta: `${r.phone.status} \u00b7 picked by ${r.phone.source}` });
    else if (r.phone.type === 'email') state.phone.mail(r.phone);
    else if (r.phone.type === 'profile') state.phone.profile(r.phone);
  } else if (sc.kind === 'trust') state.phone.sealed(Boolean(r.ready));
}

function setWatch(seconds, unit, target, beat = false) {
  $('watch').textContent = seconds.toFixed(1);
  $('watch-unit').textContent = ` ${unit}`;
  $('watch-target').textContent = target;
  $('watch').parentElement.classList.toggle('beat', beat);
}

function startWatch() {
  state.watchStart = performance.now();
  clearInterval(state.watchTimer);
  state.watchTimer = setInterval(() => setWatch((performance.now() - state.watchStart) / 1000, 's so far', 'live from the account'), 100);
}

// ---------------------------------------------------------------- running
async function run() {
  if (state.running) return;
  const sc = scene();
  state.board?.reset();
  state.board?.setLive('on', 'live from the account');
  state.board?.tap();
  state.phone.lock('');
  renderResult(null);
  startWatch();
  try {
    const { run: id } = await post(sc.kind === 'trust' ? '/api/preflight' : '/api/run', { scene: sc.id });
    state.run = id;
    state.lastRun = { id, scene: sc.id };
  } catch (err) {
    clearInterval(state.watchTimer);
    status(err.message, true);
  }
}

async function replay() {
  if (!state.lastRun || state.running) return;
  const events = await fetch(`/api/runs/${state.lastRun.id}`).then((r) => r.json());
  const board = state.board;
  board.reset();
  board.setLive('replay', 'replaying the last live run');
  board.tap();
  let prev = events[0]?.at;
  for (const e of events) {
    await new Promise((r) => setTimeout(r, Math.min(700, Math.max(120, (e.at - prev) * 1000 / 3))));
    prev = e.at;
    if (board !== state.board) return;
    board.consume(e);
  }
  board.setLive('on', 'replay finished');
}

function status(text, bad = false) { const el = $('status-line'); el.textContent = text; el.classList.toggle('bad', bad); }

function paintReady(ready) {
  const b = $('ready');
  b.className = `ghost ${ready ? (ready.ready ? 'ok' : 'bad') : ''}`;
  $('ready-label').textContent = ready ? (ready.ready ? 'READY' : 'NOT READY') : 'Preflight';
  const strip = $('trust-strip');
  const set = (k, on) => strip.querySelector(`[data-k="${k}"]`).classList.toggle('ok', on);
  set('role', Boolean(state.flows));
  set('dormant', Boolean(ready?.ready));
  set('dry', Boolean(ready?.ready));
}

async function poll() {
  try {
    const res = await fetch(`/api/state?after=${state.seq}`);
    const s = await res.json();
    for (const e of s.events) {
      state.seq = Math.max(state.seq, e.seq);
      if (state.board && state.run && e.run === state.run) state.board.consume(e);
    }
    const wasRunning = state.running;
    state.running = s.running;
    $('run').disabled = Boolean(s.running);
    $('ready').disabled = Boolean(s.running);
    $('reset').disabled = Boolean(s.running);
    if (s.results) state.results = s.results;
    if (wasRunning && !s.running) {
      clearInterval(state.watchTimer);
      state.run = null;
      state.board?.setLive('on', 'run complete');
      if (s.last?.scene === scene().id) renderResult(s.last);
      renderNav();
      // nosemgrep: javascript.lang.correctness.missing-template-string-indicator.missing-template-string-indicator -- false positive: {{...}} is Amazon Connect template syntax or an object literal
      status(s.last?.ok ? `${scene().nav}: verified in dry run at ${new Date().toLocaleTimeString([], { hour12: false })}` : `${scene().nav}: ${s.last?.error || 'check failed'}`, !s.last?.ok);
    }
    paintReady(s.ready);
    if (!s.running && !wasRunning && !$('status-line').textContent.includes('verified')) status(s.ready ? (s.ready.ready ? 'READY. Pick a scene and run it.' : 'A guardrail check failed. Open Guardrails.') : 'Connected. Run Preflight to check every guardrail.');
  } catch (err) { status('Console not reachable. Is npm run console still running?', true); }
  setTimeout(poll, 300);
}

async function init() {
  const cat = await fetch('/api/catalog').then((r) => r.json());
  state.catalog = cat;
  state.token = cat.token;
  state.sport = cat.sports[0].id;
  state.phone = new Device.Phone($('device'));
  renderSports();
  show(0);
  status('Reading the deployment as the operator role\u2026');
  try {
    const res = await fetch('/api/flows');
    if (!res.ok) throw new Error((await res.json()).error);
    state.flows = await res.json();
    $('trust-strip').querySelector('[data-k="role"]').classList.add('ok');
    show(state.sceneIndex);
  } catch (err) { status(`Cannot read the deployment: ${err.message}`, true); }
  $('run').addEventListener('click', run);
  $('ready').addEventListener('click', () => { const i = sport().scenes.findIndex((s) => s.kind === 'trust'); show(i); run(); });
  $('reset').addEventListener('click', async () => {
    try { await post('/api/reset'); } catch (err) { status(err.message, true); return; }
    state.seq = 0; state.run = null; state.lastRun = null; state.results = {};
    show(state.sceneIndex);
    paintReady(null);
    status('Reset. Run Preflight to check every guardrail.');
  });
  document.addEventListener('keydown', (e) => {
    if (e.target.tagName === 'INPUT' || e.target.tagName === 'SELECT') return;
    if (e.key === 'ArrowRight') show(Math.min(state.sceneIndex + 1, sport().scenes.length - 1));
    if (e.key === 'ArrowLeft') show(Math.max(state.sceneIndex - 1, 0));
    if (e.key.toLowerCase() === 'r' && !e.metaKey && !e.ctrlKey) run();
  });
  poll();
}

document.addEventListener('DOMContentLoaded', init);
