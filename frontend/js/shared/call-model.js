/**
 * Calls: the race journal folded into one strip per moment the race engine noticed.
 *
 * Pure: no DOM, no socket, no clock. The desktop app runs a Python port of this
 * module (src/rtv/desktop/model/calls.py); both pass the shared golden file
 * tests/fixtures/view_golden/calls.json.
 *
 * The journal spreads one call over many records: the detector's `race_event`, the
 * orchestrator's `dispatch` (accepted, skipped or blocked agents), `inbox_superseded`
 * when a newer event replaced a queued one, the agent's run (`run_start`,
 * `llm_call_*`, `tool_call`, `validate`, `run_end`), a `template_call` for a fixed
 * phrase, and the radio's `radio_queued` / `radio_late` / `radio_aired` /
 * `radio_expired` / `radio_superseded` plus the final `radio` message. A call that waits
 * for the driver to be off the brakes has a `radio_held` record (`pitwall/hold.py`); it
 * carries the words, which are otherwise only known on air. `build` joins them back into
 * calls:
 *
 *   what happened -> who took it (or skipped, why) -> what it checked
 *                 -> fact check -> on air (on time / N s late / dropped)
 *
 * `strip(call)` turns a call into those five steps as display text, so every screen
 * draws the same strip. `summary(calls)` counts the funnel.
 */

import { humanise, integer, isNum, num } from '../pitwall/format.js';
import { roundFigures } from './activity-model.js';

/** Why an agent did not take an event, in the driver's words. */
export const SKIP_REASONS = {
  cooldown: 'spoke on this moments ago',
  already_told: 'already told you about this',
  disabled: 'turned off',
  roster: 'not on for this session',
};
/** Why no agent ran at all. */
export const BLOCK_REASONS = {
  disabled: 'AI agents are off',
  suspended: 'AI agents are paused',
  standby: 'waiting for the race to start',
  budget_exhausted: 'the AI budget for this session is used up',
};
/** Tool names a driver would not guess from `humanise`. */
export const TOOL_LABELS = {
  simulate_pit_outcome: 'pit stop sim',
  get_recent_detector_events: 'recent events',
  get_standings_around_player: 'cars around you',
};
const VOICES = new Set(['driver_questions', 'driver']);
const LATE_PREFIX = 'Late call: ';
const FACT_ORDER = ['pending', 'withheld', 'failed', 'fixed', 'passed', 'none'];

/** `pit window closing` -> `Pit window closing`. */
export function sentence(text) {
  const s = String(text || '');
  return s.charAt(0).toUpperCase() + s.slice(1);
}

/** `get_fuel_projection` -> `fuel projection`; a few get plainer names. */
export function toolLabel(name) {
  let s = String(name || '');
  if (s in TOOL_LABELS) return TOOL_LABELS[s];
  if (s.startsWith('get_')) s = s.slice(4);
  return humanise(s);
}

function said(text) {
  const s = String(text || '');
  return s.startsWith(LATE_PREFIX) ? s.slice(LATE_PREFIX.length) : s;
}

function newCall(record, eventType, data) {
  const payload = data.payload && typeof data.payload === 'object' && !Array.isArray(data.payload)
    ? data.payload
    : {};
  const question = eventType === 'driver_question' && payload.text ? `"${payload.text}"` : '';
  return {
    id: `c${record.seq || 0}`,
    seq: record.seq || 0,
    sessionTime: record.session_time ?? null,
    lap: isNum(data.lap) ? data.lap : null,
    eventType,
    eventKey: record.event_key || data.key || eventType,
    severity: data.severity ?? null,
    title: eventType === 'driver_question' ? 'You asked' : sentence(humanise(eventType)),
    detail: question,
    payload,
    route: 'none',
    agents: [],
    runs: [],
    factCheck: 'none',
    radio: [],
    replaced: [],
    blocked: null,
    status: 'done',
  };
}

function runFactCheck(run) {
  const { checks } = run;
  if (run.status !== 'done') return 'pending';
  if (run.outcome === 'refused') return 'withheld';
  if (!checks.length) return 'none';
  if (!checks[checks.length - 1].ok) return 'failed';
  return checks.some((c) => !c.ok) ? 'fixed' : 'passed';
}

class Builder {
  constructor() {
    this.calls = [];
    this.byKey = new Map();
    this.byRun = new Map();
    this.byMessage = new Map();
    this.templates = new Set();
    this.inbox = new Map(); // agent -> [[eventKey, call]] dispatched, not started
  }

  add(call) {
    this.calls.push(call);
    this.byKey.set(call.eventKey || call.eventType, call);
  }

  callFor(record) {
    const key = record.event_key || 'unknown';
    let call = this.byKey.get(key);
    if (!call) {
      call = newCall(record, key, {});
      this.add(call);
    }
    return call;
  }

  setAgent(call, agent, status, reason = null) {
    const entry = call.agents.find((a) => a.agent === agent);
    if (entry) {
      entry.status = status;
      entry.reason = reason;
    } else {
      call.agents.push({ agent, status, reason });
    }
  }

  markInstant(call, agent) {
    const entry = call.agents.find((a) => a.agent === agent);
    if (!entry || entry.status === 'skipped') this.setAgent(call, agent, 'instant');
  }

  radioEntry(call, messageId, agent) {
    const found = this.byMessage.get(messageId);
    if (found) {
      const entry = found[1];
      if (agent && !VOICES.has(agent) && !entry.agent) entry.agent = agent;
      return entry;
    }
    const entry = {
      messageId,
      agent: agent && !VOICES.has(agent) ? agent : null,
      text: '',
      priority: null,
      status: 'queued',
      lateByS: null,
      reason: null,
      airTime: null,
      instant: this.templates.has(messageId),
      heldReason: null,
      heldS: null,
      releasedBy: null,
    };
    call.radio.push(entry);
    this.byMessage.set(messageId, [call, entry]);
    return entry;
  }

  apply(record) {
    const { kind, agent } = record;
    const data = record.data || {};
    const t = record.session_time ?? null;

    if (kind === 'race_event') {
      this.add(newCall(record, data.event_type || 'unknown', data));
    } else if (kind === 'dispatch') {
      const call = this.callFor(record);
      if (data.blocked) call.blocked = data.blocked;
      for (const name of data.accepted || []) {
        this.setAgent(call, name, 'took');
        if (!this.inbox.has(name)) this.inbox.set(name, []);
        this.inbox.get(name).push([call.eventKey, call]);
      }
      for (const [name, why] of Object.entries(data.skipped || {})) {
        this.setAgent(call, name, 'skipped', why);
      }
    } else if (kind === 'inbox_superseded') {
      const queue = this.inbox.get(agent) || [];
      const i = queue.findIndex(([key]) => key === data.dropped);
      if (i >= 0) {
        const [[, call]] = queue.splice(i, 1);
        this.setAgent(call, agent, 'dropped', data.kept ?? null);
        const kept = this.byKey.get(data.kept || '');
        if (kept) kept.replaced.push({ agent, eventType: call.eventType });
      }
    } else if (kind === 'run_start') {
      const queue = this.inbox.get(agent) || [];
      const i = queue.findIndex(([key]) => key === record.event_key);
      let call;
      if (i >= 0) {
        call = queue.splice(i, 1)[0][1];
      } else {
        call = this.callFor(record);
        this.setAgent(call, agent, 'took');
      }
      const run = {
        runId: record.run_id ?? null,
        agent,
        model: data.model ?? null,
        status: 'working',
        since: t,
        outcome: null,
        turns: 0,
        tools: [],
        latencyMs: null,
        checks: [],
        factCheck: 'pending',
        messageId: null,
      };
      call.runs.push(run);
      if (record.run_id) this.byRun.set(record.run_id, [call, run]);
    } else if (['llm_call_end', 'tool_call', 'validate', 'run_end'].includes(kind)) {
      const found = this.byRun.get(record.run_id || '');
      if (!found) return;
      const [call, run] = found;
      if (kind === 'llm_call_end') {
        run.turns = Math.max(run.turns, Math.trunc(Number(data.call) || 0));
      } else if (kind === 'tool_call') {
        if (data.tool && !run.tools.includes(data.tool)) run.tools.push(data.tool);
      } else if (kind === 'validate') {
        run.checks.push({
          ok: Boolean(data.ok),
          unsupported: (data.unsupported || []).map((u) => roundFigures(u)),
          reasons: (data.unsupported_detail || []).map((r) => roundFigures(r)),
          repaired: Boolean(data.repaired),
          tooLong: Boolean(data.over_word_limit),
        });
      } else {
        run.status = 'done';
        run.outcome = data.outcome ?? null;
        run.latencyMs = data.latency_ms ?? null;
        run.turns = data.turns || run.turns;
        for (const tool of data.tools_used || []) {
          if (!run.tools.includes(tool)) run.tools.push(tool);
        }
        run.messageId = data.message_id ?? null;
        if (data.message_id) {
          const entry = this.radioEntry(call, data.message_id, agent);
          entry.priority = data.priority || entry.priority;
        }
      }
      run.factCheck = runFactCheck(run);
    } else if (kind === 'template_call') {
      const mid = data.message_id;
      if (!mid) return;
      this.templates.add(mid);
      const call = this.callFor(record);
      const entry = this.radioEntry(call, mid, agent);
      entry.instant = true;
      entry.priority = data.priority ?? null;
      entry.text = said(data.spoken_text);
      if (entry.agent) this.markInstant(call, entry.agent);
    } else if (
      ['radio_queued', 'radio_late', 'radio_held', 'radio_aired', 'radio_expired',
        'radio_superseded', 'radio'].includes(kind)
    ) {
      const mid = data.message_id;
      if (!mid || agent === 'driver') return; // the driver's own question is the event
      const found = this.byMessage.get(mid);
      const call = found ? found[0] : this.callFor(record);
      const entry = this.radioEntry(call, mid, agent);
      if (entry.instant && entry.agent) this.markInstant(call, entry.agent);
      entry.priority = data.priority || entry.priority;
      if (kind === 'radio_late') {
        entry.lateByS = data.late_by_s ?? null;
      } else if (kind === 'radio_held') {
        entry.status = 'held';
        entry.heldReason = data.held_reason ?? null;
        entry.text = said(data.spoken_text) || entry.text;
      } else if (kind === 'radio_aired') {
        const late = Boolean(data.late);
        entry.status = late ? 'late' : 'on_time';
        if (late && data.late_by_s != null) entry.lateByS = data.late_by_s;
        entry.heldS = data.held_s ?? null;
        entry.releasedBy = data.released_by ?? null;
        entry.airTime = t;
      } else if (kind === 'radio_expired') {
        entry.status = 'dropped';
        entry.reason = data.reason ?? null;
        entry.airTime = t;
      } else if (kind === 'radio_superseded') {
        entry.status = 'superseded';
        entry.reason = data.reason ?? null;
        entry.airTime = t;
      } else if (kind === 'radio') {
        entry.text = said(data.spoken_text) || entry.text;
        if (data.refused) entry.status = 'withheld';
      }
    }
  }

  finish() {
    for (const call of this.calls) settle(call);
    return this.calls;
  }
}

function settle(call) {
  const took = call.agents.some((a) => a.status === 'took');
  if (call.runs.length || took) call.route = 'agent';
  else if (call.radio.length) call.route = 'instant';
  else if (call.agents.some((a) => a.status === 'skipped' || a.status === 'dropped')) {
    call.route = 'skipped';
  } else if (call.blocked) call.route = 'blocked';
  else call.route = 'none';

  if (call.runs.length) {
    const facts = call.runs.map((r) => r.factCheck);
    call.factCheck = FACT_ORDER.find((f) => facts.includes(f));
  } else if (took) call.factCheck = 'pending';
  else if (call.route === 'instant') call.factCheck = 'not_needed';
  else call.factCheck = 'none';

  const working = call.runs.some((r) => r.status === 'working');
  const tookCount = call.agents.filter((a) => a.status === 'took').length;
  const waiting = took && call.runs.length < tookCount;
  const queued = call.radio.some((r) => r.status === 'queued' || r.status === 'held');
  call.status = working || waiting || queued ? 'working' : 'done';
}

const seqKey = (record) => (Number.isInteger(record?.seq) ? record.seq : 0);

/**
 * Every call in the journal, oldest first; only records at or before `upTo`.
 * A `radio` record carries the time its text was computed, so at a cursor between
 * computing and airing it shows the words with the call still queued.
 */
export function build(records, upTo = null) {
  const builder = new Builder();
  const sorted = [...(records || [])].sort((a, b) => seqKey(a) - seqKey(b));
  for (const record of sorted) {
    if (!record || typeof record !== 'object') continue;
    const t = record.session_time;
    if (upTo != null && t != null && t > upTo) continue;
    builder.apply(record);
  }
  return builder.finish();
}

/** Calls worth a strip, newest first; `agent` keeps the ones it took, voiced or skipped. */
export function visible(calls, agent = null) {
  let out = calls.filter((c) => c.route !== 'none');
  if (agent) {
    out = out.filter(
      (c) => c.agents.some((a) => a.agent === agent) || c.radio.some((r) => r.agent === agent),
    );
  }
  return out.reverse();
}

/** The funnel: noticed -> no call / instant / to an agent / skipped -> on air. */
export function summary(calls) {
  const radio = calls.flatMap((c) => c.radio);
  const runs = calls.flatMap((c) => c.runs).filter((r) => r.status === 'done');
  const latencies = runs.map((r) => r.latencyMs).filter(isNum);
  const count = (pred) => calls.filter(pred).length;
  return {
    noticed: calls.length,
    noCall: count((c) => c.route === 'none' || c.route === 'blocked'),
    instant: count((c) => c.route === 'instant'),
    toAgent: count((c) => c.route === 'agent'),
    skipped: count((c) => c.route === 'skipped'),
    runs: runs.length,
    meanRunS: latencies.length
      ? latencies.reduce((a, b) => a + b, 0) / latencies.length / 1000
      : null,
    onAir: radio.filter((r) => r.status === 'on_time' || r.status === 'late').length,
    late: radio.filter((r) => r.status === 'late').length,
    dropped: radio.filter((r) => r.status === 'dropped' || r.status === 'superseded').length,
    fixed: count((c) => c.factCheck === 'fixed'),
    working: count((c) => c.status === 'working'),
  };
}

// --- the five steps ------------------------------------------------------------------

const agentNames = (agents) => agents.map((a) => sentence(humanise(a))).join(' + ');
const seconds = (ms) => (isNum(ms) ? `${num(ms / 1000, 1)} s` : '');
const step = (key, label, title, detail, tone, extra = {}) => ({
  key, label, title, detail, tone, ...extra,
});

function caught(run) {
  const failed = run.checks.filter((c) => !c.ok);
  const figures = failed.flatMap((c) => c.unsupported);
  if (figures.length) return figures.map((u) => `"${u}"`).join(', ');
  if (failed.some((c) => c.tooLong)) return 'too long';
  return 'a problem';
}

function failedReasons(run) {
  return run.checks.filter((c) => !c.ok).flatMap((c) => c.reasons);
}

function factStep(call) {
  const fact = call.factCheck;
  const runs = call.runs.filter((r) => r.factCheck === fact);
  const many = call.runs.filter((r) => r.status === 'done').length > 1;
  if (fact === 'fixed') {
    const reasons = failedReasons(runs[0]);
    const what = caught(runs[0]);
    const title = what === 'too long' ? 'Too long, rewritten' : `Caught ${what}, fixed`;
    let detail = 'rewritten before it aired';
    if (reasons.length) [detail] = reasons;
    else if (what === 'too long') detail = 'the first answer was over the word limit';
    return step('fact', 'Fact check', title, detail, 'warn');
  }
  if (fact === 'withheld') {
    const reasons = failedReasons(runs[0]);
    return step('fact', 'Fact check', 'Withheld', reasons[0] || 'not backed by data', 'bad');
  }
  if (fact === 'failed') {
    return step('fact', 'Fact check', 'Failed', `caught ${caught(runs[0])}`, 'bad');
  }
  if (fact === 'passed') {
    return step('fact', 'Fact check', many ? 'All passed' : 'Passed', 'every number traced', 'good');
  }
  if (fact === 'pending') return step('fact', 'Fact check', 'Waiting', 'checked before it airs', 'muted');
  if (fact === 'not_needed') {
    return step('fact', 'Fact check', 'Not needed', 'fixed phrase from the data', 'muted');
  }
  return step('fact', 'Fact check', 'No check', '', 'muted');
}

function whoStep(call) {
  const took = call.agents.filter((a) => a.status === 'took' || a.status === 'instant')
    .map((a) => a.agent);
  const skipped = call.agents.filter((a) => a.status === 'skipped');
  const dropped = call.agents.filter((a) => a.status === 'dropped');
  if (call.route === 'agent') {
    let detail = '';
    if (call.replaced.length) {
      const older = call.replaced.map((r) => humanise(r.eventType)).join(', ');
      detail = `kept this, dropped the older ${older}`;
    } else if (took.length > 1) detail = 'in parallel';
    const working = call.runs.filter((r) => r.status === 'working');
    if (!call.runs.length && took.length) detail = 'waiting to start';
    else if (working.length && !detail) detail = 'working on it';
    return step('who', 'Who took it', agentNames(took), detail, 'agent', { agents: took });
  }
  if (call.route === 'instant') {
    const voices = [...new Set(call.radio.map((r) => r.agent).filter(Boolean))];
    let title = agentNames(voices) || 'Pitwall';
    let detail;
    if (skipped.length) {
      title = `${agentNames([skipped[0].agent])} skipped · ${title}`;
      detail = `${humanise(skipped[0].agent)} ${SKIP_REASONS[skipped[0].reason] || ''}`;
    } else detail = 'instant, no AI';
    return step('who', 'Who took it', title, detail.trim(), 'agent', { agents: voices });
  }
  if (call.route === 'skipped') {
    const entry = (skipped.length ? skipped : dropped)[0];
    const names = [...skipped, ...dropped].map((a) => a.agent);
    let title;
    let detail;
    if (entry.status === 'dropped') {
      title = `${agentNames(names)} dropped it`;
      detail = `took the newer ${humanise(entry.reason)} instead`;
    } else {
      title = `${agentNames(names)} skipped`;
      detail = SKIP_REASONS[entry.reason || ''] ?? humanise(entry.reason);
    }
    return step('who', 'Who took it', title, detail, 'muted', { agents: names });
  }
  if (call.route === 'blocked') {
    const why = BLOCK_REASONS[call.blocked || ''] ?? humanise(call.blocked);
    return step('who', 'Who took it', 'Nobody', why, 'muted', { agents: [] });
  }
  return step('who', 'Who took it', 'No call needed', '', 'muted', { agents: [] });
}

function checkedStep(call) {
  if (call.route !== 'agent') {
    if (call.route === 'instant') {
      return step('checked', 'What it checked', 'No AI needed', 'fixed phrase', 'muted');
    }
    return step('checked', 'What it checked', 'Nothing', '', 'muted');
  }
  const tools = [];
  for (const run of call.runs) {
    for (const tool of run.tools) if (!tools.includes(tool)) tools.push(tool);
  }
  const title = sentence(tools.map(toolLabel).join(', ')) || 'Its own notes';
  const done = call.runs.filter((r) => r.status === 'done');
  if (!done.length) {
    return step('checked', 'What it checked', tools.length ? title : 'Working', '', 'muted');
  }
  const turns = done.reduce((a, r) => a + r.turns, 0);
  const parts = turns ? [`${turns} model turn${turns === 1 ? '' : 's'}`] : [];
  for (const r of done) {
    const s = seconds(r.latencyMs);
    if (s) parts.push(s);
  }
  return step('checked', 'What it checked', title, parts.join(' · '), 'plain');
}

function airLabel(entries) {
  const statuses = entries.map((e) => e.status);
  if (!entries.length) return ['Nothing on air', 'muted'];
  if (statuses.every((s) => s === 'queued' || s === 'held')) {
    return [statuses.includes('held') ? 'Waiting for the straight' : 'Queued', 'muted'];
  }
  if (statuses.every((s) => s === 'dropped' || s === 'superseded' || s === 'withheld')) {
    const word = { dropped: 'Dropped', superseded: 'Replaced', withheld: 'Withheld' };
    return [word[entries[0].status], 'bad'];
  }
  const gone = statuses.filter((s) => ['dropped', 'superseded', 'withheld'].includes(s)).length;
  const tail = gone ? `, ${gone} not aired` : '';
  const late = entries.filter((e) => e.status === 'late');
  if (late.length) {
    const secs = late[0].lateByS;
    const when = isNum(secs) ? `${integer(secs)} s late` : 'late';
    if (late.length < entries.length - gone) return [`On air · on time, then ${when}${tail}`, 'warn'];
    return [`On air · ${when}${tail}`, 'warn'];
  }
  return [`On air · on time${tail}`, gone ? 'warn' : 'good'];
}

function airStep(call) {
  const [label, tone] = airLabel(call.radio);
  const lines = call.radio.map((e) => ({
    agent: e.agent, text: e.text, status: e.status, reason: e.reason,
  }));
  const reason = call.radio.find((e) => e.reason)?.reason || '';
  const title = lines.length === 1 ? lines[0].text : '';
  return step('air', label, title, reason, tone, { lines });
}

/**
 * The five steps of a call as display text: `[{key, label, title, detail, tone}]`.
 * `tone` is good | warn | bad | muted | plain | agent; the "who" step lists its
 * `agents` and the "air" step its `lines` so a view can colour names.
 */
export function strip(call) {
  const lap = call.lap != null ? `lap ${call.lap}` : '';
  const happened = step('happened', 'What happened', call.title, call.detail || lap, 'plain', {
    lap: call.lap,
  });
  return [happened, whoStep(call), checkedStep(call), factStep(call), airStep(call)];
}

const timeOf = (record) => (isNum(record.session_time) ? record.session_time : -Infinity);

/**
 * One journal-shaped record list from the three live feeds, ready for `build`.
 *
 * The server pushes the agent activity (`activity` frames), the detector events
 * (`event` frames) and the radio messages (`radio` frames) separately, without one
 * shared `seq`. Activity keeps its own order; each event goes in before the first
 * activity record at or after its time, so its call exists before the dispatch that
 * names it; radio messages, which only add the spoken words, go last. Records get a
 * fresh `seq` in that order.
 */
export function mergeLive(activity, events, radio) {
  const isObj = (r) => r && typeof r === 'object' && !Array.isArray(r);
  const acts = (activity || []).filter(isObj)
    .map((r, i) => [r, i])
    .sort((a, b) => (Number.isInteger(a[0].seq) ? a[0].seq : 0) - (Number.isInteger(b[0].seq) ? b[0].seq : 0) || a[1] - b[1])
    .map(([r]) => r);
  const evs = (events || []).filter(isObj)
    .map((e) => ({
      kind: 'race_event',
      session_time: e.session_time ?? null,
      tick: e.tick ?? null,
      agent: null,
      run_id: null,
      event_key: e.key || e.event_type || null,
      data: e,
    }))
    .map((r, i) => [r, i])
    .sort((a, b) => (timeOf(a[0]) === timeOf(b[0]) ? a[1] - b[1] : timeOf(a[0]) < timeOf(b[0]) ? -1 : 1))
    .map(([r]) => r);
  const out = [];
  let i = 0;
  for (const record of acts) {
    while (i < evs.length && timeOf(evs[i]) <= timeOf(record)) out.push(evs[i++]);
    out.push(record);
  }
  out.push(...evs.slice(i));
  for (const message of radio || []) {
    if (isObj(message) && message.message_id) {
      out.push({
        kind: 'radio',
        session_time: message.session_time ?? null,
        agent: message.agent ?? null,
        event_key: (isObj(message.event_ref) ? message.event_ref.key : null) ?? null,
        data: message,
      });
    }
  }
  return out.map((r, n) => ({ ...r, seq: n + 1 }));
}
