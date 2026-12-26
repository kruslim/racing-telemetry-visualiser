/**
 * The live page: one instruction and the race sheet (shared/board-model.js and
 * sheet-model.js over the snapshot, the calls and `/sessions/{id}/race-sheet`), with
 * "How this call was made" and one corner opening from it (views/screens.js), and the
 * engineering panels in the Diagnostics drawer.
 *
 * Architecture, such as it is:
 *
 *   /ws/pitwall ─┬─ state    ─► coalesced to <=10 Hz ─► status / strategy / tower
 *                ├─ radio    ─► radio panel + RadioAudioManager (stage 4)
 *                ├─ event    ─► ticker (+ tower warnings, + fuel history) + timeline
 *                └─ activity ─► shared/activity-model.js ─► flow graph, runs, timeline
 *   /ws/live ────── raw channels ─► telemetry strip
 *
 * Every packet on the flow graph is one record the backend emitted while doing
 * that piece of work (rtv.pitwall.activity); nothing animates on a timer.
 *
 * Everything that decides *what a number means* lives in `pitwall/view-model.js`
 * and is tested without a browser; everything that decides *what it looks like*
 * lives in `pitwall/*-panel.js`; this file is the wiring and nothing else. The
 * split is the same one `audio-manager.js` / `speech.js` made in stage 4, for the
 * same reason.
 *
 * No storage APIs anywhere: colours, volume and mutes live in the URL, so a link is
 * shareable and a mute you cannot see cannot exist.
 */

import { RadioAudioManager } from './audio-manager.js';
import { PushToTalk, RadioSpeaker } from './speech.js';
import { DEFAULT_VOICES } from './radio-voices.js';

import { humanise } from './pitwall/format.js';
import {
  FuelHistory,
  GapTrendTracker,
  TowerWarnings,
  eventLine,
  recommendationView,
  statusView,
  strategyView,
  towerView,
} from './pitwall/view-model.js';
import { StatusPanel } from './pitwall/status-panel.js';
import { StrategyPanel } from './pitwall/strategy-panel.js';
import { TowerPanel } from './pitwall/tower-panel.js';
import { RadioPanel } from './pitwall/radio-panel.js';
import { TickerPanel } from './pitwall/ticker-panel.js';
import { clear, el, setText } from './pitwall/dom.js';
import { AGENTS, apply, createModel, edgesFor, meanLatency } from './shared/activity-model.js';
import { FlowGraph } from './shared/flow-graph.js';
import { Timeline } from './shared/timeline.js';
import { RunsPanel } from './live/runs-panel.js';
import { TelemetryStrip } from './live/telemetry-strip.js';
import { OnboardPanel } from './live/onboard-panel.js';
import { raceLabel } from './shared/after-model.js';
import { board, cars, facts, offNote } from './shared/board-model.js';
import { build as buildCalls, mergeLive } from './shared/call-model.js';
import { FUEL, build as buildSheet, rounds, topics } from './shared/sheet-model.js';
import { currentLap, header } from './shared/shell-model.js';
import { renderBoard, renderFacts } from './views/board.js';
import { button, wireMenu, wireNight } from './views/page.js';
import { RaceSheet, RowStory } from './views/race-sheet.js';
import { CornerScreen, LoopScreen } from './views/screens.js';

const API = '/api/v1';
/** The screen is redrawn at most this often, whatever the socket does. */
const RENDER_MS = 100;
const POLL_MS = 5000;

const $ = (id) => document.getElementById(id);

// --------------------------------------------------------------------------
// URL-backed settings (the house rule: never storage)
// --------------------------------------------------------------------------
const params = new URLSearchParams(window.location.search);
const settings = {
  volume: clamp01(params.has('volume') ? Number(params.get('volume')) : 0.9),
  master: params.get('master') !== '0',
  muted: new Set((params.get('muted') || '').split(',').filter(Boolean)),
};

function saveSettings() {
  const next = new URLSearchParams(window.location.search);
  next.set('volume', String(Math.round(settings.volume * 100) / 100));
  next.set('master', settings.master ? '1' : '0');
  if (settings.muted.size) next.set('muted', [...settings.muted].join(','));
  else next.delete('muted');
  window.history.replaceState(window.history.state, '', `${window.location.pathname}?${next}`);
}

// --------------------------------------------------------------------------
// audio (stage 4, unchanged -- this app is a second host for the same manager)
// --------------------------------------------------------------------------
let voices = DEFAULT_VOICES;

// The panels are built *before* the audio manager: applying the URL's mutes
// below fires the manager's onChange, and that callback paints the radio panel.
const statusPanel = new StatusPanel($('status-strip'));
const strategyPanel = new StrategyPanel($('panel-strategy'));
const towerPanel = new TowerPanel($('panel-tower'), { onToggle: () => renderNow() });
const radioPanel = new RadioPanel($('panel-radio'), { labels: agentLabel });
const tickerPanel = new TickerPanel($('panel-ticker'));
const runsPanel = new RunsPanel($('panel-runs'), { labels: agentLabel });
const onboardPanel = new OnboardPanel($('panel-onboard'), { onNotice: (text) => notice(text) });
const flow = new FlowGraph(document.querySelector('[data-role="flow"]'));
const timeline = new Timeline(document.querySelector('[data-role="timeline"]'), {
  lanes: [
    { id: 'events', label: 'race events' },
    ...AGENTS.map((agent) => ({ id: agent, label: agentLabel(agent) })),
    { id: 'radio', label: 'radio aired' },
  ],
  windowS: 120,
});
const telemetry = new TelemetryStrip($('panel-telemetry'), {
  onFrames: (rate) => {
    app.framesPerS = rate;
  },
});

const speaker = new RadioSpeaker({
  voices,
  onEnd: (id) => manager.finished(id),
  onNotice: (text) => notice(text),
});

const trends = new GapTrendTracker();
const warnings = new TowerWarnings();
const fuelHistory = new FuelHistory();

/** The three live feeds the call strips are built from (mergeLive), and how many to keep. */
const FEED_LIMIT = { activity: 4000, events: 500, radio: 500 };
const CALLS_MS = 500;
/** A finished lap reaches the store a moment after the line, so the sheet is asked for again. */
const SHEET_WAITS_MS = [1000, 2000, 4000, 8000];
/** Events that change the fuel row between two laps. */
const SHEET_EVENTS = ['plan_revised', 'pit_entry', 'pit_exit', 'session_checkered'];
/** Replay speeds; 0 is as fast as it goes. */
const SPEEDS = [[1, '1x'], [2, '2x'], [4, '4x'], [8, '8x'], [0, 'Fastest']];

const app = {
  feeds: { activity: [], events: [], radio: [] },
  calls: [],
  callsDirty: false,
  callsAt: 0,
  state: null,
  sheetData: null, // GET /sessions/{id}/race-sheet
  sheetFor: null, // {session, lap} it was last asked for
  speakingId: null,
  screen: 'race',
  primed: false, // the browser lets this page make a sound
  speed: 2,
  startOpen: false,
  unheard: '',
  pickedLap: undefined, // the lap on which the driver chose a row
  cell: null, // {row, lap} last chosen on the sheet
  topic: '',
  dirty: false,
  socket: null,
  socketOpen: false,
  socketDetail: 'connecting',
  health: null,
  status: null,
  replay: null,
  recommendation: null,
  activity: createModel(),
  lastTick: null,
  lastPulse: 0,
  framesPerS: null,
  eventsSeen: 0,
};

const manager = new RadioAudioManager({
  speaker,
  volume: settings.volume,
  onChange: (snapshot) => {
    radioPanel.setSpeaking(snapshot);
    app.speakingId = snapshot.speaking?.message_id ?? null;
    app.dirty = true;
  },
});
manager.setMasterMuted(!settings.master);
settings.muted.forEach((agent) => manager.setAgentMuted(agent, true));
setInterval(() => manager.tick(), 500);

// --------------------------------------------------------------------------
// the socket
// --------------------------------------------------------------------------
let reconnectDelay = 500;

function connect() {
  const scheme = window.location.protocol === 'https:' ? 'wss' : 'ws';
  app.socket = new WebSocket(`${scheme}://${window.location.host}/ws/pitwall`);

  app.socket.onopen = () => {
    reconnectDelay = 500;
    app.socketOpen = true;
    app.socketDetail = 'subscribed';
    // 10 Hz is the render ceiling too; asking for more would only cost bandwidth
    // to produce frames this app would coalesce away.
    app.socket.send(JSON.stringify({ op: 'subscribe', rate_hz: 10 }));
    renderNow();
  };
  app.socket.onclose = () => {
    if (app.state) $('connection').hidden = false;
    app.socketOpen = false;
    app.socketDetail = 'reconnecting';
    renderNow();
    setTimeout(connect, reconnectDelay);
    reconnectDelay = Math.min(reconnectDelay * 2, 8000);
  };
  app.socket.onerror = () => {
    app.socketOpen = false;
    app.socketDetail = 'socket error';
  };
  app.socket.onmessage = (raw) => {
    let frame;
    try {
      frame = JSON.parse(raw.data);
    } catch (_) {
      return;
    }
    if (frame.type === 'state') onState(frame.state);
    else if (frame.type === 'radio') onRadio(frame.message);
    else if (frame.type === 'event') onEvent(frame.event);
    else if (frame.type === 'activity') onActivity(frame.activity);
  };
}

function onState(state) {
  // Frames moved through the engine since the last snapshot: one packet per
  // snapshot that actually advanced, never more than four a second.
  const now = performance.now();
  if (state && state.tick !== app.lastTick && now - app.lastPulse > 250) {
    if (app.lastTick !== null) {
      flow.pulse({ from: 'telemetry', to: 'engine' });
      flow.pulse({ from: 'engine', to: 'detectors', delay: true });
    }
    app.lastPulse = now;
  }
  if (state) app.lastTick = state.tick;
  $('connection').hidden = true;
  if (state && Number.isFinite(state.session_time)) timeline.setNow(state.session_time);
  app.state = state;
  trends.update(state);
  warnings.clock(state && state.session_time);
  fuelHistory.update(state);
  app.dirty = true; // painted by the render tick, never straight from the socket
}

function feed(name, item) {
  const list = app.feeds[name];
  list.push(item);
  if (list.length > FEED_LIMIT[name]) list.splice(0, list.length - FEED_LIMIT[name]);
  app.callsDirty = true;
  app.dirty = true;
}

function onRadio(message) {
  feed('radio', message);
  // Dropped before airing (no longer true, or superseded on its decision): never said.
  if (message.expired || message.superseded) return;
  const result = manager.push(message);
  radioPanel.push(message, result);
  if (message.agent === 'strategist' && !message.refused) {
    app.recommendation = recommendationView(message);
    strategyPanel.renderRecommendation(app.recommendation);
  }
}

function onEvent(event) {
  feed('events', event);
  warnings.observe(event);
  tickerPanel.push(eventLine(event));
  flow.pulse({ from: 'detectors', to: 'bus' });
  app.eventsSeen += 1;
  if (SHEET_EVENTS.includes(event.event_type) && app.sheetFor) askSheet(SHEET_WAITS_MS[0]);
  timeline.addItem('events', {
    t0: event.session_time,
    label: `${event.key || event.event_type} · lap ${event.lap ?? '—'}`,
    cls: `sev-${event.severity || 'info'}`,
    record: event,
  });
  app.dirty = true;
}

function onActivity(record) {
  feed('activity', record);
  apply(app.activity, record);
  for (const edge of edgesFor(record)) flow.pulse(edge);
  placeOnTimeline(record);
  app.activityDirty = true;
}

function placeOnTimeline(record) {
  if (record.kind === 'run_start' && AGENTS.includes(record.agent)) {
    timeline.addItem(record.agent, {
      t0: record.session_time,
      label: `${agentLabel(record.agent)} woken by ${record.event_key}`,
      cls: `agent-${record.agent}`,
      record,
    });
  } else if (record.kind === 'radio_aired') {
    timeline.addItem('radio', {
      t0: record.session_time,
      label: `${agentLabel(record.agent)} on air (${record.data && record.data.priority})`,
      cls: `agent-${record.agent}`,
      record,
    });
  }
}

// --------------------------------------------------------------------------
// rendering
// --------------------------------------------------------------------------
function renderNow() {
  app.dirty = true;
  render();
}

function render() {
  if (!app.dirty) return;
  app.dirty = false;
  const state = app.state || {};
  const ctx = {
    socket: app.socketOpen,
    socketDetail: app.socketDetail,
    replay: app.replay,
    pitwallStatus: app.status,
  };
  statusPanel.render(statusView(state, ctx));
  strategyPanel.render(strategyView(state), fuelHistory.points());
  towerPanel.render(
    towerView(state, { expanded: towerPanel.expanded, trends, warnings })
  );
  renderFlow(state);
  const replay = app.replay || {};
  onboardPanel.follow(state.session_time, !!replay.running, replay.speed);
  renderRaceScreen(state);
}

/** The Race screen. The calls and the sheet are rebuilt at most twice a second. */
function renderRaceScreen(state) {
  const now = performance.now();
  if (app.callsDirty && now - app.callsAt > CALLS_MS) {
    app.calls = buildCalls(mergeLive(app.feeds.activity, app.feeds.events, app.feeds.radio));
    app.callsDirty = false;
    app.callsAt = now;
    app.sheet = null;
  } else if (app.callsDirty) {
    app.dirty = true; // come back on the next tick for the rebuild
  }
  followSheet(state);
  app.sheet ??= buildSheet(app.sheetData, app.calls, currentLap(state));
  $('panel-tower').hidden = !(state.capabilities && state.capabilities.standings);
  const [track, race] = header(state, app.sheetData);
  setText(document.querySelector('[data-role="track"]'), track);
  setText(document.querySelector('[data-role="race"]'), race);

  const view = board(app.sheetData, state, app.calls, app.sheet, {
    now: state.session_time, speakingId: app.speakingId,
  });
  const empty = view.kind === 'empty';
  if (empty) starting(view);
  renderBoard($('board'), view, openCall);
  $('facts').hidden = empty;
  $('whole').hidden = empty;
  $('start').hidden = !(empty || app.startOpen);
  if (empty) return;
  renderFacts($('facts'), facts(app.sheetData, state), cars(state, (idx) => trends.trend(idx)));
  sheetView.setSheet(app.sheet);
  followInstruction(view);
  showStory();
  const note = app.unheard || offNote(app.status);
  setText($('ask-note'), note);
  $('ask-note').hidden = !note;
  if (app.screen === 'loop') loopScreen.follow(source());
}

/** The empty page while something is already on its way. */
function starting(view) {
  if (app.health?.live?.running) {
    view.head = 'Waiting for iRacing';
    view.sub = 'The race shows up here once you are in the car.';
  } else if (app.replay?.running) {
    view.head = 'Starting the replay';
    view.sub = '';
  }
}

// --------------------------------------------------------------------------
// the race sheet
// --------------------------------------------------------------------------
const story = new RowStory({ onCall: openCall });
const sheetView = new RaceSheet($('sheet'), {
  onRow: (id, lap) => {
    app.pickedLap = app.sheet.lap;
    app.cell = lap ? { row: id, lap } : null;
    showStory();
  },
  onLap: null,
});
sheetView.attach(story, $('story'));

let sheetTimer = null;
let sheetTry = 0;
let sheetAsked = null;

function askSheet(wait) {
  clearTimeout(sheetTimer);
  sheetTimer = setTimeout(loadSheet, wait);
}

/** Ask for a new sheet when the session or the lap changes. */
function followSheet(state) {
  const session = state.session?.session_id;
  if (!session) return;
  const lap = currentLap(state);
  const was = app.sheetFor;
  if (was && was.session === session && was.lap === lap) return;
  if (was?.session !== session) app.sheetData = null;
  app.sheet = null;
  app.sheetFor = { session, lap };
  sheetTry = 0;
  askSheet(0);
}

/**
 * One request at a time: in a fast replay the next lap can start before the answer is here,
 * and an answer that is a lap behind is still better than none.
 */
async function loadSheet() {
  const asked = app.sheetFor;
  if (!asked || sheetAsked === asked.session) return;
  sheetAsked = asked.session;
  let data = null;
  try {
    data = await getJson(`/sessions/${encodeURIComponent(asked.session)}/race-sheet`);
  } catch (_) {
    /* no lap is stored yet: ask again below */
  }
  if (sheetAsked === asked.session) sheetAsked = null;
  if (app.sheetFor?.session !== asked.session) return;
  if (data) {
    app.sheetData = data;
    app.sheet = null;
    app.dirty = true;
  }
  if (app.sheetFor !== asked) {
    askSheet(0); // the lap moved on
    return;
  }
  const done = (data?.laps || []).filter((r) => r.time_s).map((r) => r.lap);
  const last = asked.lap ? asked.lap - 1 : 0;
  if ((!data || (last >= 1 && !done.includes(last))) && sheetTry < SHEET_WAITS_MS.length) {
    askSheet(SHEET_WAITS_MS[sheetTry]);
    sheetTry += 1;
  }
}

/** Choose the row the instruction is about, unless the driver chose one this lap. */
function followInstruction(view) {
  const topic = `${view.kind} ${view.head}`;
  if (topic === app.topic) return;
  app.topic = topic;
  if (app.sheet.lap === app.pickedLap) return;
  let subject = view.kind === 'stop' ? FUEL : null;
  if (view.kind === 'driving') {
    subject = topics(app.sheetData || {}, app.calls).find((t) => t.call.id === view.callId)?.subject;
  }
  if (subject && sheetView.row(subject)) {
    sheetView.select(subject);
    app.cell = null;
  }
}

function showStory() {
  const row = sheetView.row();
  story.setStory(row, row ? rounds(app.sheetData, app.calls, row.id, app.sheet.lap) : []);
  cornerButton.hidden = !row || !['corner', 'run'].includes(row.kind);
}
const cornerButton = button('Look at this part of the track', 'btn', () => {
  const row = sheetView.row();
  if (row) go({ screen: 'corner', segment: row.id, lap: app.cell?.row === row.id ? app.cell.lap : null });
});
story.foot.append(cornerButton);

// --------------------------------------------------------------------------
// the screens that open from this one
// --------------------------------------------------------------------------
async function getJson(path) {
  const response = await fetch(`${API}${path}`);
  const body = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(body.detail || `The server answered ${response.status}.`);
  return body;
}

/** Where the calls on this page come from (views/screens.js). */
function source() {
  return {
    sessionId: app.sheetFor?.session ?? null,
    runId: app.sheetData?.run_id ?? null,
    sheet: app.sheetData,
    calls: app.calls,
    lap: currentLap(app.state || {}),
  };
}

const back = () => button('Back', 'btn', () => window.history.back());
const loopScreen = new LoopScreen($('screen-loop'), {
  getJson,
  tools: () => {
    const { sessionId, runId } = source();
    const out = [back()];
    if (runId) {
      out.unshift(button('Every technical detail', 'btn plain', () => {
        window.location.href = reviewUrl({ screen: 'calls', session: sessionId, run: runId });
      }));
    }
    return out;
  },
});
const cornerScreen = new CornerScreen($('screen-corner'), {
  getJson,
  tools: () => [back()],
  onLap: (segment, lap) => {
    const to = { screen: 'corner', segment, lap };
    window.history.replaceState(to, '');
    cornerScreen.show(source(), segment, lap);
  },
});

function reviewUrl(query) {
  const url = new URLSearchParams(query);
  if (document.documentElement.classList.contains('night')) url.set('night', '1');
  return `/review/?${url}`;
}

/** Open a screen on top of this one; the browser's own Back closes it again. */
function go(to) {
  window.history.pushState(to, '');
  show(to);
}

function openCall(id) {
  const call = app.calls.find((c) => c.id === id);
  if (call) go({ screen: 'loop', eventKey: call.eventKey, sessionTime: call.sessionTime });
}

function show(to) {
  const wanted = to?.screen || 'race';
  let call = null;
  if (wanted === 'loop') {
    call = app.calls.find((c) => c.eventKey === to.eventKey && c.sessionTime === to.sessionTime);
  }
  app.screen = (wanted === 'loop' && !call) || (wanted === 'corner' && !app.sheetData) ? 'race' : wanted;
  for (const name of ['race', 'loop', 'corner']) $(`screen-${name}`).hidden = name !== app.screen;
  if (app.screen === 'loop') loopScreen.show(call, source());
  if (app.screen === 'corner') cornerScreen.show(source(), to.segment, to.lap);
  if (app.screen !== 'race') window.scrollTo(0, 0);
}
window.addEventListener('popstate', (event) => show(event.state));
$('tab-race').addEventListener('click', (event) => {
  event.preventDefault();
  if (app.screen !== 'race') go({ screen: 'race' });
});

function renderActivity() {
  if (!app.activityDirty) return;
  app.activityDirty = false;
  runsPanel.render(app.activity);
  renderFlow(app.state || {});
}

/** The numbers on the graph's nodes. Each is a counter the backend reported. */
function renderFlow(state) {
  const m = app.activity;
  const metrics = state.metrics || {};
  const mounted = !!(app.status && app.status.available);
  const fps = app.framesPerS;
  flow.setNode('telemetry', {
    sub: fps ? `${fps.toFixed(0)} frames/s seen` : state.session ? state.session.source || '—' : '—',
  });
  flow.setNode('engine', {
    sub: Number.isFinite(metrics.avg_update_ms)
      ? `${metrics.avg_update_ms.toFixed(2)} ms/frame`
      : `tick ${state.tick ?? '—'}`,
  });
  flow.setNode('detectors', { sub: `${metrics.events ?? 0} events` });
  flow.setNode('bus', {
    sub: mounted ? `${m.dispatch.events} dispatched` : `${app.eventsSeen} events published`,
  });
  flow.setNode('orchestrator', {
    sub: !mounted
      ? 'agent layer off'
      : m.lastBlocked && m.dispatch.routed === 0
        ? `blocked: ${m.lastBlocked}`
        : `${m.dispatch.routed} routed · ${m.dispatch.cooldown} cooldown`,
    status: mounted ? 'idle' : 'off',
  });
  for (const agent of AGENTS) {
    const a = m.agents[agent];
    const status = !mounted ? 'off' : a.status;
    const sub = !mounted
      ? 'not running'
      : agent === 'spotter' && a.status === 'idle' && !a.runs && (state.capabilities || {}).session && !state.capabilities.standings
        ? 'no field data (live only)'
        : a.status === 'idle'
        ? a.skipped
          ? `idle · ${a.skipped}`
          : `${a.runs} runs${a.refused ? ` · ${a.refused} refused` : ''}`
        : `${a.status}${a.detail ? ` · ${a.detail}` : ''}`;
    flow.setNode(agent, { sub, status });
  }
  const latency = meanLatency(m);
  flow.setNode('llm', {
    sub: `${m.llm.calls} calls${m.llm.inflight ? ` · ${m.llm.inflight} live` : ''}${
      latency !== null ? ` · ${(latency / 1000).toFixed(1)} s avg` : ''
    }`,
    status: !mounted ? 'off' : m.llm.inflight ? 'thinking' : 'idle',
  });
  flow.setNode('tools', {
    sub: `${m.tools.calls} calls${m.tools.errors ? ` · ${m.tools.errors} failed` : ''}`,
    status: mounted ? 'idle' : 'off',
  });
  flow.setNode('validator', {
    sub: `${m.validator.checks} checks · ${m.validator.failed} failed`,
    status: mounted ? 'idle' : 'off',
  });
  flow.setNode('radio', {
    sub: `${m.radio.queued} queued · ${m.radio.aired} aired`,
    status: mounted ? 'idle' : 'off',
  });
  flow.setNode('driver', { sub: state.player && state.player.lap ? `lap ${state.player.lap}` : '' });
  setText(
    document.querySelector('[data-role="flow-summary"]'),
    mounted
      ? `${m.lastSeq} records · ${m.llm.calls} model calls`
      : 'agent layer off: showing telemetry, engine and detectors only'
  );
}

setInterval(render, RENDER_MS);
setInterval(renderActivity, RENDER_MS);
window.addEventListener('resize', () => {
  strategyPanel.drawWindow();
  strategyPanel.drawSpark();
});

function agentLabel(agent) {
  if (agent === 'driver') return 'driver';
  const profile = voices[agent];
  if (profile && profile.label) return profile.label;
  return humanise(agent) || '?';
}

function notice(text) {
  const node = $('app-notice');
  setText(node, text || '');
  node.hidden = !text;
}

// --------------------------------------------------------------------------
// recorded sessions (the replay picker)
// --------------------------------------------------------------------------
/**
 * Replays come from sessions in the store: real captures and .ibt imports. The
 * picker lists them; there is no built-in synthetic race to fall back to.
 */
async function loadSessions() {
  const select = $('replay-session');
  let sessions = [];
  try {
    sessions = (await getJson('/sessions?limit=50')).sessions || [];
  } catch (_) {
    sessions = [];
  }
  const keep = select.value;
  clear(select);
  if (!sessions.length) {
    const option = el('option', '', 'No recorded races yet');
    option.value = '';
    select.append(option);
  }
  for (const session of sessions) {
    const option = el('option', '', raceLabel(session));
    option.value = session.session_id;
    select.append(option);
  }
  if (keep && sessions.some((s) => s.session_id === keep)) select.value = keep;
  renderStart();
}

// --------------------------------------------------------------------------
// replay a race, or go live
// --------------------------------------------------------------------------
async function startReplay(sessionId) {
  if (!sessionId) {
    notice('There is no recorded race to replay. Import one under After the race.');
    return;
  }
  // Before asking: the new race's first events can be here before the answer is.
  resetDerived();
  try {
    const response = await fetch(`${API}/replay/start`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ session_id: sessionId, speed: app.speed }),
    });
    if (!response.ok) {
      const body = await response.json().catch(() => ({}));
      notice(`The replay did not start: ${body.detail || response.status}`);
      restoreHistory();
      return;
    }
    await poll();
    app.startOpen = false;
    notice('');
  } catch (error) {
    notice('The replay did not start: the server cannot be reached.');
    restoreHistory();
  }
}

async function stopReplay() {
  try {
    await fetch(`${API}/replay/stop`, { method: 'POST' });
  } catch (_) {
    /* the poll below will report whatever actually happened */
  }
  await poll();
}

/**
 * Client-side accumulators are per-race. A replay that starts over would
 * otherwise show a gap trend against the previous run's numbers.
 */
function resetDerived() {
  trends.reset();
  warnings.reset();
  fuelHistory.reset();
  app.activity = createModel();
  app.activityDirty = true;
  app.lastTick = null;
  app.eventsSeen = 0;
  timeline.clear();
  app.recommendation = null;
  strategyPanel.renderRecommendation(null);
  app.feeds = { activity: [], events: [], radio: [] };
  app.calls = [];
  app.callsDirty = true;
}

/** The race that was on is still the one on the server. */
function restoreHistory() {
  seedHistory();
  seedActivity();
}

async function toggleLive() {
  const running = Boolean(app.health?.live?.running);
  try {
    const response = await fetch(running ? `${API}/live/stop` : `${API}/live/start`, {
      method: 'POST',
    });
    const body = await response.json().catch(() => ({}));
    notice(response.ok ? '' : body.detail || 'Going live did not work.');
  } catch (_) {
    notice('The server cannot be reached.');
  }
  await poll();
}

function wireStart() {
  for (const [speed, text] of SPEEDS) {
    const pick = button(text, 'btn plain', () => {
      app.speed = speed;
      renderStart();
    });
    pick.dataset.speed = String(speed);
    pick.setAttribute('aria-label', `Replay speed ${text}`);
    $('replay-speeds').append(pick);
  }
  $('replay-start').onclick = () => {
    prime();
    startReplay($('replay-session').value.trim());
  };
  $('replay-stop').onclick = () => stopReplay();
  $('live-toggle').onclick = () => {
    prime();
    toggleLive();
  };
}

function renderStart() {
  const replay = app.replay || {};
  const live = app.health?.live || {};
  const running = Boolean(replay.running);
  const ready = Boolean($('replay-session').value) && !live.running && !running;
  $('replay-session').disabled = !ready;
  for (const b of $('replay-speeds').querySelectorAll('button')) {
    b.setAttribute('aria-pressed', String(Number(b.dataset.speed) === app.speed));
    b.disabled = !ready;
  }
  $('replay-start').hidden = running;
  $('replay-start').disabled = !ready;
  $('replay-stop').hidden = !running;
  const { frames = 0, total = 0 } = replay;
  $('replay-progress').hidden = !(running && total);
  $('replay-progress').value = total ? frames / total : 0;
  let text = '';
  if (running && total) text = `${Math.round((frames / total) * 100)}% of the race replayed`;
  else if (replay.error) text = `The replay failed: ${replay.error}`;
  else if (replay.finished) text = 'The replay is finished.';
  setText($('replay-text'), text);
  setText($('live-toggle'), live.running ? 'Stop' : 'Go live');
  $('live-toggle').disabled = running;
  let state = 'Reads from iRacing while you drive on this computer.';
  if (live.running) state = live.state === 'connected' ? 'Reading from iRacing.' : 'Waiting for iRacing.';
  else if (running) state = 'Stop the replay first.';
  setText($('live-text'), state);
}

// --------------------------------------------------------------------------
// driver input
// --------------------------------------------------------------------------
async function sendDriverMessage(text, source) {
  const trimmed = String(text || '').trim();
  if (!trimmed) return;
  try {
    const response = await fetch(`${API}/pitwall/driver-message`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ text: trimmed, source: source || 'text' }),
    });
    if (response.ok) {
      app.unheard = '';
      renderNow();
      return;
    }
    const body = await response.json().catch(() => ({}));
    // 503 is the honest, common case: the agent layer is opt-in. Show the
    // message locally so the transcript is still a transcript, and say why the
    // pitwall did not answer rather than letting it look ignored.
    radioPanel.push(
      {
        agent: 'driver',
        priority: 'info',
        spoken_text: trimmed,
        detail_text: body.detail || `pitwall replied ${response.status}`,
        speak: false,
        message_id: `local-driver-${Date.now()}`,
        event_ref: {},
      },
      { action: 'not sent', reason: String(response.status) }
    );
    app.unheard = `Nobody heard \u201c${trimmed}\u201d: the pit wall is not running.`;
    renderNow();
  } catch (error) {
    notice('Your question was not sent: the server cannot be reached.');
  }
}

function wireDriverInput() {
  const field = $('driver-text');
  const send = () => {
    sendDriverMessage(field.value, 'text');
    field.value = '';
  };
  $('ask-form').addEventListener('submit', (event) => {
    event.preventDefault();
    send();
  });

  const talk = $('driver-ptt');
  const ptt = new PushToTalk({
    onResult: (text) => sendDriverMessage(text, 'voice'),
    onState: (state, detail) => {
      talk.classList.toggle('listening', state === 'listening');
      setText(talk, state === 'listening' ? 'Listening' : 'Hold to talk');
      if (state === 'error') notice(`The microphone did not work: ${detail}`);
    },
  });
  if (!ptt.supported) {
    // No recognition API in this browser: hide the control rather than offer one
    // that cannot work. The text box is always there.
    talk.hidden = true;
    return;
  }
  const start = (event) => {
    event.preventDefault();
    ptt.start();
  };
  talk.addEventListener('mousedown', start);
  talk.addEventListener('touchstart', start, { passive: false });
  ['mouseup', 'mouseleave', 'touchend'].forEach((type) =>
    talk.addEventListener(type, () => ptt.stop())
  );
}

// --------------------------------------------------------------------------
// radio controls (mutes and volume are in Diagnostics, on and off in the More menu)
// --------------------------------------------------------------------------
function buildMutes() {
  const host = $('radio-mutes');
  clear(host);
  AGENTS.forEach((agent) => {
    const mute = el('button', `mute agent-${agent}`);
    mute.dataset.agent = agent;
    const sync = () => {
      const muted = manager.mutedAgents().includes(agent);
      mute.classList.toggle('off', muted);
      setText(mute, `${agentLabel(agent)}: ${muted ? 'muted' : 'on'}`);
    };
    mute.onclick = () => {
      const muted = manager.mutedAgents().includes(agent);
      manager.setAgentMuted(agent, !muted);
      if (muted) settings.muted.delete(agent);
      else settings.muted.add(agent);
      saveSettings();
      sync();
    };
    sync();
    host.append(mute);
  });
}

function wireRadioControls() {
  const volume = $('radio-volume');
  volume.value = String(settings.volume);
  const syncVolume = () => setText($('radio-volume-value'), `${Math.round(settings.volume * 100)}%`);
  volume.oninput = () => {
    settings.volume = clamp01(Number(volume.value));
    manager.setVolume(settings.volume);
    syncVolume();
    saveSettings();
  };
  syncVolume();

}

/** Browsers only make a sound after a tap, so this runs in the handler of one. */
function prime() {
  speaker.prime();
  app.primed = true;
  if (!speaker.describe().webSpeech) {
    notice('This browser cannot speak, so the calls are only shown.');
  }
}

const speaking = () => settings.master && app.primed;

function toggleSpeech() {
  settings.master = !speaking();
  if (settings.master) prime();
  manager.setMasterMuted(!settings.master);
  saveSettings();
}

// --------------------------------------------------------------------------
// polls
// --------------------------------------------------------------------------
async function poll() {
  await Promise.all([pollHealth(), pollStatus()]);
  renderStart();
  renderNow();
}

async function pollHealth() {
  try {
    const response = await fetch(`${API}/pitwall/health`);
    app.health = await response.json();
    app.replay = app.health ? app.health.replay : null;
  } catch (_) {
    app.health = null;
  }
}

async function pollStatus() {
  try {
    const response = await fetch(`${API}/pitwall/status`);
    app.status = await response.json();
  } catch (_) {
    app.status = null;
  }
}

async function seedHistory() {
  try {
    const response = await fetch(`${API}/racestate/events?limit=500`);
    const body = await response.json();
    const events = (body && body.events) || [];
    app.feeds.events = [...events, ...app.feeds.events];
    app.callsDirty = true;
    events.forEach((event) => warnings.observe(event));
    tickerPanel.seed(events.map(eventLine).filter(Boolean));
  } catch (_) {
    /* an empty ticker is honest before the first event */
  }
  try {
    const response = await fetch(`${API}/pitwall/radio?limit=200`);
    if (!response.ok) return; // 503 = agent layer not mounted; the panel says so
    const body = await response.json();
    const messages = (body && body.messages) || [];
    app.feeds.radio = [...messages, ...app.feeds.radio];
    app.callsDirty = true;
    radioPanel.seed(messages);
    // Seeded history is *shown*, never spoken: the driver has already driven
    // past it. The manager still learns the ids so a reconnect cannot repeat it.
    messages.forEach((message) => manager.push({ ...message, speak: false }));
    const last = [...messages].reverse().find((m) => m.agent === 'strategist' && !m.refused);
    if (last) {
      app.recommendation = recommendationView(last);
      strategyPanel.renderRecommendation(app.recommendation);
    }
  } catch (_) {
    /* likewise */
  }
}

async function seedActivity() {
  try {
    const response = await fetch(`${API}/pitwall/activity?limit=2000`);
    if (!response.ok) return;
    const body = await response.json();
    // Folded into the model, not animated: these already happened.
    app.feeds.activity = [...((body && body.records) || []), ...app.feeds.activity];
    app.callsDirty = true;
    for (const record of (body && body.records) || []) {
      apply(app.activity, record);
      placeOnTimeline(record);
    }
    app.activityDirty = true;
  } catch (_) {
    /* the socket fills the model from here on */
  }
}

async function loadVoices() {
  try {
    const response = await fetch(`${API}/pitwall/tts`);
    if (!response.ok) return;
    const body = await response.json();
    if (body.voices && Object.keys(body.voices).length) {
      voices = { ...DEFAULT_VOICES, ...body.voices };
      speaker.setVoices(voices);
      buildMutes();
    }
  } catch (_) {
    /* the offline table in radio-voices.js is the fallback, by design */
  }
}

function clamp01(value) {
  const number = Number(value);
  if (!Number.isFinite(number)) return 1;
  return Math.min(1, Math.max(0, number));
}

// --------------------------------------------------------------------------
// boot
// --------------------------------------------------------------------------
wireRadioControls();
wireDriverInput();
wireMenu($('more'), () => [
  {
    text: 'Replay or go live',
    checked: !$('start').hidden,
    run: () => {
      app.startOpen = $('start').hidden;
      if (app.screen !== 'race') go({ screen: 'race' });
      renderNow();
      if (app.startOpen) $('start').scrollIntoView({ block: 'nearest' });
    },
  },
  { text: 'Speak calls aloud', checked: speaking(), run: toggleSpeech },
  {
    text: 'Onboard camera',
    checked: !$('panel-onboard').hidden,
    run: () => {
      $('panel-onboard').hidden = !$('panel-onboard').hidden;
      if (!$('panel-onboard').hidden) $('panel-onboard').scrollIntoView({ block: 'nearest' });
    },
  },
  null,
  { text: 'Every call', run: () => { window.location.href = reviewUrl({ screen: 'calls' }); } },
  {
    text: 'Diagnostics',
    run: () => {
      $('drawer').hidden = false;
      $('drawer-close').focus();
      renderNow();
    },
  },
]);
wireNight($('night'), () => renderNow());
$('drawer-close').onclick = () => {
  $('drawer').hidden = true;
  $('more').focus();
};
document.addEventListener('keydown', (event) => {
  if (event.key === 'Escape' && !$('drawer').hidden) $('drawer-close').click();
});
wireStart();
buildMutes();
strategyPanel.renderRecommendation(null);
radioPanel.setSpeaking(manager.snapshot());
saveSettings();
window.history.replaceState(null, '');
loadVoices();
loadSessions();
seedHistory();
seedActivity();
poll();
setInterval(poll, POLL_MS);
onboardPanel.poll();
setInterval(() => onboardPanel.poll(), 1000);
connect();

// Exposed for the console and for any later browser automation; nothing in the
// app reads it back.
window.RTV_PITWALL = {
  app,
  manager,
  speaker,
  panels: { statusPanel, strategyPanel, towerPanel, radioPanel, tickerPanel, runsPanel, onboardPanel },
  flow,
  timeline,
  telemetry,
};
