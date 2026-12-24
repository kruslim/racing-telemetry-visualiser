/**
 * The post-race review (as in RTV Desktop):
 *
 *   ?screen=after    where the time went, what to work on, did the pit wall help, and the
 *                    race sheet of the whole race (shared/after-model.js, sheet-model.js)
 *   ?screen=corner   one part of the track, one lap against the best (`segment`, `lap`)
 *   ?screen=loop     how one call was made (`call`)
 *   ?screen=calls    every call of the run as strips, with a topic filter
 *   ?screen=detail   two laps compared, the replay with the radio, the summary
 *
 * The flow graph, agent runs and the agent audit live in the Diagnostics drawer.
 *
 *   /race-sheet, /corner-study          ─► the race sheet, one corner
 *   /sessions, /laps, /summary          ─► the menu of races + race summary
 *   /pitwall-runs, /pitwall-log         ─► timeline, flow graph, runs, radio, audit
 *   /pitwall-log/state?t=               ─► the car at the cursor
 *   /compare, /coaching/delta, /trackmap ─► lap traces + map
 *   /coaching/lap-findings              ─► corners, sectors, driver inputs
 *
 * The replay reads the *recorded* journal; nothing is re-run and no model is
 * called. The flow graph and the runs panel are the live view's own components
 * fed by shared/activity-model.js's reduce() up to the cursor, so the review and
 * the live view cannot disagree about what happened.
 *
 * Grouping lives in review-model.js (tested under node); this file is wiring.
 * State lives in the URL (screen, session, run, main, ref, t), never in storage.
 *
 * Static mode (`?static=<folder>/`, the GitHub Pages export): the same requests are
 * answered from the JSON files scripts/export_session.py wrote (static-data.js maps
 * them); recording and importing are hidden because there is no server.
 */

import { AGENTS, edgesFor, meanLatency, reduce } from '../shared/activity-model.js';
import { FlowGraph } from '../shared/flow-graph.js';
import { Timeline, clock as tlClock } from '../shared/timeline.js';
import { RunsPanel } from '../live/runs-panel.js';
import { NA, cornerTitle, humanise, isNum, lapTime, num, signed } from '../pitwall/format.js';
import { clear, el, setText } from '../pitwall/dom.js';
import { tempsAge } from '../pitwall/view-model.js';
import { TraceStack, TrackMap } from './charts.js';
import { mergeCompare, stateAt, staticBase, staticPlan } from './static-data.js';
import { build as buildCalls } from '../shared/call-model.js';
import { filterCalls, cards as funnelCards } from '../shared/pitwall-model.js';
import {
  headline, helped, lapToOpen, raceLabel, where, workOn,
} from '../shared/after-model.js';
import { build as buildSheet, rounds, segmentName } from '../shared/sheet-model.js';
import { recorded } from '../shared/shell-model.js';
import { renderHelped, renderWhere, renderWork } from '../views/after.js';
import { button, wireMenu, wireNight } from '../views/page.js';
import { RaceSheet, RowStory } from '../views/race-sheet.js';
import { CornerScreen, LoopScreen } from '../views/screens.js';
import { cornerHead, cornerRows } from './debrief-model.js';
import {
  renderCorners, renderFunnel, renderLanes, renderStrips, renderTopics,
} from './screens.js';
import {
  airBadge,
  auditRows,
  bounds,
  cornerSpan,
  defaultLaps,
  eventsUpTo,
  filterAudit,
  isClean,
  lapAt,
  laneItems,
  pointAtPct,
  radioUpTo,
  toMetres,
  trackEvents,
} from './review-model.js';

const API = '/api/v1';
const $ = (id) => document.getElementById(id);
const q = (role) => document.querySelector(`[data-role="${role}"]`);

/** Channels on the lap traces: [channel, label, unit, scale, digits]. */
const TRACE_CHANNELS = [
  ['Speed', 'speed', 'km/h', 3.6, 0],
  ['Throttle', 'throttle', '%', 100, 0],
  ['Brake', 'brake', '%', 100, 0],
  ['SteeringWheelAngle', 'steering', 'deg', 180 / Math.PI, 0],
  ['Gear', 'gear', '', 1, 0],
];

const params = new URLSearchParams(window.location.search);
/** The exported-session folder in static mode, else null (talk to the API). */
const STATIC = staticBase(params.get('static'));
const SCREENS = ['after', 'corner', 'loop', 'calls', 'detail'];
/** Names of screens in older links. */
const OLD_SCREENS = { debrief: 'after', pitwall: 'calls' };
/** The folds of the detail screen that a link can open. */
const SECTIONS = { traces: 'more-laps', replay: 'more-replay', summary: 'more-summary' };

/** What the URL says about the screen, apart from which race it shows. */
function screenOf(query) {
  const asked = query.get('screen');
  const screen = OLD_SCREENS[asked] || asked;
  return {
    screen: SCREENS.includes(screen) ? screen : 'after',
    segment: query.get('segment'),
    lap: query.has('lap') ? Number(query.get('lap')) : null,
    call: query.get('call'),
    section: query.get('section'),
  };
}

const view = {
  ...screenOf(params),
  data: null, // GET /sessions/{id}/race-sheet
  summary: null,
  cell: null, // {row, lap} last chosen on the sheet
  topic: params.get('topic') || 'all',
  calls: [],
  board: null,
  openCall: null,
  sessions: [],
  sessionId: params.get('session') || '',
  runs: [],
  runId: params.get('run') || '',
  laps: [],
  records: [],
  audit: [],
  range: null,
  t: params.has('t') ? Number(params.get('t')) : null,
  playing: false,
  hasAgents: false,
  main: params.has('main') ? Number(params.get('main')) : null,
  ref: params.has('ref') ? Number(params.get('ref')) : null,
  findings: null,
  mapPoints: [],
  lapLength: null,
};

const timeline = new Timeline(q('timeline'), {
  lanes: [
    { id: 'laps', label: 'laps' },
    { id: 'flags', label: 'flags' },
    { id: 'events', label: 'race events' },
    ...AGENTS.map((a) => ({ id: a, label: humanise(a) })),
    { id: 'radio', label: 'radio' },
  ],
});
const flow = new FlowGraph(q('flow'));
const runsPanel = new RunsPanel($('panel-runs'), { labels: humanise });
const traces = new TraceStack(q('traces'), { onHover: (m) => hoverAt(m) });
const trackMap = new TrackMap(q('trackmap'));

// --------------------------------------------------------------------------
// helpers
// --------------------------------------------------------------------------
async function getJson(path) {
  if (STATIC) return getStatic(path);
  const response = await fetch(`${API}${path}`);
  const body = await response.json().catch(() => ({}));
  if (!response.ok) {
    const error = new Error(body.detail || `${response.status}`);
    error.status = response.status;
    throw error;
  }
  return body;
}

const staticCache = new Map();
async function staticFile(file) {
  if (!staticCache.has(file)) {
    staticCache.set(
      file,
      fetch(`${STATIC}${file}`).then(async (response) => {
        if (!response.ok) {
          const error = new Error(response.status === 404 ? 'not part of this export' : `${response.status}`);
          error.status = response.status;
          throw error;
        }
        return response.json();
      })
    );
  }
  try {
    return await staticCache.get(file);
  } catch (error) {
    staticCache.delete(file);
    throw error;
  }
}

/** getJson() in static mode: the same payloads, read from the exported files. */
async function getStatic(path) {
  const plan = staticPlan(path);
  if (!plan) {
    const error = new Error('not part of this export');
    error.status = 404;
    throw error;
  }
  if (plan.file) return staticFile(plan.file);
  if (plan.compare) {
    const merged = mergeCompare(await Promise.all(plan.compare.files.map((f) => staticFile(f).catch(() => null))));
    if (!merged) throw new Error('not part of this export');
    return merged;
  }
  const body = await staticFile(plan.state.file);
  const record = stateAt(body.records, plan.state.t);
  if (!record) throw new Error('no state snapshots in this run');
  return { session_id: body.session_id, run_id: body.run_id, record };
}

function notice(text) {
  setText($('app-notice'), text || '');
  $('app-notice').hidden = !text;
}

/** The page's address as it stands; `over` overrides the screen. */
function address(over = {}) {
  const at = { ...view, ...over };
  const next = new URLSearchParams();
  if (STATIC) next.set('static', params.get('static'));
  if (document.documentElement.classList.contains('night')) next.set('night', '1');
  if (at.screen !== 'after') next.set('screen', at.screen);
  if (at.screen === 'corner') {
    if (at.segment) next.set('segment', at.segment);
    if (isNum(at.lap)) next.set('lap', String(at.lap));
  }
  if (at.screen === 'loop' && at.call) next.set('call', at.call);
  if (at.screen === 'calls' && at.topic !== 'all') next.set('topic', at.topic);
  if (at.sessionId) next.set('session', at.sessionId);
  if (at.runId) next.set('run', at.runId);
  if (at.screen === 'detail') {
    if (at.section) next.set('section', at.section);
    if (isNum(at.main)) next.set('main', String(at.main));
    if (isNum(at.ref)) next.set('ref', String(at.ref));
    if (isNum(at.t)) next.set('t', at.t.toFixed(1));
  }
  return `${window.location.pathname}?${next}`;
}

let urlTimer = null;
function saveUrl() {
  clearTimeout(urlTimer);
  urlTimer = setTimeout(() => window.history.replaceState(window.history.state, '', address()), 300);
}

function row(cells, className) {
  const tr = el('tr', className || '');
  for (const cell of cells) {
    if (cell instanceof Node) {
      const td = el('td');
      td.append(cell);
      tr.append(td);
    } else if (cell && typeof cell === 'object') {
      tr.append(el('td', cell.cls || '', cell.text));
    } else {
      tr.append(el('td', '', cell));
    }
  }
  return tr;
}

function head(table, labels) {
  const tr = el('tr');
  for (const label of labels) {
    const [text, cls] = Array.isArray(label) ? label : [label, ''];
    tr.append(el('th', cls, text));
  }
  table.append(tr);
}

// --------------------------------------------------------------------------
// sessions and runs
// --------------------------------------------------------------------------
async function loadSessions(select) {
  try {
    view.sessions = (await getJson('/sessions?limit=200')).sessions || [];
  } catch (_) {
    view.sessions = [];
  }
  if (!view.sessions.length) {
    renderAfter();
    return;
  }
  const wanted = select || view.sessionId;
  const pick = view.sessions.some((s) => s.session_id === wanted) ? wanted : view.sessions[0].session_id;
  // A link without a session means the newest one, on the screen it asks for.
  await selectSession(pick, { keepUrl: !view.sessionId || pick === view.sessionId });
}

async function selectSession(sessionId, { keepUrl = false } = {}) {
  view.sessionId = sessionId;
  if (!keepUrl) {
    view.runId = '';
    view.main = null;
    view.ref = null;
    view.t = null;
    if (['corner', 'loop'].includes(view.screen)) view.screen = 'after';
  }
  view.data = null;
  renderAfter();
  try {
    view.laps = (await getJson(`/sessions/${sessionId}/laps`)).laps || [];
  } catch (_) {
    view.laps = [];
  }
  await loadRuns();
  setupLapPickers();
  await loadRun();
  saveUrl();
}

async function loadRuns() {
  let body = { runs: [], default_run: null };
  try {
    body = await getJson(`/sessions/${view.sessionId}/pitwall-runs`);
  } catch (_) {
    /* no journal yet */
  }
  view.runs = body.runs || [];
  if (!view.runs.some((r) => r.run_id === view.runId)) view.runId = body.default_run || '';
  const recording = body.recording && body.recording.session_id === view.sessionId;
  setText($('session-status'), recording ? 'This race is being recorded right now. Reload when it ends.' : '');
}

async function loadRun() {
  view.data = null;
  view.summary = null;
  view.cell = null;
  view.board = null;
  const sheet = loadSheet();
  const run = view.runs.find((r) => r.run_id === view.runId) || null;
  view.records = [];
  if (run) {
    try {
      const body = await getJson(
        `/sessions/${view.sessionId}/pitwall-log?run=${encodeURIComponent(run.run_id)}&limit=200000`
      );
      view.records = body.records || [];
    } catch (error) {
      notice(`The record of the pit wall cannot be read: ${error.message}`);
    }
  }
  view.hasAgents = !!(run && run.has_agents);
  view.calls = buildCalls(view.records);
  view.openCall = null;
  renderPitwall();
  await sheet;
  loadBoard();
  view.audit = auditRows(view.records);
  view.range = bounds(run, view.laps);

  const lanes = laneItems(view.records, view.laps);
  for (const [id, items] of Object.entries(lanes)) timeline.setItems(id, items);
  if (view.range) timeline.setRange(view.range[0], view.range[1]);
  setText(
    q('replay-sub'),
    !run
      ? 'the pit wall has not run over this race'
      : view.hasAgents
        ? `${run.source} run · ${run.counts.run_start || 0} agent runs · ${run.counts.radio || 0} radio calls`
        : `${run.source} run · race engine only (no agents were running, so no radio)`
  );
  renderAuditFilters();
  renderAudit();
  showScreen();
  await loadSummary();
  renderAfter();
  const start = view.range ? view.range[0] : 0;
  seek(isNum(view.t) && view.range && view.t >= view.range[0] && view.t <= view.range[1] ? view.t : start);
  drawMarkers();
}

// --------------------------------------------------------------------------
// summary
// --------------------------------------------------------------------------
async function loadSummary() {
  const grid = q('summary-grid');
  clear(grid);
  let s;
  try {
    const run = view.runId ? `?run=${encodeURIComponent(view.runId)}` : '';
    s = await getJson(`/sessions/${view.sessionId}/summary${run}`);
    view.summary = s;
  } catch (error) {
    grid.append(el('div', 'muted', `no summary: ${error.message}`));
    return;
  }
  const session = view.sessions.find((x) => x.session_id === view.sessionId) || {};
  setText(q('summary-sub'), [session.track_name, session.kind].filter(Boolean).join(' · '));
  const cell = (k, v, sub) => {
    const c = el('div', 'summary-cell');
    c.append(el('span', 'k', k), el('span', 'v', v));
    if (sub) c.append(el('span', 'sub', sub));
    grid.append(c);
  };
  const pos = (p) => (isNum(p) ? `P${p}` : NA);
  cell('result', `${pos(s.start_position)} → ${pos(s.finish_position)}`, 'start → finish');
  cell('best lap', lapTime(s.best_time), isNum(s.best_lap) ? `lap ${s.best_lap}` : '');
  cell('median clean lap', lapTime(s.median_time), isNum(s.stdev_time) ? `σ ${num(s.stdev_time, 2, ' s')}` : '');
  cell('laps', `${s.laps}`, `${s.clean_laps} clean`);
  cell('pit stops', `${s.pit_stops}`, `${(s.stints || []).length} stints`);
  cell('fuel used', num(s.fuel_used_l, 1, ' L'), isNum(s.fuel_per_lap_l) ? `${num(s.fuel_per_lap_l, 2)} L/lap` : '');
  cell('incidents', isNum(s.incidents) ? `${s.incidents}x` : NA, `${(s.events || {}).offtrack || 0} off-tracks`);
  cell('race events', `${Object.values(s.events || {}).reduce((a, b) => a + b, 0)}`, 'from the detectors');
  cell('radio calls', `${s.radio_calls}`, s.radio_refused ? `${s.radio_refused} refused` : '');
  cell(
    'agent runs',
    `${s.agent_runs}`,
    s.model_calls ? `${s.model_calls} model calls · ${num((s.model_latency_ms || 0) / 1000, 1, ' s')} avg` : ''
  );

  const stints = q('stints');
  clear(stints);
  if ((s.stints || []).length > 1) {
    head(stints, ['stint', 'laps', ['clean', 'num'], ['best', 'num'], ['median', 'num'], ['σ', 'num']]);
    for (const st of s.stints) {
      stints.append(
        row([
          `${st.stint}`,
          `${st.from_lap}–${st.to_lap}`,
          { text: `${st.clean_laps}`, cls: 'num' },
          { text: lapTime(st.best_time), cls: 'num' },
          { text: lapTime(st.median_time), cls: 'num' },
          { text: num(st.stdev_time, 2), cls: 'num' },
        ])
      );
    }
  }
  const notes = q('summary-notes');
  clear(notes);
  for (const n of s.notes || []) notes.append(el('li', '', n));
}

// --------------------------------------------------------------------------
// replay
// --------------------------------------------------------------------------
let stateTimer = null;
let stateSeq = 0;

function seek(t, { fromPlay = false } = {}) {
  if (!isNum(t)) return;
  const prev = view.t;
  view.t = t;
  timeline.setCursor(t);
  const lap = lapAt(view.laps, t);
  setText(q('clock'), `${tlClock(t)}${lap ? ` · lap ${lap.lap}` : ''}`);

  const model = reduce(view.records, t);
  runsPanel.render(model);
  renderFlow(model);
  if (fromPlay && isNum(prev) && t > prev) pulseBetween(prev, t);
  renderLogs(t);
  clearTimeout(stateTimer);
  stateTimer = setTimeout(() => loadState(t), fromPlay ? 0 : 120);
  saveUrl();
}

function pulseBetween(t0, t1) {
  let n = 0;
  for (const rec of view.records) {
    const t = rec.session_time;
    if (!isNum(t) || t <= t0 || t > t1) continue;
    for (const edge of edgesFor(rec)) flow.pulse(edge);
    if (++n > 30) break; // a fast replay would flood the graph
  }
}

function renderFlow(model) {
  const on = view.hasAgents;
  const events = view.records.filter((r) => r.kind === 'race_event' && r.session_time <= view.t).length;
  flow.setNode('telemetry', { sub: 'recorded telemetry' });
  flow.setNode('engine', { sub: 'race-state engine' });
  flow.setNode('detectors', { sub: `${events} events so far` });
  flow.setNode('bus', { sub: on ? `${model.dispatch.events} dispatched` : `${events} published` });
  flow.setNode('orchestrator', {
    sub: on ? `${model.dispatch.routed} routed · ${model.dispatch.cooldown} cooldown` : 'agents were off',
    status: on ? 'idle' : 'off',
  });
  for (const agent of AGENTS) {
    const a = model.agents[agent];
    flow.setNode(agent, {
      sub: on
        ? a.status === 'idle'
          ? `${a.runs} runs${a.refused ? ` · ${a.refused} refused` : ''}`
          : `${a.status}${a.detail ? ` · ${a.detail}` : ''}`
        : 'not running',
      status: on ? a.status : 'off',
    });
  }
  const latency = meanLatency(model);
  flow.setNode('llm', {
    sub: `${model.llm.calls} calls${latency !== null ? ` · ${(latency / 1000).toFixed(1)} s avg` : ''}`,
    status: on ? (model.llm.inflight ? 'thinking' : 'idle') : 'off',
  });
  flow.setNode('tools', { sub: `${model.tools.calls} calls`, status: on ? 'idle' : 'off' });
  flow.setNode('validator', {
    sub: `${model.validator.checks} checks · ${model.validator.failed} failed`,
    status: on ? 'idle' : 'off',
  });
  flow.setNode('radio', { sub: `${model.radio.aired} aired`, status: on ? 'idle' : 'off' });
  const lap = lapAt(view.laps, view.t);
  flow.setNode('driver', { sub: lap ? `lap ${lap.lap}` : '' });
}

function renderLogs(t) {
  const radio = q('radio-log');
  clear(radio);
  const calls = radioUpTo(view.records, t);
  if (!calls.length) {
    radio.append(el('li', 'muted', view.hasAgents ? 'Nothing said yet.' : 'No agents ran in this run.'));
  }
  for (const rec of calls) {
    const d = rec.data || {};
    const li = el('li', `agent-${d.agent}`);
    li.append(el('span', 't', tlClock(rec.session_time)));
    li.append(el('strong', '', `${humanise(d.agent)}: `));
    // A call dropped at air time is listed, struck, with why; it was never said.
    const badge = airBadge(d);
    if (badge) li.append(el('em', '', `[${badge.text}] `));
    const text = el('span', d.refused ? 'refused' : '', d.spoken_text || d.detail_text || '');
    const dropped = badge && (badge.kind === 'expired' || badge.kind === 'superseded');
    if (dropped) text.style.textDecoration = 'line-through';
    li.append(text);
    li.title = dropped ? `Not aired: ${badge.reason}` : d.detail_text || '';
    li.onclick = () => seek(rec.session_time);
    radio.append(li);
  }
  const events = q('event-log');
  clear(events);
  for (const rec of eventsUpTo(view.records, t)) {
    const d = rec.data || {};
    const li = el('li', `sev-${d.severity || 'info'}`);
    li.append(el('span', 't', tlClock(rec.session_time)));
    li.append(el('span', '', `${humanise(d.event_type)}${d.lap != null ? ` · lap ${d.lap}` : ''}`));
    li.onclick = () => seek(rec.session_time);
    events.append(li);
  }
}

async function loadState(t) {
  const grid = q('state-grid');
  if (!view.runId) {
    clear(grid);
    grid.append(el('div', 'muted', 'No recorded race state.'));
    return;
  }
  const mine = ++stateSeq;
  let rec;
  try {
    rec = (
      await getJson(
        `/sessions/${view.sessionId}/pitwall-log/state?run=${encodeURIComponent(view.runId)}&t=${t}`
      )
    ).record;
  } catch (_) {
    return;
  }
  if (mine !== stateSeq) return; // a newer seek won
  const s = rec.data || {};
  const p = s.player || {};
  const f = s.fuel || {};
  const ty = s.tyres || {};
  const flags = s.flags || {};
  clear(grid);
  const cell = (k, v, sub) => {
    const c = el('div', 'state-cell');
    c.append(el('span', 'k', k), el('span', 'v', v));
    if (sub) c.append(el('span', 'sub', sub));
    grid.append(c);
  };
  cell('lap', isNum(p.lap) ? `${p.lap}` : NA);
  cell('position', isNum(p.position) && p.position > 0 ? `P${p.position}` : NA);
  cell('flag', flags.phase || NA);
  cell('speed', num(isNum(p.speed) ? p.speed * 3.6 : null, 0, ' km/h'));
  cell('gear', isNum(p.gear) ? `${p.gear}` : NA);
  cell('last lap', lapTime(p.last_lap_time));
  cell('fuel', num(f.level, 1, ' L'));
  cell('per lap', num(f.per_lap, 2, ' L'));
  cell('laps of fuel', num(f.laps_remaining, 1));
  const temps = ty.temps || {};
  cell(
    'tyre temps',
    ['LF', 'RF', 'LR', 'RR'].map((k) => (isNum(temps[k]) ? temps[k].toFixed(0) : '–')).join(' ') || NA,
    tempsAge(ty)
  );
  cell('stint', isNum(p.stint) ? `${p.stint} · ${p.laps_on_tyres ?? 0} laps` : NA);
  cell('pit road', p.on_pit_road == null ? NA : p.on_pit_road ? 'yes' : 'no');
  setText(q('state-sub'), `snapshot at ${tlClock(rec.session_time)}`);
}

// play
let lastFrame = null;
let lastSeek = 0;
function playLoop(now) {
  if (!view.playing) return;
  if (lastFrame !== null && view.range) {
    const speed = Number($('play-speed').value) || 1;
    const t = Math.min(view.range[1], view.t + ((now - lastFrame) / 1000) * speed);
    if (now - lastSeek > 100 || t >= view.range[1]) {
      seek(t, { fromPlay: true });
      lastSeek = now;
    } else {
      view.t = t;
    }
    if (t >= view.range[1]) setPlaying(false);
  }
  lastFrame = now;
  requestAnimationFrame(playLoop);
}

function setPlaying(on) {
  view.playing = on && !!view.range;
  setText($('play'), view.playing ? '❚❚' : '▶');
  if (view.playing) {
    if (view.t >= view.range[1]) view.t = view.range[0];
    lastFrame = null;
    requestAnimationFrame(playLoop);
  }
}

timeline.onSeek = (t) => {
  setPlaying(false);
  seek(t);
};
timeline.onSelect = (item) => {
  setPlaying(false);
  seek(item.t0);
  const rec = item.record || {};
  if (rec.kind === 'lap' && rec.data && isNum(rec.data.lap)) {
    view.main = rec.data.lap;
    setupLapPickers();
    loadLapAnalysis();
  }
};

// --------------------------------------------------------------------------
// laps, traces, map, findings
// --------------------------------------------------------------------------
function setupLapPickers() {
  const laps = view.laps.filter((l) => l.lap_time > 0);
  const defaults = defaultLaps(view.laps);
  if (!laps.some((l) => l.lap === view.main)) view.main = defaults.main;
  if (!laps.some((l) => l.lap === view.ref)) view.ref = defaults.ref;
  for (const [id, key] of [['main-lap', 'main'], ['ref-lap', 'ref']]) {
    const box = $(id);
    clear(box);
    for (const lap of laps) {
      const tags = [lap.is_in_lap && 'in', lap.is_out_lap && 'out', !lap.is_valid && 'invalid'].filter(Boolean);
      const option = el('option', '', `${lap.lap} · ${lapTime(lap.lap_time)}${tags.length ? ` (${tags.join(', ')})` : ''}`);
      option.value = String(lap.lap);
      box.append(option);
    }
    if (isNum(view[key])) box.value = String(view[key]);
  }
  renderLapTable();
}

function renderLapTable() {
  const table = q('lap-table');
  clear(table);
  const best = Math.min(...view.laps.filter(isClean).map((l) => l.lap_time));
  head(table, ['lap', ['time', 'num'], ['Δ best', 'num'], '']);
  for (const lap of view.laps) {
    if (!(lap.lap_time > 0)) continue;
    const tags = [lap.is_in_lap && 'in', lap.is_out_lap && 'out', !lap.is_valid && 'invalid'].filter(Boolean);
    const cls = ['clickable', lap.lap === view.main && 'selected', lap.lap === view.ref && 'ref']
      .filter(Boolean)
      .join(' ');
    const d = isFinite(best) && isClean(lap) ? lap.lap_time - best : null;
    const tr = row(
      [
        `${lap.lap}`,
        { text: lapTime(lap.lap_time), cls: 'num' },
        { text: d === 0 ? 'best' : isNum(d) ? signed(d, 3) : '', cls: `num ${d ? 'loss' : 'gain'}` },
        { text: tags.join(', '), cls: 'muted' },
      ],
      cls
    );
    tr.title = 'click: review this lap · shift-click: use as the reference';
    tr.onclick = (event) => {
      if (event.shiftKey) view.ref = lap.lap;
      else view.main = lap.lap;
      setupLapPickers();
      loadLapAnalysis();
    };
    table.append(tr);
  }
}

async function loadLapAnalysis() {
  const { sessionId, main, ref } = view;
  setText(q('main-label'), isNum(main) ? `${main}` : NA);
  setText(q('ref-label'), isNum(ref) ? `${ref}` : NA);
  if (!sessionId || !isNum(main) || !isNum(ref)) {
    setText(q('laps-sub'), 'no complete laps to analyse');
    return;
  }
  const mainLap = view.laps.find((l) => l.lap === main);
  const refLap = view.laps.find((l) => l.lap === ref);
  setText(
    q('laps-sub'),
    `lap ${main} ${lapTime(mainLap && mainLap.lap_time)} vs lap ${ref} ${lapTime(refLap && refLap.lap_time)}`
  );
  saveUrl();
  const base = `session_id=${encodeURIComponent(sessionId)}&main_lap=${main}&ref_lap=${ref}`;
  const [findings, delta, map, ...channels] = await Promise.all([
    getJson(`/coaching/lap-findings?${base}`).catch((e) => ({ error: e.message })),
    getJson(`/coaching/delta?${base}`).catch(() => null),
    getJson(`/sessions/${sessionId}/trackmap?lap=${ref}&max_points=1500`).catch(() => null),
    ...TRACE_CHANNELS.map(([name]) =>
      getJson(`/sessions/${sessionId}/compare?name=${name}&laps=${main},${ref}&grid=1000`).catch(() => null)
    ),
  ]);
  if (main !== view.main || ref !== view.ref) return; // the user moved on

  view.findings = findings && !findings.error ? findings : null;
  view.lapLength = (view.findings && view.findings.lap_length_m) || (delta && delta.lap_length_m) || null;
  const series = [];
  let x = null;
  const missing = [];
  TRACE_CHANNELS.forEach(([name, label, unit, scale, digits], i) => {
    const c = channels[i];
    if (!c || !c.laps || !c.laps[String(main)]) {
      missing.push(name);
      return;
    }
    x = x || toMetres(c.x_values, view.lapLength);
    const conv = (arr) => (arr || []).map((v) => (v == null ? null : v * scale));
    series.push({ id: name, label, unit, digits, main: conv(c.laps[String(main)]), ref: conv(c.laps[String(ref)]) });
  });
  if (x && view.lapLength) {
    traces.setData({
      x,
      series,
      lapLength: view.lapLength,
      delta: delta ? { x: delta.distance_m, y: delta.delta_s } : null,
    });
  }
  traces.highlight(null);
  view.mapPoints = (map && map.points) || [];
  trackMap.setPath(view.mapPoints);
  drawMarkers();
  renderFindings(findings, missing);
}

function drawMarkers() {
  if (!view.mapPoints.length) return;
  trackMap.setMarkers(
    trackEvents(view.records).map((e) => ({ point: pointAtPct(view.mapPoints, e.pct), severity: e.severity }))
  );
}

function hoverAt(metres) {
  if (!isNum(metres) || !view.lapLength) {
    trackMap.setDot(null);
    return;
  }
  trackMap.setDot(pointAtPct(view.mapPoints, metres / view.lapLength));
}

function renderFindings(f, missing) {
  const chief = q('chief');
  const corners = q('corners');
  const sectors = q('sectors');
  const kpis = q('kpis');
  const notes = q('findings-notes');
  [chief, corners, sectors, kpis, notes].forEach(clear);
  const best = view.board && view.board.result ? view.board.result.best_lap : null;
  const [title, meta] = cornerHead(f && !f.error ? f : null, best);
  setText(q('corner-title'), title);
  setText(q('corner-meta'), meta);
  for (const name of missing || []) notes.append(el('li', '', `${name} is not in this session's telemetry.`));
  if (!f || f.error) {
    renderCorners(corners, [], () => {});
    chief.append(el('div', 'muted', `No findings for this pair: ${(f && f.error) || 'unavailable'}`));
    return;
  }
  const c = f.chief || {};
  const stat = (label, value, cls) => {
    const d = el('div');
    d.append(el('div', 'k', label), el('div', `big ${cls || ''}`, value));
    chief.append(d);
  };
  stat('lap delta', isNum(c.net_lap) ? `${signed(c.net_lap, 3)} s` : NA, c.net_lap > 0 ? 'loss' : 'gain');
  stat('lost in corners', isNum(c.lost) ? `${num(c.lost, 2)} s` : NA, 'loss');
  stat('corners losing', `${c.losing_n ?? NA} of ${c.total ?? NA}`);
  stat('clean-lap spread', isNum(c.time_spread) ? `${num(c.time_spread, 2)} s` : NA);
  if ((c.top3 || []).length) {
    const d = el('div');
    d.append(el('div', 'k', 'where the time is'));
    for (const t of c.top3) {
      const corner = (f.corners || []).find((x) => x.label === t.label) || t;
      d.append(el('div', '', `${cornerTitle(corner)}: ${num(t.gain, 2)} s · ${t.why}`));
    }
    chief.append(d);
  }

  renderCorners(corners, cornerRows(f), (r, tr) => highlightCorner(r.corner, tr));

  head(sectors, ['', ['lap', 'num'], ['ref', 'num'], ['Δ', 'num']]);
  for (const s of f.sectors || []) {
    sectors.append(
      row([
        s.name,
        { text: num(s.main, 3), cls: 'num' },
        { text: num(s.ref, 3), cls: 'num' },
        { text: signed(s.delta, 3), cls: `num ${s.delta > 0 ? 'loss' : 'gain'}` },
      ])
    );
  }

  const m = (f.kpis && f.kpis.main) || {};
  const r = (f.kpis && f.kpis.ref) || {};
  head(kpis, ['', ['lap', 'num'], ['ref', 'num']]);
  for (const [key, label, digits, unit] of [
    ['trail_brake_pct', 'trail braking', 0, ' %'],
    ['avg_throttle_pct', 'average throttle', 0, ' %'],
    ['throttle_smoothness', 'throttle smoothness', 0, ''],
    ['steer_corrections', 'steering corrections', 0, ''],
    ['coasting_pct', 'coasting', 1, ' %'],
  ]) {
    kpis.append(row([label, { text: num(m[key], digits, unit), cls: 'num' }, { text: num(r[key], digits, unit), cls: 'num' }]));
  }
  for (const n of f.notes || []) notes.append(el('li', '', n));
}

function highlightCorner(corner, tr) {
  q('corners').querySelectorAll('tr.selected').forEach((r) => r.classList.remove('selected'));
  if (tr) tr.classList.add('selected');
  traces.highlight(cornerSpan(corner));
  if (view.lapLength && isNum(corner.distance)) {
    trackMap.setDot(pointAtPct(view.mapPoints, corner.distance / view.lapLength));
  }
  $('more-laps').open = true;
  drawCanvases();
}

// --------------------------------------------------------------------------
// after the race
// --------------------------------------------------------------------------
async function loadSheet() {
  const { sessionId, runId } = view;
  const run = runId ? `?run=${encodeURIComponent(runId)}` : '';
  try {
    const data = await getJson(`/sessions/${sessionId}/race-sheet${run}`);
    if (view.sessionId === sessionId && view.runId === runId) view.data = data;
  } catch (error) {
    if (view.sessionId !== sessionId || view.runId !== runId) return;
    view.data = {};
    notice(`The race sheet is not available: ${error.message}`);
  }
}

/** The board knows one thing the sheet does not: what already went well. */
let boardSeq = 0;
async function loadBoard() {
  const mine = ++boardSeq;
  view.board = null;
  if (view.runId) {
    try {
      const board = await getJson(
        `/sessions/${view.sessionId}/debrief/board?run=${encodeURIComponent(view.runId)}`
      );
      if (mine === boardSeq) view.board = board;
    } catch (_) {
      /* the page stands without it */
    }
  }
  if (mine !== boardSeq) return;
  renderAfter();
  // It also names the pair of laps to compare first, unless the URL chose one.
  if (view.board && !params.has('main') && isNum(view.board.compare_lap) && isNum(view.board.reference_lap)) {
    view.main = view.board.compare_lap;
    view.ref = view.board.reference_lap;
    setupLapPickers();
  }
  loadLapAnalysis();
}

/** The calls of a run with agents; a run without them has nothing to grade. */
const calls = () => (view.hasAgents ? view.calls : []);

const story = new RowStory({ onCall: (id) => go({ screen: 'loop', call: id }) });
const sheetView = new RaceSheet($('sheet'), {
  onRow: (id, lap) => {
    view.cell = lap ? { row: id, lap } : null;
    renderStory();
  },
  onLap: (lap) => openLap(lap),
});
sheetView.attach(story, $('story'));
const lookButton = button('', 'btn', () => {
  const row = sheetView.row();
  if (row) openCorner(row.id, view.cell?.lap);
});
story.foot.append(lookButton);

function renderAfter() {
  const [track, race] = recorded(view.data);
  setText(q('track'), track);
  setText(q('race'), race);
  const known = view.sessions.length > 0;
  $('another').textContent = known ? 'Another race' : 'Import a race';
  $('another').hidden = !!STATIC && view.sessions.length < 2 && view.runs.length < 2;
  const ready = Boolean(view.data?.segments);
  q('parts').hidden = !ready;
  if (!ready) {
    setText(q('title'), known ? (view.data ? 'This race cannot be shown' : 'Reading the race') : 'No race to look at yet');
    setText(q('facts'), known ? '' : 'Import an iRacing telemetry file (.ibt), or drive a race with RTV running, '
      + 'and this page shows where the time went and what to work on.');
    return;
  }
  const [title, facts] = headline(view.data, view.summary);
  setText(q('title'), title);
  setText(q('facts'), facts);
  renderWhere(q('where'), where(view.data));
  const cards = workOn(view.data, view.calls);
  const keep = (view.board?.focus || []).find((f) => f.kind === 'keep_doing');
  renderWork(q('work'), cards, keep, (id) => openCorner(id));
  renderHelped(q('helped'), helped(view.data, calls()));
  const first = !sheetView.sheet || sheetView.of !== `${view.sessionId} ${view.runId}`;
  sheetView.setSheet(buildSheet(view.data, view.calls));
  if (first) {
    sheetView.of = `${view.sessionId} ${view.runId}`;
    if (cards.length) sheetView.select(cards[0].id); // open on what cost most
  }
  renderStory();
}

function renderStory() {
  const row = sheetView.row();
  let laps = row ? rounds(view.data, view.calls, row.id) : [];
  if (!view.runId) laps = laps.map((r) => ({ ...r, silent: '' })); // nobody was listening
  story.setStory(row, laps);
  const corner = row && ['corner', 'run'].includes(row.kind);
  lookButton.hidden = !corner;
  if (corner) {
    const lap = view.cell?.lap || lapToOpen(view.data, view.calls, row.id);
    lookButton.textContent = lap ? `Look at lap ${lap} there` : 'Look at it there';
  }
}

function openCorner(segment, lap = null) {
  go({ screen: 'corner', segment, lap: lap ?? lapToOpen(view.data, view.calls, segment) });
}

/** One lap against the best, on the detail screen. */
function openLap(lap) {
  view.main = lap;
  setupLapPickers();
  loadLapAnalysis();
  go({ screen: 'detail', section: 'traces' });
}

function raceMenu() {
  const out = view.sessions.map((s) => ({
    text: raceLabel(s),
    checked: s.session_id === view.sessionId,
    run: () => selectSession(s.session_id),
  }));
  if (view.runs.length > 1) {
    out.push(null, { head: 'Runs of the pit wall over this race' });
    for (const run of [...view.runs].reverse()) {
      const n = (run.counts || {}).radio || 0;
      const when = isNum(run.started_wall_ms)
        ? new Date(run.started_wall_ms).toLocaleString([], { dateStyle: 'medium', timeStyle: 'short' })
        : 'Unknown time';
      out.push({
        text: `${when}, ${run.has_agents ? `${n} radio messages` : 'without the AI voices'}`,
        checked: run.run_id === view.runId,
        run: async () => {
          view.runId = run.run_id;
          await loadRun();
          saveUrl();
        },
      });
    }
  }
  if (STATIC) return out;
  if (out.length) out.push(null);
  out.push({ text: 'Import a race (.ibt)', run: () => $('ibt-file').click() });
  if (view.sessionId) out.push({ text: 'Run the pit wall over this race again', run: () => analyse() });
  return out;
}

// --------------------------------------------------------------------------
// the screens
// --------------------------------------------------------------------------
/** What a call or a corner is shown from (views/screens.js). */
const source = () => ({
  sessionId: view.sessionId,
  runId: view.runId || null,
  sheet: view.data,
  calls: view.calls,
  lap: null,
  records: view.records,
});

function goBack() {
  if (window.history.state?.inside) window.history.back();
  else go({ screen: 'after' }); // opened from a link: there is nothing to go back to
}
const back = () => button('Back', 'btn', goBack);

const loopScreen = new LoopScreen($('screen-loop'), {
  getJson,
  tools: (call) => [
    button('Every technical detail', 'btn plain', () => {
      view.topic = 'all';
      view.openCall = call.id;
      renderPitwall();
      go({ screen: 'calls' });
      findStrip(call.id);
    }),
    back(),
  ],
});
const cornerScreen = new CornerScreen($('screen-corner'), {
  getJson,
  tools: () => {
    const other = button('Another corner', 'btn');
    const holder = document.createDocumentFragment();
    holder.append(other);
    wireMenu(other, () => (view.data?.segments || []).map((s) => ({
      text: segmentName(s),
      checked: s.id === view.segment,
      run: () => replaceCorner(s.id, null),
    })));
    return [holder, back()];
  },
  onLap: (segment, lap) => replaceCorner(segment, lap),
});

/** Another lap or corner takes the place of this one, so Back still leaves the screen. */
function replaceCorner(segment, lap) {
  view.segment = segment;
  view.lap = lap ?? lapToOpen(view.data, view.calls, segment);
  window.history.replaceState(window.history.state, '', address());
  cornerScreen.show(source(), view.segment, view.lap);
}

/** Open a screen; the browser's own Back closes it again. */
function go(to) {
  clearTimeout(urlTimer);
  window.history.replaceState(window.history.state, '', address());
  Object.assign(view, { segment: null, lap: null, call: null, section: null }, to);
  window.history.pushState({ inside: true }, '', address());
  showScreen();
  window.scrollTo(0, 0);
}

function renderPitwall() {
  renderFunnel(q('funnel'), funnelCards(view.calls));
  renderLanes(q('lanes'), view.calls, view.topic, (id) => openCallStrip(id));
  renderTopics(q('topics'), q('rules'), view.calls, view.topic, (topic) => {
    view.topic = topic;
    view.openCall = null;
    renderPitwall();
    saveUrl();
  });
  renderStrips(
    q('strips'),
    filterCalls(view.calls, view.topic),
    view.openCall,
    (id) => {
      view.openCall = view.openCall === id ? null : id;
      renderPitwall();
    },
    (id) => go({ screen: 'loop', call: id })
  );
}

function openCallStrip(id) {
  const shown = filterCalls(view.calls, view.topic);
  if (!shown.some((c) => c.id === id)) view.topic = 'all';
  view.openCall = id;
  renderPitwall();
  saveUrl();
  findStrip(id);
}

function findStrip(id) {
  const node = q('strips').querySelector(`[data-call="${CSS.escape(id)}"]`);
  if (node) {
    node.scrollIntoView({ block: 'center' });
    node.classList.add('flash');
    setTimeout(() => node.classList.remove('flash'), 1200);
  }
}

/** Show the screen `view` names; one that cannot be shown gives way to the first. */
function showScreen() {
  const call = view.call && view.calls.find((c) => c.id === view.call);
  if (view.data && ((view.screen === 'loop' && !call)
    || (view.screen === 'corner' && !view.data.segments?.some((s) => s.id === view.segment)))) {
    view.screen = 'after';
  }
  for (const name of SCREENS) $(`screen-${name}`).hidden = name !== view.screen;
  if (view.screen === 'after') $('tab-after').setAttribute('aria-current', 'page');
  else $('tab-after').removeAttribute('aria-current');
  if (!view.data) return;
  if (view.screen === 'loop') loopScreen.show(call, source());
  if (view.screen === 'corner') cornerScreen.show(source(), view.segment, view.lap);
  if (view.screen === 'detail') {
    const fold = $(SECTIONS[view.section] || SECTIONS.traces);
    fold.open = true;
    drawCanvases();
    if (view.section && fold !== $('more-laps')) fold.scrollIntoView({ block: 'start' });
  }
}

/** The canvases measure themselves, so they are drawn again once they are on screen. */
function drawCanvases() {
  traces.draw();
  trackMap.draw();
  timeline.invalidate();
}

function setDrawer(open) {
  $('drawer').hidden = !open;
  $('diagnostics').setAttribute('aria-expanded', String(open));
}

// --------------------------------------------------------------------------
// audit
// --------------------------------------------------------------------------
function renderAuditFilters() {
  const box = $('audit-agent');
  const keep = box.value;
  clear(box);
  box.append(el('option', '', 'all agents'));
  box.firstChild.value = '';
  for (const agent of [...new Set(view.audit.map((r) => r.agent).filter(Boolean))]) {
    const option = el('option', '', humanise(agent));
    option.value = agent;
    box.append(option);
  }
  box.value = keep;
}

function renderAudit() {
  const table = q('audit');
  clear(table);
  const rows = filterAudit(view.audit, {
    agent: $('audit-agent').value,
    outcome: $('audit-outcome').value,
    sort: $('audit-sort').value,
  });
  setText(
    q('audit-sub'),
    view.audit.length ? `${rows.length} of ${view.audit.length} agent runs` : 'no agent ran in this run'
  );
  if (!view.audit.length) {
    table.append(
      row([
        {
          text: 'Agents only run when the pitwall agent layer is on (RTV_PITWALL_AGENTS with a Kimi Code key). This run recorded the race engine only.',
          cls: 'muted',
        },
      ])
    );
    return;
  }
  head(table, ['time', 'agent', 'woken by', 'model', ['calls', 'num'], 'tools', 'validator', 'outcome', ['took', 'num'], 'said']);
  for (const r of rows) {
    const validator = !r.validations
      ? '–'
      : r.unsupported.length
        ? `unsupported ${r.unsupported.join(', ')}${r.repaired ? ' (repaired)' : ''}`
        : 'grounded';
    const tr = row(
      [
        tlClock(r.t),
        { text: humanise(r.agent), cls: 'agent' },
        r.eventKey || '',
        { text: r.model || '', cls: 'muted' },
        { text: `${r.llmCalls}${r.llmErrors ? ` (${r.llmErrors} failed)` : ''}`, cls: 'num' },
        r.tools.join(', '),
        { text: validator, cls: r.unsupported.length ? 'loss' : '' },
        { text: r.outcome || 'unfinished', cls: `outcome-${r.outcome || 'running'}` },
        { text: isNum(r.latencyMs) ? `${(r.latencyMs / 1000).toFixed(1)} s` : '', cls: 'num' },
        { text: r.spoken || '', cls: 'said' },
      ],
      `clickable agent-${r.agent}`
    );
    tr.title = r.contextFrom.length ? `heard on the radio first: ${r.contextFrom.join(', ')}` : '';
    tr.onclick = () => {
      seek(r.t);
      setDrawer(false);
      go({ screen: 'detail', section: 'replay' });
    };
    table.append(tr);
  }
}

// --------------------------------------------------------------------------
// recording a run, importing a file
// --------------------------------------------------------------------------
async function analyse() {
  let status = null;
  try {
    status = await getJson('/pitwall/status');
  } catch (_) {
    /* 503: the agent layer is not mounted, so this replay is free */
  }
  if (status && status.available && status.enabled !== false) {
    const go = window.confirm(
      'The AI voices are switched on, so running the pit wall again asks Kimi and uses your quota. Continue?'
    );
    if (!go) return;
  }
  try {
    const response = await fetch(`${API}/replay/start`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ session_id: view.sessionId, speed: status && status.available ? 1 : 0 }),
    });
    if (!response.ok) {
      const body = await response.json().catch(() => ({}));
      notice(`The pit wall did not start: ${body.detail || response.status}`);
      return;
    }
  } catch (_) {
    notice('The server cannot be reached.');
    return;
  }
  notice('');
  for (;;) {
    await new Promise((resolve) => setTimeout(resolve, 700));
    let replay;
    try {
      replay = await getJson('/replay/status');
    } catch (_) {
      break;
    }
    setText(
      $('session-status'),
      replay.total
        ? `Running the pit wall over the race: ${Math.round((replay.frames / replay.total) * 100)}% done`
        : 'Running the pit wall over the race'
    );
    if (!replay.running) break;
  }
  await new Promise((resolve) => setTimeout(resolve, 400)); // the run closes on the replay thread
  view.runId = '';
  await loadRuns();
  await loadRun();
}

async function importFile(file) {
  if (!file) return;
  setText($('session-status'), `Uploading ${file.name}`);
  let job;
  try {
    const response = await fetch(`${API}/import/upload?filename=${encodeURIComponent(file.name)}`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/octet-stream' },
      body: file,
    });
    job = await response.json();
    if (!response.ok) throw new Error(job.detail || response.status);
  } catch (error) {
    setText($('session-status'), '');
    notice(`The file was not uploaded: ${error.message}`);
    return;
  }
  for (;;) {
    await new Promise((resolve) => setTimeout(resolve, 800));
    let s;
    try {
      s = await getJson(`/import/${job.job_id}`);
    } catch (_) {
      break;
    }
    setText($('session-status'), `Importing ${file.name}: ${Math.round((s.progress || 0) * 100)}% done`);
    if (s.status === 'error') {
      setText($('session-status'), '');
      notice(`The file was not imported: ${s.error}`);
      return;
    }
    if (s.status === 'complete') {
      await loadSessions(s.session_id);
      return;
    }
  }
}

// --------------------------------------------------------------------------
// boot
// --------------------------------------------------------------------------
$('main-lap').onchange = (e) => {
  view.main = Number(e.target.value);
  setupLapPickers();
  loadLapAnalysis();
};
$('ref-lap').onchange = (e) => {
  view.ref = Number(e.target.value);
  setupLapPickers();
  loadLapAnalysis();
};
$('play').onclick = () => setPlaying(!view.playing);
$('ibt-file').onchange = (e) => {
  importFile(e.target.files && e.target.files[0]);
  e.target.value = '';
};
if (STATIC) {
  // A published export: no server to record a run, import a file or serve the
  // other pages, so those controls go and the page says what it is showing.
  document.body.classList.add('static'); // review.css hides [data-server-only]
  q('about-export').hidden = false;
}
for (const id of ['audit-agent', 'audit-outcome', 'audit-sort']) $(id).onchange = () => renderAudit();
wireMenu($('another'), raceMenu);
wireNight($('night'), () => {
  drawCanvases();
  saveUrl();
});
$('tab-after').addEventListener('click', (event) => {
  event.preventDefault();
  if (view.screen !== 'after') go({ screen: 'after' });
});
for (const b of document.querySelectorAll('[data-back]')) b.addEventListener('click', goBack);
for (const [text, to] of [
  ['Compare two laps', { screen: 'detail', section: 'traces' }],
  ['Replay it with the radio', { screen: 'detail', section: 'replay' }],
  ['Race summary and stints', { screen: 'detail', section: 'summary' }],
  ['Every call the pit wall made', { screen: 'calls' }],
]) {
  q('links').append(button(text, 'more-link', () => go(to)));
}
window.addEventListener('popstate', () => {
  Object.assign(view, screenOf(new URLSearchParams(window.location.search)));
  showScreen();
});
for (const fold of document.querySelectorAll('.more > details')) {
  fold.addEventListener('toggle', () => { if (fold.open) drawCanvases(); });
}
$('diagnostics').onclick = () => setDrawer($('drawer').hidden);
$('drawer-close').onclick = () => setDrawer(false);
document.addEventListener('keydown', (event) => {
  if (event.key === 'Escape') setDrawer(false);
});
showScreen();

loadSessions();

window.RTV_REVIEW = { view, timeline, flow, traces, trackMap };
