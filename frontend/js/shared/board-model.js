/**
 * The top of the Race page: one instruction, its radio status, and the facts beside it.
 *
 * Pure: no DOM, no socket, no clock. The desktop app runs the same rules in
 * src/rtv/desktop/model/board.py, where each one is explained; both pass the shared golden
 * file tests/fixtures/view_golden/board.json.
 *
 *   board(data, state, calls, sheet, {now, speakingId})   exactly one thing to show
 *   radioLine(call, entry, start, now, speakingId)        where the words of a call are
 *   facts(data, state), cars(state)                       the numbers beside it
 *
 * The words of a driving headline are taken from the call itself, so the page never gives
 * advice nobody gave. What is not known is said, never shown as zero.
 */

import { integer, isNum, num } from '../pitwall/format.js';
import { BLOCK_REASONS, sentence } from './call-model.js';
import { finished, instruction, lapsToStop, planValue } from './now-model.js';
import {
  CAR_EVENTS, FUEL_EVENTS, PLACED, happened, lapAt, offMapName, segmentName, topics, voice,
} from './sheet-model.js';

/** The radio speaks about this many words a second (`pitwall/radio.py`). */
const WORDS_PER_S = 2.5;
/** An answer to the driver's question stays on the board this long (s). */
const ANSWER_S = 60;
/** A car behind this close can attack (s). */
const ATTACK_S = 1;
/** Fuel samples below this: the plan is "still settling". */
const SETTLED_SAMPLES = 3;
/** "The stop is in 3 laps" from this many laps before it. */
const STOP_SOON_LAPS = 4;

const HELD_WORDS = {
  braking: 'You are braking.',
  cornering: 'You are in a corner.',
  straight: 'This one is too short.',
};
/** Voices whose calls about a corner are instructions for the driver. */
const DRIVING_VOICES = ['coach', 'vehicle_engineer', 'race_control'];
const WENT_WRONG = { offtrack: 'ran wide', lockup: 'locked up', wheelspin: 'spun the wheels' };
const ORDINALS = ['', 'First', 'Second', 'Third', 'Fourth', 'Fifth', 'Sixth', 'Seventh', 'Eighth'];
export const HEARD = ['on_time', 'late'];
const QUIET_RADIO = 'Radio quiet, nothing waiting to be said';

const NOT = /\b(?:don.?t|do not|not|never|no need to|stop)\s+(?:\w+\s+)?$/i;
/** What a driving call asks for -> how the headline says it. */
const CUES = [
  [/\bbrak(?:e|ing) (?:(?:a )?(?:touch|bit|little|fraction|tad|much|lot) )?(?:earlier|sooner)\b/gi,
    'brake earlier'],
  [/\bbrak(?:e|ing) (?:(?:a )?(?:touch|bit|little|fraction|tad|much|lot) )?later\b/gi,
    'brake later'],
  [/\b(?:full )?throttle (?:\w+ )?(?:sooner|earlier)\b/gi, 'throttle sooner'],
  [/\bcarry (?:more |the |that )*speed\b/gi, 'carry more speed'],
  [/\bkeep it (?:on the (?:road|track)|clean)\b/gi, 'keep it on the track'],
];

const reversed = (items) => [...(items || [])].reverse();
const laps = (n) => `${integer(n)} lap${integer(n) === '1' ? '' : 's'}`;
const minutes = (s) => `${Math.trunc(s / 60)}:${String(s % 60).padStart(2, '0')}`;

// --- the radio status ----------------------------------------------------------------

/** `[lap, session time]` at which the lap being driven started. */
export function lapStart(state) {
  const last = (state?.laps || []).at(-1);
  return isNum(last?.lap) && isNum(last?.session_time)
    ? [Math.trunc(last.lap) + 1, last.session_time]
    : null;
}

/** `21 seconds into the lap`, `1:22 into the lap`, `on the lap before`. */
export function intoLap(t, start) {
  if (!isNum(t) || !start) return '';
  const s = Math.trunc(t - start[1] + 0.5);
  if (s < 0) return 'on the lap before';
  if (s < 60) return `${s} second${s === 1 ? '' : 's'} into the lap`;
  return `${minutes(s)} into the lap`;
}

/** On the air at this moment: the page is saying it, or its words are not over yet. */
export function isSpeaking(entry, now, speakingId = null) {
  if (speakingId !== null && entry.messageId === speakingId) return true;
  if (!HEARD.includes(entry.status) || !isNum(now) || !isNum(entry.airTime)) return false;
  const since = now - entry.airTime;
  return since >= 0 && since < entry.text.split(/\s+/).filter(Boolean).length / WORDS_PER_S;
}

/** Where the words of one call are: the line under an instruction. */
export function radioLine(call, entry, start = null, now = null, speakingId = null) {
  if (!call || !entry) return '';
  const who = voice(entry.agent);
  const { status } = entry;
  if (status === 'held') {
    return `${who}, waiting for the straight. ${HELD_WORDS[entry.heldReason] || ''}`.trimEnd();
  }
  if (isSpeaking(entry, now, speakingId)) return 'On the radio now';
  if (status === 'queued') return `${who}, next on the radio`;
  if (status === 'withheld') {
    return `${who}: the words failed the fact check, so they were not said`;
  }
  if (!HEARD.includes(status)) {
    return `${who}: the words were out of date before they could be said`;
  }
  if (entry.instant && isNum(entry.airTime) && isNum(call.sessionTime)
    && entry.airTime - call.sessionTime < 2) return 'Said at once';
  const late = status === 'late';
  const into = intoLap(entry.airTime, start);
  return `${who}, ${late ? 'said late' : 'said'}${into && late ? ',' : ''} ${into}`.trimEnd();
}

/** What a call in the making is about: `Speaker's Corner`, `your question`. */
export function about(call) {
  const kind = call.eventType;
  if (kind === 'driver_question') return 'your question';
  if (call.payload?.place?.name) return String(call.payload.place.name);
  if (FUEL_EVENTS.includes(kind) || kind === 'plan_revised') return 'fuel and the stop';
  if (CAR_EVENTS.includes(kind)) return 'the car';
  if (kind === 'flag_change' || kind === 'session_green') return 'the flag';
  return kind === 'lap_completed' ? 'the last lap' : 'what just happened';
}

/** Who is busy on a call nobody has heard yet, newest first; `''` when nobody is. */
export function workingLine(calls, now = null) {
  for (const call of reversed(calls)) {
    if (call.status !== 'working') continue;
    const entry = call.radio.find((r) => ['held', 'queued'].includes(r.status) && r.agent);
    if (entry) return radioLine(call, entry, null, now);
    const busy = call.runs.find((r) => r.status === 'working');
    const who = busy || call.agents.find((a) => a.status === 'took');
    if (!who) continue;
    const refused = busy?.checks.length && !busy.checks.at(-1).ok;
    const what = refused ? 'rewriting a call' : 'working on a call';
    return `${voice(who.agent)} is ${what} about ${about(call)}. Not said yet.`;
  }
  return '';
}

/** The calls that can still be the words for a stop: the strategist's own. */
const stopCalls = (calls) => calls.filter((c) => c.eventType !== 'driver_question'
  && c.agents.some((a) => a.agent === 'strategist' && a.status === 'took'));

function find(calls, callId, messageId) {
  const call = reversed(calls).find((c) => c.id === callId);
  return call ? [call, call.radio.find((r) => r.messageId === messageId) ?? null] : [null, null];
}

/** `. First said at 0:41`: the same voice asked for the same stop earlier this lap. */
function saidBefore(calls, entry, start) {
  if (!start || entry.agent !== 'strategist') return '';
  const times = calls.flatMap((c) => c.radio)
    .filter((r) => r.agent === entry.agent && HEARD.includes(r.status) && isNum(r.airTime)
      && r.airTime >= start[1] && /^[^\w]*box\b/i.test(r.text || ''))
    .map((r) => r.airTime);
  if (times.length < 2) return '';
  return `. First said at ${minutes(Math.trunc(Math.min(...times) - start[1] + 0.5))}`;
}

// --- a driving call ------------------------------------------------------------------

/** The first thing a call asks the driver to do, in three words; `''` if unclear. */
export function cue(text) {
  const said = text || '';
  let first = null;
  for (const [pattern, words] of CUES) {
    for (const m of said.matchAll(pattern)) {
      if (NOT.test(said.slice(0, m.index))) continue;
      if (!first || m.index < first[0]) first = [m.index, words];
      break;
    }
  }
  return first ? first[1] : '';
}

/** The driver has been through that corner again since the call was about it. */
function passed(state, segment, call, heardLap) {
  const { lap, lap_dist_pct: pct } = state.player || {};
  if (!isNum(lap) || !isNum(call.lap)) return true;
  const again = call.lap + 1;
  if (lap < again) return false;
  // Heard only after that next pass (a very late call): it stands for the lap it came on.
  if (heardLap !== null && heardLap > again) return lap > heardLap;
  if (lap > again) return true;
  return Boolean(segment) && isNum(pct) && pct >= segment.to;
}

function why(call, row, lap) {
  const kind = call.eventType === 'recurring_issue' ? call.payload.issue : call.eventType;
  const when = { [lap]: ' this lap', [lap - 1]: ' last lap' }[call.lap] || '';
  const what = WENT_WRONG[kind];
  const text = what ? `You ${what} there${when}.` : `${happened(call)}.`;
  const offs = row?.offs || 0;
  if (kind !== 'offtrack' || offs < 2) return text;
  return `${text} ${ORDINALS[offs] || `${offs}th`} time off there.`;
}

function drivingItem(call, entry, segment, row, lap) {
  const place = call.payload?.place || {};
  const name = offMapName(call) || (segment ? segmentName(segment) : place.name || place.label);
  const asks = cue(entry.text);
  let head;
  let sub;
  if (call.eventType === 'track_limits') {
    head = name && asks ? `${name}: ${asks}` : sentence(asks || 'keep it on the track');
    sub = `${happened(call)}.`;
  } else {
    head = name && asks ? `${name}: ${asks}` : sentence(asks) || name || 'On the radio';
    // Nothing to shorten it to: the words themselves.
    sub = asks ? why(call, row, lap) : entry.text;
  }
  return { head, sub, callId: call.id, messageId: entry.messageId };
}

/**
 * The driving call to act on: `{head, sub, callId, messageId}` or `null`. It stands from
 * the moment its words are ready until the driver has been through that corner again.
 */
export function driving(payload, raceState, calls, sheet = null) {
  const data = payload || {};
  const state = raceState || {};
  const lap = state.player?.lap;
  if (!isNum(lap) || lap < 1 || finished(state)) return null;
  const segments = new Map((data.segments || []).map((s) => [s.id, s]));
  const rows = new Map((sheet?.rows || []).map((r) => [r.id, r]));
  let best = null;
  for (const topic of reversed(topics(data, calls))) {
    const { call, subject } = topic;
    if (isNum(call.lap) && call.lap < lap - 2) break;
    if (!PLACED.includes(call.eventType)) continue;
    for (const entry of reversed(call.radio)) {
      if (!DRIVING_VOICES.includes(entry.agent) || !entry.text) continue;
      if (![...HEARD, 'held', 'queued'].includes(entry.status)) continue;
      const segment = segments.get(subject) || null;
      if (passed(state, segment, call, lapAt(data, entry.airTime))) continue;
      const item = drivingItem(call, entry, segment, rows.get(subject), Math.trunc(lap));
      const asks = Boolean(cue(entry.text));
      if (!best || (asks && !best.asks)) best = { asks, item };
    }
  }
  return best?.item ?? null;
}

// --- nothing to do -------------------------------------------------------------------

/** The change of the planned stop lap made on this lap: `{from, to}`. */
function changedStop(state, lap) {
  for (const revision of reversed(state.plan?.revisions)) {
    if (!isNum(revision.lap) || revision.lap < lap) return null;
    const change = revision.changes?.next_stop_lap;
    if ((revision.accepted ?? true) && change && isNum(change.to)) return change;
  }
  return null;
}

function stopAhead(state, lap, toStop) {
  const fuel = state.fuel || {};
  const add = planValue(state, 'fuel_to_add_l');
  const litres = isNum(add) ? `about ${integer(add)} litres` : '';
  const change = changedStop(state, lap);
  if (change) {
    const short = fuel.margin_laps;
    const parts = [];
    if (isNum(short) && short < 0) {
      parts.push(`You are ${num(-short, 1)} laps of fuel short of the flag.`);
    }
    const settling = isNum(fuel.samples) && fuel.samples < SETTLED_SAMPLES;
    if (litres) parts.push(`Take ${litres}${settling ? ', still settling' : ''}.`);
    const moved = isNum(change.from) ? 'Stop moved to lap' : 'Stop on lap';
    return [`${moved} ${lap + toStop}`, parts.join(' ')];
  }
  const tail = litres ? `, ${litres}` : '';
  if (toStop <= STOP_SOON_LAPS) {
    return ['Nothing to do', `The stop is ${toStop === 1 ? 'next lap' : `in ${toStop} laps`}${tail}.`];
  }
  return ['Nothing to do', `The plan stands: stop on lap ${lap + toStop}${tail}.`];
}

/** The headline and line when there is nothing to do: what the plan is. */
export function quiet(raceState) {
  const state = raceState || {};
  const player = state.player || {};
  const fuel = state.fuel || {};
  if (finished(state)) {
    const pos = player.position;
    const place = isNum(pos) && pos > 0 ? `You finished P${integer(pos)}. ` : '';
    return ['Race over', `${place}After the race shows where the time went.`];
  }
  if (!isNum(player.lap) || player.lap < 1) return ['Nothing to do', 'Waiting for the first lap.'];
  const lap = Math.trunc(player.lap);
  if (![undefined, null, 'race'].includes(state.lifecycle?.session_type)) {
    return ['Nothing to do', 'There is no race plan outside a race.'];
  }
  const { laps_remaining: left, laps_to_finish: finish } = fuel;
  const toGo = isNum(finish) ? Math.ceil(finish) : null;
  if ((toGo !== null && toGo <= 1) || state.flags?.phase === 'white') {
    const fuelText = isNum(left) ? `Fuel for ${num(left, 1)} laps. ` : '';
    return ['Last lap', `${fuelText}Bring it home.`];
  }
  const toStop = lapsToStop(state);
  if (toStop !== null) return stopAhead(state, lap, toStop);
  if (isNum(left) && toGo !== null) {
    if (left < finish) {
      return ['Nothing to do',
        `Fuel for ${num(left, 1)} laps, ${toGo} to go. No stop lap worked out yet.`];
    }
    if (player.stint_start_lap === lap && (planValue(state, 'stops_done') || state.plan?.stops_done)) {
      const aboard = isNum(fuel.level) ? `${integer(fuel.level)} litres on board, enough` : 'Enough';
      return ['No more stops', `${aboard} to finish.`];
    }
    return ['Nothing to do', `${laps(toGo)} to go and fuel for ${num(left, 1)}.`];
  }
  if (!state.capabilities?.fuel) return ['Nothing to do', 'There is no fuel data in this session.'];
  return ['Nothing to do', 'The pit wall is learning your fuel use.'];
}

/** One line for when no AI voice can speak, else `''`. */
export function offNote(status) {
  if (!status) return '';
  if (!status.available) {
    return 'The AI voices are not running. Fixed calls and the race plan still work.';
  }
  if (status.enabled === false) return 'The AI voices are turned off. Fixed calls still come.';
  if (status.budget_exhausted) {
    return `${sentence(BLOCK_REASONS.budget_exhausted)}. Fixed calls still come.`;
  }
  return '';
}

/** The answer to a question the driver asked in the last minute. */
function answerOf(calls, now) {
  const call = reversed(calls).find((c) => c.eventType === 'driver_question');
  const entry = call?.radio.find((r) => HEARD.includes(r.status) && r.text && isNum(r.airTime)
    && isNum(now) && now - r.airTime >= 0 && now - r.airTime < ANSWER_S);
  return entry ? [call, entry] : null;
}

// --- the board -----------------------------------------------------------------------

/** `4 to go`, counting the lap you are on; `last lap` until the flag. */
function toGoText(finish) {
  const n = Math.ceil(finish);
  return n > 1 ? `${n} to go` : 'last lap';
}

function fuelLine(state) {
  const { laps_remaining: left, laps_to_finish: finish } = state.fuel || {};
  if (!isNum(left)) return '';
  return `Fuel for ${num(left, 1)} laps${isNum(finish) ? `, ${toGoText(finish)}` : ''}`;
}

/** The newest call of this lap, or that the radio is quiet. */
function lastSaid(calls, start, now, speakingId) {
  let newest = null;
  for (const call of calls) {
    for (const entry of call.radio) {
      if (!HEARD.includes(entry.status) || !entry.agent || !isNum(entry.airTime)) continue;
      if (!newest || entry.airTime >= newest[1].airTime) newest = [call, entry];
    }
  }
  if (!newest || !start || newest[1].airTime < start[1]) return QUIET_RADIO;
  const line = radioLine(...newest, start, now, speakingId);
  return line === 'Said at once' ? QUIET_RADIO : line;
}

function instructionBoard(state, calls, item, start, now, speakingId) {
  const stop = item.kind === 'stop';
  const inPits = item.head === 'In the pit lane';
  const [call, entry] = find(calls, item.callId, item.messageId);
  let air = radioLine(call, entry, start, now, speakingId);
  if (entry && stop && HEARD.includes(entry.status)) air += saidBefore(calls, entry, start);
  if (!air && inPits) air = QUIET_RADIO;
  else if (!air) {
    // Only a call about this instruction: another one is no news under "Box this lap".
    const mine = stop ? stopCalls(calls) : [call].filter(Boolean);
    air = workingLine(mine, now) || `${stop ? 'From the race plan. ' : ''}Not said on the radio.`;
  }
  let { note } = item;
  if (stop && !note && !inPits && !state.capabilities?.standings) {
    note = 'Where you rejoin is unknown';
  }
  const lines = [item.sub, item.head === 'Box this lap' ? fuelLine(state) : '', note];
  if (item.also) lines.push(`Then: ${item.also[0].toLowerCase()}${item.also.slice(1)}`);
  return {
    kind: item.kind,
    head: item.head,
    sub: lines.filter(Boolean).map((l) => `${l.replace(/\.+$/, '')}.`).join(' '),
    air,
    act: true,
    callId: item.callId,
  };
}

/**
 * `{kind, head, sub, air, act, callId}`. `kind` is safety | stop | driving | quiet | empty
 * (no session: offer to start one); `act` is the blue block, act now.
 */
export function board(data, raceState, callList = null, sheet = null, options = {}) {
  const state = raceState || {};
  const calls = callList || [];
  const speakingId = options.speakingId ?? null;
  const now = isNum(options.now) ? options.now : state.session_time;
  if (!state.capabilities?.session) {
    return {
      kind: 'empty',
      head: 'No race yet',
      sub: 'Replay a race you have recorded, or go live from iRacing.',
      air: '',
      act: false,
      callId: null,
    };
  }
  const start = lapStart(state);
  const item = instruction(state, calls, now);
  if (item) return instructionBoard(state, calls, item, start, now, speakingId);
  const found = driving(data, state, calls, sheet);
  if (found) {
    const [call, entry] = find(calls, found.callId, found.messageId);
    const air = radioLine(call, entry, start, now, speakingId);
    return { kind: 'driving', head: found.head, sub: found.sub, air, act: false, callId: found.callId };
  }
  const [head, sub] = quiet(state);
  const out = { kind: 'quiet', head, sub, air: '', act: false, callId: null };
  const answer = finished(state) ? null : answerOf(calls, now);
  if (answer) {
    const [call, entry] = answer;
    out.sub = `You asked. ${voice(entry.agent)}: \u201c${entry.text}\u201d`;
    out.callId = call.id;
    out.air = radioLine(call, entry, start, now, speakingId);
  }
  out.air = workingLine(calls, now) || out.air || lastSaid(calls, start, now, speakingId);
  return out;
}

// --- the facts -----------------------------------------------------------------------

/** `2:21.0`: a lap time to the tenth. */
export function shortTime(seconds) {
  if (!isNum(seconds) || seconds <= 0) return '';
  const tenths = Math.trunc(seconds * 10 + 0.5);
  return `${Math.trunc(tenths / 600)}:${((tenths % 600) / 10).toFixed(1).padStart(4, '0')}`;
}

/** Position, fuel left and last lap: `[{key, title, value, note}]`. */
export function facts(data, raceState) {
  const state = raceState || {};
  const player = state.player || {};
  const fuel = state.fuel || {};
  const [first] = data?.race || [];
  const { position: pos, lap } = player;
  const known = isNum(pos) && pos > 0;
  const started = known && first && first.lap <= 1 && isNum(first.position);
  const position = {
    key: 'position',
    title: 'Position',
    value: known ? `P${integer(pos)}` : 'Unknown',
    note: started ? `P${integer(first.position)} on lap 1` : '',
  };

  const { laps_remaining: left, laps_to_finish: finish, level } = fuel;
  let value = isNum(level) ? `${num(level, 1)} L` : 'Unknown';
  if (isNum(left)) value = `${num(left, 1)} laps`;
  let note = '';
  if (isNum(finish) && !finished(state)) note = toGoText(finish);
  else if (!isNum(left) && isNum(level)) note = 'learning your use per lap';
  const tank = { key: 'fuel', title: 'Fuel left', value, note };

  const time = shortTime(player.last_lap_time);
  const best = player.best_lap_time;
  note = '';
  if (!time) note = isNum(lap) && lap <= 1 ? 'first lap' : '';
  else if (isNum(best) && best > 0) {
    const gap = player.last_lap_time - best;
    note = gap < 0.001 ? 'your best so far' : `${num(gap, 1)} s off your best`;
  }
  return [position, tank, { key: 'last', title: 'Last lap', value: time || 'None yet', note }];
}

const TREND = { closing: 'getting closer', opening: 'dropping back', steady: 'steady' };

function carText(car, gap, trend, player) {
  if (!car || !isNum(gap)) return { value: car ? 'Unknown' : 'Nobody', note: '', bad: false };
  const note = isNum(car.position) ? [`P${integer(car.position)}`] : [];
  const mine = player.last_lap_time;
  const theirs = car.last_lap_time;
  if (car.on_pit_road) note.push('in the pits');
  else if (trend in TREND) note.push(TREND[trend]);
  else if (isNum(mine) && isNum(theirs) && mine > 0 && theirs > 0 && Math.abs(mine - theirs) >= 0.1) {
    note.push(`${num(Math.abs(mine - theirs), 1)} s ${theirs < mine ? 'quicker' : 'slower'} last lap`);
  }
  return { value: `${num(Math.abs(gap), 1)} s`, note: note.join(', '), bad: false };
}

/**
 * The cars ahead and behind: `{known, ahead, behind, text}`. `trend(idx)` is
 * `GapTrendTracker.trend` of pitwall/view-model.js; `rejoin` the position the strategist's
 * stop simulation gave for a stop now, when there is one.
 */
export function cars(raceState, trend = null, rejoin = null) {
  const state = raceState || {};
  const unknown = (text) => ({ known: false, ahead: null, behind: null, text });
  if (!state.capabilities?.standings) {
    const where = state.session?.source === 'replay' ? 'recording' : 'session';
    return unknown(`No gaps in this ${where}, so where you rejoin is unknown.`);
  }
  const player = state.player || {};
  const field = (state.standings?.cars || []).filter((c) => isNum(c.position))
    .sort((a, b) => a.position - b.position);
  const at = field.findIndex((c) => c.is_player);
  if (at < 0 || !state.standings.gap_basis) {
    return unknown('The gaps come once the cars are up to speed.');
  }
  const me = field[at];
  const [front, back] = [field[at - 1] ?? null, field[at + 1] ?? null];
  const look = (car) => (car && trend ? trend(car.idx) : null);
  const ahead = carText(front, me.gap_ahead, look(front), player);
  const behind = carText(back, me.gap_behind, look(back), player);
  behind.bad = Boolean(back) && isNum(me.gap_behind) && Math.abs(me.gap_behind) < ATTACK_S
    && !back.on_pit_road;
  let text = 'Nobody is close enough to attack.';
  if (isNum(rejoin)) text = `Stop now and you rejoin about P${integer(rejoin)}.`;
  else if (behind.bad) text = 'The car behind is close enough to attack.';
  return { known: true, ahead, behind, text };
}
