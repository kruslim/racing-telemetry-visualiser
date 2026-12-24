/**
 * The review's two screens as DOM, from the pure models: the Debrief board ("what do I
 * work on?") and the Pitwall ("why did they say that?"). Drawing only: the rules live
 * in debrief-model.js, pitwall-model.js and call-model.js (all pinned by the shared
 * view golden file); this module turns their output into elements. Text from agents
 * and session files goes in through textContent.
 */

import { clock, humanise } from '../pitwall/format.js';
import { clear, el, setText } from '../pitwall/dom.js';
import { strip } from '../shared/call-model.js';
import { LANES, RULES, TOPICS, lanes, lapMarks, topicCounts, topicLanes } from '../shared/pitwall-model.js';

const SVG = 'http://www.w3.org/2000/svg';
function svg(tag, attrs = {}) {
  const node = document.createElementNS(SVG, tag);
  for (const [k, v] of Object.entries(attrs)) node.setAttribute(k, String(v));
  return node;
}
const AGENT_COLOUR = {
  strategist: '#c3aeff',
  vehicle_engineer: '#6cb6ff',
  spotter: '#ff9ec4',
  coach: '#5fd9a0',
  race_control: '#f2c14e',
  you: '#e8edf3',
};

// --- Debrief -------------------------------------------------------------------------

function figure(label, value, { small = '', cls = '', big = false } = {}) {
  const box = el('div', 'figure');
  const v = el('div', `v ${big ? 'big' : ''} ${cls}`.trim(), value);
  if (small) v.append(el('small', '', small));
  box.append(el('div', 'kicker', label), v);
  return box;
}

/** The result row of the board (boardHeader()). */
export function renderBoardHeader(host, header) {
  clear(host);
  if (!header) return;
  host.append(
    figure('Result', header.result, { big: true }),
    figure('Best lap', header.best, { small: header.bestLap, cls: 'tone-best' }),
    figure('Typical lap', header.typical),
    figure('Stop', header.stop, { small: header.stopFuel }),
    figure('Incidents', header.incidents, { small: header.offs, cls: 'tone-warn' }),
  );
  const where = el('div', 'where');
  where.append(el('div', '', header.laps), el('div', '', header.where));
  host.append(where);
}

/** The three things to work on (focusCards()); `onOpen(ref)` opens a lap or corner. */
export function renderFocus(host, cards, onOpen) {
  clear(host);
  if (!cards.length) {
    host.append(el('div', 'card muted', 'Nothing to pick yet: the board needs a recorded run with timed laps.'));
    return;
  }
  for (const c of cards) {
    const card = el('section', 'card focus');
    const top = el('div', 'top');
    top.append(el('span', `kicker tone-${c.tone}`, c.rank), el('span', 'meta', c.meta));
    const foot = el('div', 'foot', c.foot);
    if (c.ref) {
      const open = el('button', 'link-btn', `${c.ref.text} →`);
      open.type = 'button';
      open.onclick = () => onOpen(c.ref);
      foot.append(open);
    }
    card.append(top, el('div', 'title', c.title), el('div', 'body', c.body), foot);
    host.append(card);
  }
}

/** One bar per lap (lapBars()); the selected lap is outlined, `onPick(lap)` compares it. */
export function renderLapBars(barsHost, axisHost, bars, selected, onPick) {
  clear(barsHost);
  clear(axisHost);
  const max = Math.max(1, ...bars.map((b) => (b.delta == null ? 0 : b.delta)));
  for (const b of bars) {
    const button = el('button', 'lap-bar');
    button.type = 'button';
    if (b.tag === 'best') button.classList.add('best');
    if (!b.clean && b.tag !== 'best') button.classList.add('unclean');
    if (b.lap === selected) button.classList.add('selected');
    button.title = `Lap ${b.lap}: ${b.time}${b.incident ? ' · incident' : b.off ? ' · off track' : ''}`;
    const bar = el('div', 'bar');
    const share = b.delta == null ? 0.04 : Math.max(0.015, b.delta / max);
    bar.style.height = `${Math.round(share * 85)}%`;
    button.append(el('span', 'lbl', b.text), bar);
    button.onclick = () => onPick(b.lap);
    barsHost.append(button);
    axisHost.append(el('span', b.off ? 'off' : '', String(b.lap)));
  }
}

/** "How the pitwall did" (pitwallStats()). */
export function renderStats(host, noteHost, stats) {
  clear(host);
  if (!stats.hasCalls) {
    host.append(el('div', 'muted', 'No agents ran in this run, so there were no calls.'));
    setText(noteHost, stats.stop || '');
    return;
  }
  for (const [, value, text, tone] of stats.tiles) {
    const tile = el('div', 'stat-tile');
    tile.append(el('div', `v ${tone === 'warn' ? 'tone-warn' : ''}`.trim(), value), el('div', 'text', text));
    host.append(tile);
  }
  setText(noteHost, stats.stop || '');
}

/** The corner table (cornerRows()); `onPick(row, tr)` highlights a corner. */
export function renderCorners(table, rows, onPick) {
  clear(table);
  if (!rows.length) {
    const tr = el('tr');
    tr.append(el('td', 'muted', 'No lap comparison for this pair.'));
    table.append(tr);
    return;
  }
  const head = el('tr');
  for (const label of ['Corner', 'Time', 'What changed']) head.append(el('th', '', label));
  table.append(head);
  for (const r of rows) {
    const tr = el('tr', 'clickable');
    tr.append(
      el('td', 'name', r.title),
      el('td', `time tone-${r.tone === 'bad' ? 'warn' : 'good'}`, r.time),
      el('td', '', r.text),
    );
    tr.dataset.corner = String(r.corner.label);
    tr.onclick = () => onPick(r, tr);
    table.append(tr);
  }
}

// --- Pitwall -------------------------------------------------------------------------

/** The funnel cards (cards()). */
export function renderFunnel(host, cards) {
  clear(host);
  for (const c of cards) {
    const card = el('div', `card ${c.key}`);
    const v = el('div', 'v', String(c.value));
    if (c.key === 'on_air' && c.late) v.append(el('span', 'late', `· ${c.late} late`));
    card.append(v, el('div', 'text', c.text));
    host.append(card);
  }
}

/** The race-long lanes chart (lanes(), lapMarks()) as SVG; `onPick(callId)`. */
export function renderLanes(host, calls, topic, onPick) {
  clear(host);
  const points = lanes(calls);
  if (!points.length) {
    host.append(el('div', 'muted', 'No calls went on air in this run.'));
    return;
  }
  const marks = lapMarks(calls);
  const ts = points.map((p) => p.t).concat(marks.map(([, t]) => t));
  const t0 = Math.min(...ts);
  const t1 = Math.max(...ts);
  const width = 1200;
  const left = 120;
  const rowH = 27;
  const height = LANES.length * rowH + 30;
  const x = (t) => left + ((t - t0) / Math.max(1, t1 - t0)) * (width - left - 16);
  const root = svg('svg', { viewBox: `0 0 ${width} ${height}`, role: 'img', 'aria-label': 'every call across the race' });
  const keep = topicLanes(topic);
  LANES.forEach(([key, title], i) => {
    const y = 14 + i * rowH;
    const label = svg('text', { x: 0, y: y + 4, class: 'lane-label', fill: AGENT_COLOUR[key] });
    label.textContent = title;
    root.append(label, svg('line', { x1: left, x2: width - 8, y1: y, y2: y, stroke: '#1e2632' }));
  });
  const every = Math.max(1, Math.ceil(marks.length / 12));
  marks.forEach(([lap, t], i) => {
    if (i % every) return;
    const label = svg('text', { x: x(t), y: height - 4, class: 'lap-label', 'text-anchor': 'middle' });
    label.textContent = `L${lap}`;
    root.append(label);
  });
  const row = Object.fromEntries(LANES.map(([k], i) => [k, i]));
  for (const p of points) {
    const y = 14 + row[p.lane] * rowH;
    const colour = AGENT_COLOUR[p.lane];
    const hollow = p.status === 'late' || p.status === 'dropped';
    const dot = svg('circle', {
      cx: x(p.t),
      cy: y,
      r: 5.5,
      fill: hollow ? '#0b0e13' : colour,
      stroke: p.status === 'dropped' ? '#ffb4a8' : colour,
      'stroke-width': 2,
    });
    if (keep && !keep.includes(p.lane)) dot.classList.add('dim');
    const tip = svg('title');
    tip.textContent = p.label;
    dot.append(tip);
    dot.addEventListener('pointerup', () => onPick(p.callId));
    root.append(dot);
  }
  host.append(root);
}

/** The filter list with counts (TOPICS, topicCounts()). */
export function renderTopics(host, rulesHost, calls, topic, onPick) {
  clear(host);
  const counts = topicCounts(calls);
  for (const [key, label] of TOPICS) {
    const b = el('button', 'topic', `${label} · ${counts[key]}`);
    b.type = 'button';
    b.setAttribute('aria-pressed', String(key === topic));
    b.onclick = () => onPick(key);
    host.append(b);
  }
  setText(rulesHost, RULES);
}

function stepNode(s) {
  const node = el('div', `step tone-${s.tone}`);
  node.append(el('span', 'label', s.label));
  if (s.key === 'who' && s.agents && s.agents.length && s.tone === 'agent') {
    const title = el('span', 'title');
    s.agents.forEach((a, i) => {
      if (i) title.append(document.createTextNode(' + '));
      title.append(el('span', `agent-name ${a}`, humanise(a).replace(/^./, (c) => c.toUpperCase())));
    });
    // "Coach skipped · Race control": keep the words around the names.
    node.append(s.title !== title.textContent ? el('span', 'title', s.title) : title);
  } else if (s.key === 'air' && s.lines && s.lines.length > 1) {
    for (const line of s.lines) {
      const p = el('span', 'line');
      if (line.agent) p.append(el('span', `agent-name ${line.agent}`, `${humanise(line.agent)}: `));
      p.append(document.createTextNode(`"${line.text || ''}"`));
      node.append(p);
    }
  } else {
    node.append(el('span', 'title', s.key === 'air' && s.title ? `"${s.title}"` : s.title));
  }
  if (s.detail) node.append(el('span', 'detail', s.detail));
  return node;
}

function detailNode(call) {
  const box = el('div', 'strip-detail');
  if (!call.runs.length) {
    box.append(el('div', '', call.route === 'instant'
      ? 'A fixed phrase filled from the race data: no model was asked.'
      : 'No agent ran for this moment.'));
  }
  for (const run of call.runs) {
    box.append(el('h4', '', `${humanise(run.agent)} · ${run.model || 'model'} · ${run.status}`));
    const list = el('ul');
    list.append(el('li', '', `Model turns: ${run.turns}${run.latencyMs != null ? `, ${(run.latencyMs / 1000).toFixed(1)} s` : ''}`));
    list.append(el('li', '', `Looked up: ${run.tools.length ? run.tools.map(humanise).join(', ') : 'nothing, it had what it needed'}`));
    for (const check of run.checks) {
      const what = check.ok ? 'every number traced to the data' : `caught ${check.unsupported.join(', ') || 'a problem'}`;
      list.append(el('li', '', `Fact check: ${what}${check.repaired ? ' (repaired)' : ''}`));
      for (const r of check.reasons) list.append(el('li', 'muted', r));
    }
    if (run.outcome) list.append(el('li', '', `Outcome: ${humanise(run.outcome)}`));
    box.append(list);
  }
  for (const line of call.radio) {
    if (line.reason) box.append(el('div', 'muted', `${humanise(line.agent || 'pitwall')}: ${line.reason}`));
  }
  return box;
}

/** One strip per call (strip()); a click opens its runs and checks underneath. */
export function renderStrips(host, calls, openId, onToggle) {
  clear(host);
  if (!calls.length) {
    host.append(el('div', 'empty', 'No calls in this filter.'));
    return;
  }
  for (const call of calls.slice(0, 300)) {
    const row = el('div', 'strip');
    row.dataset.call = call.id;
    const when = el('div', 'when', clock(call.sessionTime));
    if (call.lap != null) when.append(el('small', '', `lap ${call.lap}`));
    row.append(when);
    for (const s of strip(call)) row.append(stepNode(s));
    row.onclick = () => onToggle(call.id);
    if (call.id === openId) row.append(detailNode(call));
    host.append(row);
  }
  if (calls.length > 300) host.append(el('div', 'empty', `${calls.length - 300} older calls not shown: pick a filter.`));
}
