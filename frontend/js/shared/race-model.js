/**
 * The Race screen: what matters right now, as plain text.
 *
 * The screen answers one question, so every block here is built from deterministic
 * data only (the race-state snapshot, the detector events and the call model), never
 * from what an agent said:
 *
 * - `header`: lap, position, time or laps left, last and best lap, the flag.
 * - `nextAction`: the one thing to do, from the race plan's rules (box this lap, box on
 *   lap N, no stop needed, serve a penalty...), and which agent is confirming it.
 * - `fuelCard` / `tyreCard` / `carCard`: one status word and one number each.
 * - `watch`: corners where the driver keeps going off, locking up or spinning the
 *   wheels, and track limits.
 * - `agentChips` / `working` / `onAir`: the pitwall in one column, from call-model.js.
 *
 * Missing data reads `n/a` with a reason, never zero. Pure: no DOM, no clock. The
 * desktop runs a Python port (src/rtv/desktop/model/race.py); both pass
 * tests/fixtures/view_golden/race.json.
 */

import {
  NA, clock, cornerTitle, cornerWords, humanise, integer, isNum, lapTime, num, signed,
} from '../pitwall/format.js';
import { tempsAge } from '../pitwall/view-model.js';
import { sentence, toolLabel } from './call-model.js';

export const AGENTS = ['strategist', 'vehicle_engineer', 'spotter', 'coach', 'race_control'];
const AGENT_NAME = {
  strategist: 'Strategist',
  vehicle_engineer: 'Engineer',
  spotter: 'Spotter',
  coach: 'Coach',
  race_control: 'Race control',
};
const TYRE_SPREAD_C = 5.0;
const PRESSURE_TREND_KPA = 1.0;
const WATCH_OFFS = 2;
const WATCH_LIMIT = 3;
// Repeated problems (recurring_issue) the watch list shows, in its words. Repeated
// offs are already counted from the offtrack events themselves.
const REPEAT_WORDS = { lockup: 'lockups', wheelspin: 'wheelspin' };
// A repeated problem stays on the list while it happened on at least this many of the
// detector's last window_laps laps, so a cured one leaves it.
const WATCH_REPEAT_LAPS = 2;
// The voices whose calls about a place the watch list counts.
const WATCH_VOICES = ['coach', 'vehicle_engineer'];
const ON_AIR_LIMIT = 8;
const FLAG_WORD = {
  green: 'GREEN FLAG',
  yellow: 'YELLOW FLAG',
  red: 'RED FLAG',
  white: 'FINAL LAP',
  checkered: 'CHEQUERED',
  unknown: 'FLAG n/a',
};
const EVENT_WORDS = { offtrack: 'off track', track_limits: 'track limits' };
const FLAG_TONE = { green: 'good', yellow: 'warn', red: 'bad', white: 'plain' };

const d = (v) => (v && typeof v === 'object' && !Array.isArray(v) ? v : {});
const capitalize = (s) => (s ? s.charAt(0).toUpperCase() + s.slice(1).toLowerCase() : s);

export function agentName(agent) {
  if (agent != null && String(agent) in AGENT_NAME) return AGENT_NAME[String(agent)];
  return agent ? capitalize(humanise(agent)) : 'Pitwall';
}

const laps = (n) => `${integer(n)} lap${integer(n) === '1' ? '' : 's'}`;

// --- header --------------------------------------------------------------------------

function bestLapNumber(state, best) {
  if (!isNum(best)) return null;
  for (const lap of state.laps || []) {
    const t = d(lap).lap_time;
    if (isNum(t) && Math.abs(t - best) < 0.01) return lap.lap ?? null;
  }
  return null;
}

/** The top band as display strings. */
export function header(state) {
  const s = d(state);
  const player = d(s.player);
  const session = d(s.session);
  const fuel = d(s.fuel);
  const flags = d(s.flags);
  const { lap, position } = player;
  let remaining;
  let remainingLabel;
  let note;
  if (isNum(session.laps_remaining)) {
    remaining = integer(session.laps_remaining);
    remainingLabel = 'LAPS LEFT';
    note = isNum(session.laps_total) ? `of ${integer(session.laps_total)}` : '';
  } else {
    remaining = clock(session.time_remaining);
    remainingLabel = 'TIME LEFT';
    const left = fuel.laps_to_finish;
    note = isNum(left) ? (left < 1 ? 'last lap' : `≈ ${laps(left)}`) : '';
  }
  const last = player.last_lap_time;
  const best = player.best_lap_time;
  const delta = isNum(last) && isNum(best) && last > 0 && best > 0 ? last - best : null;
  const bestLap = bestLapNumber(s, best);
  const phase = flags.phase || 'unknown';
  return {
    lap: isNum(lap) && lap >= 0 ? integer(lap) : NA,
    position: isNum(position) && position > 0 ? `P${integer(position)}` : NA,
    remainingLabel,
    remaining,
    remainingNote: note,
    last: lapTime(last),
    lastDelta: delta === null ? '' : delta < 0.0005 ? 'best' : signed(delta, 2),
    lastTone: delta !== null && delta < 0.0005 ? 'good' : 'warn',
    best: lapTime(best),
    bestNote: bestLap !== null ? `lap ${bestLap}` : '',
    flag: FLAG_WORD[phase] ?? String(phase).toUpperCase(),
    flagTone: FLAG_TONE[phase] ?? 'muted',
  };
}

// --- next action ---------------------------------------------------------------------

const planValue = (plan, name) => d(plan[name]).value;

function planSource(plan) {
  const { version } = plan;
  const revisions = (plan.revisions || []).filter((r) => d(r).accepted ?? true);
  const since = revisions.length ? revisions[revisions.length - 1].lap : null;
  let text = 'from the race plan (rule-based';
  if (isNum(version)) {
    text += `, v${integer(version)}`;
    if (isNum(since)) text += ` since lap ${integer(since)}`;
  }
  return `${text})`;
}

function fuelSentence(fuel) {
  const { level, laps_remaining: left, laps_to_finish: finish } = fuel;
  if (!isNum(level)) return '';
  let text = `You have ${num(level, 1)} L`;
  if (isNum(left)) {
    text += `, enough for ${num(left, 1)} laps`;
    if (isNum(finish)) text += `, and about ${integer(finish)} to the flag`;
  }
  return `${text}.`;
}

function planAction(plan, fuel, lap) {
  const stops = planValue(plan, 'stop_count');
  const stopLap = planValue(plan, 'next_stop_lap');
  const add = planValue(plan, 'fuel_to_add_l');
  const pace = planValue(plan, 'pace_target_s');
  const source = planSource(plan);
  const addText = isNum(add) ? `Add ${num(add, 1)} L. ` : '';
  if (isNum(stops) && stops > 0 && isNum(stopLap) && isNum(lap)) {
    const toGo = Math.trunc(stopLap) - Math.trunc(lap);
    const left = fuel.laps_remaining;
    let headline;
    let tone;
    if (toGo <= 0 || (isNum(left) && left < 1)) {
      headline = 'Box this lap';
      tone = 'bad';
    } else if (toGo === 1) {
      headline = 'Box next lap';
      tone = 'warn';
    } else {
      headline = `Box on lap ${integer(stopLap)}`;
      tone = 'plain';
    }
    let detail = addText + fuelSentence(fuel);
    if (toGo > 1) detail = `${toGo} laps from now. ${detail}`;
    return { headline, detail: detail.trim(), source, tone };
  }
  if (isNum(stops) && stops === 0) {
    const margin = fuel.margin_laps;
    const detail = [];
    if (isNum(margin)) detail.push(`Fuel to the flag with ${num(margin, 1)} laps in hand.`);
    if (isNum(pace)) detail.push(`Pace target ${lapTime(pace)}.`);
    return { headline: 'No stop: race to the flag', detail: detail.join(' '), source, tone: 'plain' };
  }
  const missing = d(plan.missing);
  const reason = missing.next_stop_lap || missing.stop_count || '';
  return {
    headline: 'Keep it steady',
    detail: String(reason) || 'The plan has no stop lap yet.',
    source,
    tone: 'plain',
  };
}

/** The one thing to do now: {headline, detail, source, tone, confirming}. */
export function nextAction(state, calls = null, now = null) {
  const s = d(state);
  const list = calls || [];
  if (!d(s.capabilities).session) {
    return {
      headline: 'Waiting for telemetry',
      detail: 'Start a replay of a recorded race, or live capture from iRacing.',
      source: '',
      tone: 'muted',
      confirming: '',
    };
  }
  const player = d(s.player);
  const fuel = d(s.fuel);
  const flags = d(s.flags);
  const lifecycle = d(s.lifecycle);
  const control = d(s.race_control);
  const plan = d(s.plan);
  const hasPlan = Object.keys(plan).length > 0;
  const { lap } = player;
  let out = { source: '', tone: 'plain', confirming: '' };

  if (['checkered', 'ended'].includes(lifecycle.state) || flags.phase === 'checkered') {
    const pos = player.position;
    out = {
      ...out,
      headline: 'Race over',
      detail: `${isNum(pos) && pos > 0 ? `You finished P${integer(pos)}. ` : ''}The Debrief screen has what to work on.`,
      source: 'from the session state',
      tone: 'plain',
    };
  } else if (control.penalty && control.penalty.length) {
    const shown = control.penalty.map(humanise).join(', ');
    const where = control.serve_in_pit ? 'in the pit lane' : 'as race control says';
    out = {
      ...out,
      headline: 'Serve the penalty',
      detail: `${capitalize(shown)} flag showing: serve it ${where}.`,
      source: 'from the driver flags',
      tone: 'bad',
    };
  } else if (player.on_pit_road) {
    const add = planValue(plan, 'fuel_to_add_l');
    out = {
      ...out,
      headline: 'In the pit lane',
      detail: `${isNum(add) ? `The plan adds ${num(add, 1)} L. ` : ''}Watch the pit limiter.`,
      source: hasPlan ? planSource(plan) : 'from the session state',
      tone: 'warn',
    };
  } else if (flags.phase === 'yellow') {
    out = { ...out, headline: 'Yellow flag', detail: 'No overtaking until the green.', source: 'from the flags', tone: 'warn' };
  } else if (hasPlan) {
    out = { ...out, ...planAction(plan, fuel, lap) };
  } else {
    const type = lifecycle.session_type;
    out = {
      ...out,
      headline: 'No plan yet',
      detail: type != null && type !== 'race'
        ? 'The race plan exists only in a race.'
        : 'It appears once the fuel model has a clean green lap.',
      source: '',
      tone: 'muted',
    };
  }

  if (!out.confirming) {
    const busyNow = working(list, now);
    let busy = ['bad', 'warn'].includes(out.tone)
      ? busyNow.find((w) => w.agent === 'strategist') || null
      : null;
    busy = busy || busyNow[0] || null;
    if (busy) {
      const who = agentName(busy.agent);
      const about = busy.becauseShort;
      if (busy.state === 'queued for air') {
        out.confirming = `${who} has a call on ${about} queued for the radio`;
      } else {
        const took = isNum(busy.elapsedS) ? `, ${integer(busy.elapsedS)} s` : '';
        out.confirming = `${who} is working on ${about} (${busy.state}${took})`;
      }
    }
  }
  return out;
}

// --- cards ---------------------------------------------------------------------------

const card = (title, status, tone, value, detail) => ({ title, status, tone, value, detail });

export function fuelCard(state) {
  const s = d(state);
  if (!d(s.capabilities).fuel) return card('FUEL', '', 'muted', NA, 'No fuel data in this session.');
  const fuel = d(s.fuel);
  const margin = fuel.margin_laps;
  const rate = isNum(fuel.per_lap) ? ` ${num(fuel.per_lap, 2)} L a lap.` : '';
  if (!isNum(margin)) {
    return card('FUEL', 'Learning', 'muted', num(fuel.level, 1, ' L'), 'The margin appears after a clean green lap.');
  }
  if (margin < 0) return card('FUEL', 'Stop needed', 'bad', `${signed(margin, 1)} laps`, `Short to the flag without a stop.${rate}`);
  if (margin < 1) return card('FUEL', 'Tight', 'warn', `${signed(margin, 1)} laps`, `Just enough to the flag: save a little.${rate}`);
  return card('FUEL', 'Enough', 'good', `${signed(margin, 1)} laps`, `In hand at the flag.${rate}`);
}

export function tyreCard(state) {
  const s = d(state);
  if (!d(s.capabilities).tyres) return card('TYRES', '', 'muted', NA, 'No tyre data in this session.');
  const tyres = d(s.tyres);
  const temps = Object.values(d(tyres.temps)).filter(isNum);
  const pressures = Object.values(d(tyres.pressures)).filter(isNum);
  if (!temps.length) return card('TYRES', '', 'muted', NA, 'No tyre temperatures yet.');
  const avg = temps.reduce((a, b) => a + b, 0) / temps.length;
  let value = `${integer(avg)} °C`;
  if (pressures.length) value += ` · ${integer(pressures.reduce((a, b) => a + b, 0) / pressures.length)} kPa`;
  const spread = Math.max(...temps) - Math.min(...temps);
  const onTyres = d(s.player).laps_on_tyres;
  const onSet = isNum(onTyres) ? ` ${laps(onTyres)} on this set.` : '';
  const trend = Object.values(d(tyres.pressure_trend)).filter(isNum);
  const rising = trend.length ? Math.max(...trend) : null;
  const pressure = isNum(rising) && rising > PRESSURE_TREND_KPA
    ? ` Pressures rising ${num(rising, 1)} kPa a lap.` : '';
  // An old reading says nothing about the tyres now, so it gets no verdict.
  const old = tempsAge(tyres);
  if (old) return card('TYRES', 'Old reading', 'muted', value, `${old}${onSet}${pressure}`);
  if (spread > TYRE_SPREAD_C) {
    const by = d(tyres.temps);
    let hot = null;
    for (const [k, v] of Object.entries(by)) if (isNum(v) && (hot === null || v > by[hot])) hot = k;
    return card('TYRES', 'Uneven', 'warn', value, `${hot} runs ${integer(spread)} °C hotter than the coolest.${onSet}`);
  }
  const detail = `All four within ${integer(Math.max(spread, 1))} °C.${onSet}${pressure}`;
  return card('TYRES', 'Even', 'good', value, detail);
}

export function carCard(state) {
  const s = d(state);
  if (!d(s.capabilities).car_health) return card('CAR', '', 'muted', NA, 'No car health data in this session.');
  const health = d(s.car_health);
  const warnings = (health.engine_warnings || []).map(humanise);
  const parts = [];
  if (isNum(health.oil_temp)) parts.push(`oil ${integer(health.oil_temp)} °C`);
  if (isNum(health.water_temp)) parts.push(`water ${integer(health.water_temp)} °C`);
  const temps = parts.length ? `${sentence(parts.join(', '))}.` : '';
  if (warnings.length) return card('CAR', 'Warning', 'bad', sentence(warnings[0]), temps);
  return card('CAR', 'Healthy', 'good', 'No warnings', temps);
}

// --- watch ---------------------------------------------------------------------------

function place(payload) {
  const p = d(d(payload).place);
  if (!p.label) return null;
  return [String(p.label), cornerTitle(p)];
}

function placeNames(events) {
  const out = {};
  for (const event of events || []) {
    const p = d(d(d(event).payload).place);
    if (p.label && p.name) out[String(p.label)] = p;
  }
  return out;
}

function trackLimitThreshold(events) {
  for (const event of events || []) {
    if (d(event).event_type === 'track_limits') {
      const value = d(event.payload).threshold;
      if (isNum(value)) return Math.trunc(value);
    }
  }
  return null;
}

/** Who has called it on the radio, how often, and the last words. */
function said(lines) {
  if (!lines.length) return 'No radio call about it yet.';
  const who = WATCH_VOICES.filter((a) => lines.some((l) => l[0] === a)).map((a) => AGENT_NAME[a]);
  const times = lines.length === 1 ? 'once' : `${lines.length} times`;
  const verb = who.length === 1 ? 'has' : 'have';
  const names = who[0] + who.slice(1).map((n) => ` and ${n.toLowerCase()}`).join('');
  return `${names} ${verb} called it ${times}, last: "${short(lines[lines.length - 1][1])}"`;
}

function short(text, words = 12) {
  const parts = String(text).split(/\s+/).filter(Boolean);
  return parts.slice(0, words).join(' ') + (parts.length > words ? '…' : '');
}

/** Laps of every single lockup and wheelspin, by `issue|place label`. */
function issueLaps(events) {
  const out = new Map();
  for (const event of events || []) {
    const e = d(event);
    const found = place(e.payload);
    if (!Object.hasOwn(REPEAT_WORDS, String(e.event_type)) || !found || !isNum(e.lap)) continue;
    const key = `${e.event_type}|${found[0]}`;
    if (!out.has(key)) out.set(key, new Set());
    out.get(key).add(e.lap);
  }
  return out;
}

/** "lockups on 4 of the last 5 laps", or null once it has stopped. */
function repeatText(issue, repeat, singles, lapNow) {
  const { window_laps: windowLaps, laps, occurrences } = repeat;
  if (isNum(windowLaps) && isNum(lapNow) && Array.isArray(laps)) {
    const hit = [...new Set([...laps, ...singles])].filter((l) => l > lapNow - windowLaps && l <= lapNow);
    if (hit.length < WATCH_REPEAT_LAPS) return null;
    return `${REPEAT_WORDS[issue]} on ${hit.length} of the last ${integer(windowLaps)} laps`;
  }
  let what = REPEAT_WORDS[issue];
  if (isNum(occurrences)) {
    what += ` ${integer(occurrences)}x`;
    if (isNum(windowLaps)) what += ` in ${integer(windowLaps)} laps`;
  }
  return what;
}

/** Up to three things to keep an eye on: [{title, detail, tone}], worst first.
 * A place makes the list for repeated offs, or for a recurring_issue lockup or
 * wheelspin there that is still going on: the radio gives one tip about it, so this
 * card is where it is followed. The detail says who on the radio has already called
 * it; an answer to a question is not a call. `events` may be in either order. */
export function watch(state, events, calls = null) {
  const s = d(state);
  const places = new Map();
  const singles = issueLaps(events);
  let lapNow = d(s.player).lap;
  if (!isNum(lapNow)) {
    const seen = [...singles.values()].flatMap((laps) => [...laps]);
    lapNow = seen.length ? Math.max(...seen) : null;
  }
  for (const event of events || []) {
    const kind = d(event).event_type;
    const payload = d(d(event).payload);
    const repeat = kind === 'recurring_issue' && Object.hasOwn(REPEAT_WORDS, String(payload.issue));
    if (kind !== 'offtrack' && kind !== 'incident' && !repeat) continue;
    const found = place(payload);
    if (!found) continue;
    const [key, title] = found;
    if (!places.has(key)) places.set(key, { title, offs: 0, incidents: 0, repeats: {}, said: [] });
    const entry = places.get(key);
    if (repeat) {
      const kept = d(entry.repeats[payload.issue]).last_lap;
      const newest = payload.last_lap;
      if (!(isNum(kept) && isNum(newest) && kept > newest)) entry.repeats[payload.issue] = payload;
    } else entry[kind === 'offtrack' ? 'offs' : 'incidents'] += 1;
  }
  const named = placeNames(events);
  for (const call of calls || []) {
    if (call.eventType === 'driver_question') continue;
    const found = place(call.payload);
    for (const line of call.radio) {
      if (!WATCH_VOICES.includes(line.agent) || !['on_time', 'late'].includes(line.status)) continue;
      const text = line.text || '';
      for (const [key, entry] of places) {
        const name = named[key] ? named[key].name : null;
        if ((found && found[0] === key) || (name && text.toLowerCase().includes(name.toLowerCase()))) {
          entry.said.push([line.agent, text]);
          break;
        }
      }
    }
  }
  for (const [key, entry] of places) {
    for (const [issue, repeat] of Object.entries(entry.repeats)) {
      const what = repeatText(issue, repeat, singles.get(`${issue}|${key}`) || [], lapNow);
      if (what === null) delete entry.repeats[issue];
      else entry.repeats[issue] = what;
    }
  }
  const items = [];
  const nRepeats = (e) => Object.keys(e.repeats).length;
  const ranked = [...places.values()].sort(
    (a, b) => b.offs - a.offs || b.incidents - a.incidents || nRepeats(b) - nRepeats(a),
  );
  for (const entry of ranked) {
    const parts = [];
    if (entry.offs >= WATCH_OFFS) {
      let what = `${entry.offs} offs`;
      if (entry.incidents) what += ` and ${entry.incidents} incident${entry.incidents > 1 ? 's' : ''}`;
      parts.push(`${what} this race`);
    }
    for (const issue of Object.keys(entry.repeats).sort()) {
      parts.push(entry.repeats[issue]);
    }
    if (!parts.length) continue;
    items.push({
      title: `${entry.title}: ${parts.join(', ')}`,
      detail: said(entry.said),
      tone: entry.incidents || nRepeats(entry) ? 'warn' : 'muted',
    });
  }
  const control = d(s.race_control);
  const offs = control.offs_in_window;
  const windowLaps = control.offs_window_laps;
  const { incidents } = control;
  if (isNum(offs) && offs > 0 && isNum(windowLaps) && windowLaps > 0) {
    const limit = control.incident_limit;
    let tail = '';
    if (isNum(limit) && isNum(incidents)) tail = `Incidents ${integer(incidents)} of ${integer(limit)}.`;
    else if (isNum(incidents)) tail = `Incidents so far: ${integer(incidents)}x.`;
    const threshold = trackLimitThreshold(events);
    const warnAt = threshold ? `Race control warns at ${threshold}. ` : '';
    items.push({
      title: `Track limits: ${integer(offs)} off${offs !== 1 ? 's' : ''} in the last ${integer(windowLaps)} laps`,
      detail: (warnAt + tail).trim(),
      tone: threshold && offs >= threshold ? 'warn' : 'muted',
    });
  }
  const rank = (t) => ({ bad: 0, warn: 1 }[t] ?? 2);
  items.sort((a, b) => rank(a.tone) - rank(b.tone));
  return items.slice(0, WATCH_LIMIT);
}

/** Why there is no tower or gaps, when the recording has no field data. */
export function fieldNote(state) {
  const caps = d(d(state).capabilities);
  if (caps.session && !caps.standings) {
    return 'No field data in this recording, so no gaps, tower or traffic calls. '
      + 'They appear with live iRacing telemetry.';
  }
  return '';
}

// --- the pitwall column --------------------------------------------------------------

function because(call) {
  if (call.eventType === 'driver_question') {
    const { text } = d(call.payload);
    if (text) return [`Because you asked: "${text}"`, `"${text}"`];
    return ['Because you asked', 'your question'];
  }
  const lap = call.lap != null ? `, lap ${call.lap}` : '';
  const found = place(call.payload);
  const where = found ? ` at ${cornerWords(d(d(call.payload).place))}` : '';
  const title = EVENT_WORDS[call.eventType] || (call.title ? call.title.toLowerCase() : humanise(call.eventType));
  return [`Because: ${title}${where}${lap}`, `${title}${where}`];
}

/** Agents on a call right now, newest first. */
export function working(calls, now = null) {
  const out = [];
  for (const call of [...(calls || [])].reverse()) {
    if (call.status !== 'working') continue;
    const [long, shortWhy] = because(call);
    for (const run of call.runs) {
      if (run.status !== 'working') continue;
      const tools = run.tools.map(toolLabel).join(', ');
      out.push({
        agent: run.agent,
        state: 'thinking',
        because: long,
        becauseShort: shortWhy,
        checked: tools ? `Checked ${tools}` : '',
        elapsedS: isNum(now) && isNum(run.since) ? now - run.since : null,
        callId: call.id,
      });
    }
    const ran = new Set(call.runs.map((r) => r.agent));
    for (const entry of call.agents) {
      if (entry.status === 'took' && !ran.has(entry.agent)) {
        out.push({
          agent: entry.agent,
          state: 'waiting',
          because: long,
          becauseShort: shortWhy,
          checked: '',
          elapsedS: isNum(now) && isNum(call.sessionTime) ? now - call.sessionTime : null,
          callId: call.id,
        });
      }
    }
    for (const line of call.radio) {
      if ((line.status === 'queued' || line.status === 'held') && line.agent && line.text) {
        out.push({
          agent: line.agent,
          state: 'queued for air',
          because: long,
          becauseShort: shortWhy,
          checked: '',
          elapsedS: null,
          callId: call.id,
        });
      }
    }
  }
  return out;
}

/** One chip per agent: [{agent, text, state: working|idle|off}]. */
export function agentChips(calls, status, now = null) {
  const st = d(status);
  const busy = new Set(working(calls, now).map((w) => w.agent));
  const info = {};
  for (const a of st.agents || []) if (a && typeof a === 'object') info[a.name] = a;
  const mounted = Boolean(st.available);
  return AGENTS.map((agent) => {
    const entry = d(info[agent]);
    const off = !mounted || entry.enabled === false || Boolean(entry.disabled_reason);
    let state;
    if (busy.has(agent)) state = 'working';
    else if (off && mounted) state = 'off';
    else state = mounted ? 'idle' : 'off';
    return { agent, text: `${agentName(agent)} ${state}`, state };
  });
}

/** What aired, newest first. */
export function onAir(calls, limit = ON_AIR_LIMIT) {
  const lines = [];
  for (const call of calls || []) {
    const [, shortWhy] = because(call);
    const why = call.eventType === 'driver_question' ? `you asked ${shortWhy}` : shortWhy;
    for (const entry of call.radio) {
      if (!['on_time', 'late'].includes(entry.status) || !entry.text) continue;
      let timing;
      let tone;
      if (entry.status === 'late') {
        timing = isNum(entry.lateByS) ? `${integer(entry.lateByS)} s late` : 'late';
        tone = 'warn';
      } else if (entry.instant) {
        timing = 'instant';
        tone = 'muted';
      } else {
        timing = 'on time';
        tone = 'good';
      }
      const t = isNum(entry.airTime) ? entry.airTime : call.sessionTime;
      lines.push({
        agent: entry.agent,
        name: agentName(entry.agent),
        when: clock(t),
        t: isNum(t) ? t : null,
        timing,
        timingTone: tone,
        because: why,
        text: entry.text,
        callId: call.id,
      });
    }
  }
  const key = (line) => (line.t === null ? -Infinity : line.t);
  lines.sort((a, b) => (key(a) === key(b) ? 0 : key(b) > key(a) ? 1 : -1));
  return lines.slice(0, limit);
}

/** One line for when no agent can run, else "". */
export function agentsOffNote(status) {
  const st = d(status);
  if (st.available) {
    if (st.enabled === false) return 'Agents are muted. Turn them on in Diagnostics → AI controls.';
    if (st.budget_exhausted) return 'The AI budget for this session is used up. Instant calls still air.';
    return '';
  }
  const reason = String(st.reason || 'the agent layer is not mounted').replace(/\.+$/, '');
  return `Agents off: ${reason}. Instant calls and the plan still run.`;
}
