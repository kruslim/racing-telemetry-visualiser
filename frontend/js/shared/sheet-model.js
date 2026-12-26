/**
 * The race sheet: problems as rows, laps as columns, sorted by what each one cost.
 *
 * Pure: no DOM, no socket, no clock. The desktop app runs a Python port of this module
 * (src/rtv/desktop/model/sheet.py), where every rule is explained; both pass the shared
 * golden file tests/fixtures/view_golden/sheet.json.
 *
 * Input is the payload of `GET /sessions/{id}/race-sheet` and the calls of the same run
 * (`build` in call-model.js). `lap` is the lap the car is on; laps after it are not looked
 * at even when the recording has them. `null` means the race is over.
 *
 *   build(data, calls, lap)            the sheet: lap header, pace line, rows of cells
 *   rounds(data, calls, subject, lap)  one row's story, lap by lap
 *   ledger(data, lap)                  where the time went, against every lap at your best
 *   verdicts(data, calls)              did the pit wall help, per subject
 *   happened(call)                     one call's trigger as a readable sentence
 */

import {
  cornerTitle, cornerWords, humanise, integer, isNum, lapTime, num,
} from '../pitwall/format.js';
import { BLOCK_REASONS, sentence } from './call-model.js';

export const FUEL = 'fuel';
export const CAR = 'car';
/** Time lost on one lap that counts as a problem (s); printed to a tenth it reads 0.5. */
export const LOSS_S = 0.45;
/** A bigger loss fills more of the cell, up to this much above `LOSS_S` (s). */
const FULL_AT_S = 1.65;
/** A total below this is "no time lost" (s). */
export const COST_S = 0.25;
/** A row with nothing marked on it is still shown when it cost this much in total (s). */
const BIG_COST_S = 1.0;
/** "Told" this often about something that cost under `BIG_COST_S` is too much talk. */
const TALK_CALLS = 4;
/** Laps after the last call needed before saying whether it helped. */
const JUDGE_LAPS = 2;
/** Dots drawn in one cell at most. */
const MAX_DOTS = 3;

export const PLACED = ['offtrack', 'incident', 'lockup', 'recurring_issue', 'track_limits'];
export const FUEL_EVENTS = [
  'fuel_margin_low',
  'fuel_critical',
  'pit_window_open',
  'pit_window_closing',
  'pit_entry',
  'pit_exit',
];
export const CAR_EVENTS = ['tyre_out_of_band', 'car_health_warning'];
const VOICE_SUBJECT = { strategist: FUEL, vehicle_engineer: CAR };
const WHEELS = { LF: 'Front left', RF: 'Front right', LR: 'Rear left', RR: 'Rear right' };
export const ISSUES = { offtrack: 'Ran wide', lockup: 'Locked up', wheelspin: 'Spun the wheels' };
const KINDS = Object.keys(ISSUES);
/** Words of a call that say which mistake it is about, when its event does not. */
const MISTAKE_WORDS = {
  lockup: /\block(?:s|ed|ing|ups?)?\b/i,
  wheelspin: /\b(?:wheel ?)?spin(?:s|ning)?\b/i,
};
/** Whose silence is worth explaining: the agent a subject belongs to; corners are the coach's. */
const OWNERS = { [FUEL]: 'strategist', [CAR]: 'vehicle_engineer' };
export const NO_RULE = 'No rule was watching for this, so no engineer was asked';

// --- small helpers -------------------------------------------------------------------

export const plural = (n, word) => `${n} ${word}${n === 1 ? '' : 's'}`;
const times = (n) => plural(n, 'time');
const sum = (values) => values.reduce((a, v) => a + v, 0);
export const list = (items) =>
  items.length === 1 ? items[0] : `${items.slice(0, -1).join(', ')} and ${items.at(-1)}`;
const size = (delta) => (isNum(delta) ? Math.trunc(delta) : 1);

/** The name a driver knows an agent by: `vehicle_engineer` -> `Engineer`. */
export function voice(agent) {
  if (agent === 'vehicle_engineer') return 'Engineer';
  return agent ? sentence(humanise(agent)) : 'Pit wall';
}

/** `Campus`, `After Honda corner`, `Run to Chicane`, `Run to the line`. */
export function segmentName(segment) {
  if (segment.kind === 'corner') return cornerTitle(segment);
  return `Run to ${segment.label ? cornerWords(segment) : 'the line'}`;
}

/**
 * `Blanchimont`: a named place the corner map has no corner for. The radio says that name,
 * but its row is the run it lies on ("Run to Chicane").
 */
export function offMapName(call) {
  const place = call.payload?.place;
  return place?.off_map && place.name ? String(place.name) : null;
}

/** The id of the part of the track a lap fraction lies in. */
export function segmentAt(data, pct) {
  if (!isNum(pct)) return null;
  const at = ((pct % 1) + 1) % 1;
  return (data.segments || []).find((s) => s.from <= at && at < s.to)?.id ?? null;
}

/** Lower-case words between single spaces, so a name is found whatever its quotes. */
function words(text) {
  const out = String(text || '').toLowerCase().replace(/[^\p{L}\p{N}]+/gu, ' ').trim();
  return ` ${out} `;
}

/** The first corner a radio call names, by name, by its named neighbour or by label. */
export function segmentInText(data, text) {
  const said = words(text);
  let best = null;
  for (const s of data.segments || []) {
    if (s.kind !== 'corner') continue;
    for (const name of [s.name, s.near, s.label]) {
      const at = name ? said.indexOf(words(name)) : -1;
      if (at >= 0 && (best === null || at < best[0])) best = [at, s.id];
    }
  }
  return best ? best[1] : null;
}

/** The lap that was being driven at a session time. */
export function lapAt(data, t) {
  if (!isNum(t)) return null;
  let out = null;
  for (const r of data.laps || []) {
    if (!isNum(r.start_s) || r.start_s > t) continue;
    out = isNum(r.time_s) && t >= r.start_s + r.time_s ? r.lap + 1 : r.lap;
  }
  return out;
}

// --- what a call is about ------------------------------------------------------------

function eventSubject(data, call, lastOff) {
  if (call.eventType === 'track_limits') return lastOff;
  if (PLACED.includes(call.eventType)) {
    const at = call.payload?.place?.lap_dist_pct;
    return segmentAt(data, isNum(at) ? at : call.payload?.lap_dist_pct);
  }
  if (FUEL_EVENTS.includes(call.eventType)) return FUEL;
  if (CAR_EVENTS.includes(call.eventType)) return CAR;
  return null;
}

/** The driving mistake an event is: `offtrack`, `lockup`, `wheelspin` or `null`. */
function mistake(call) {
  let kind = call.eventType;
  if (kind === 'recurring_issue') kind = call.payload?.issue;
  else if (kind === 'track_limits') kind = 'offtrack';
  return KINDS.includes(kind) ? kind : null;
}

/** The mistakes a radio call is about: its event's, and the ones its words name. */
function mistakesOf(call, text) {
  const own = mistake(call);
  return KINDS.filter((k) => k === own || MISTAKE_WORDS[k]?.test(text || ''));
}

/** Every call with the subject of its event and of each thing said about it. `advice` is
 * false for a fixed read-out ("Incident, 1 of 17"), which asks for nothing. */
export function topics(data, calls) {
  const out = [];
  let lastOff = null;
  for (const call of calls || []) {
    const subject = eventSubject(data, call, lastOff);
    if (call.eventType === 'offtrack') lastOff = subject;
    const said = [];
    for (const r of call.radio) {
      if (!['on_time', 'late'].includes(r.status) || r.agent === 'spotter') continue;
      const about = (PLACED.includes(call.eventType) ? subject : null)
        || VOICE_SUBJECT[r.agent] || segmentInText(data, r.text);
      said.push({
        messageId: r.messageId,
        subject: about,
        lap: lapAt(data, r.airTime) ?? call.lap,
        aired: r.airTime,
        agent: r.agent,
        text: r.text,
        status: r.status,
        lateByS: r.lateByS,
        advice: !r.instant,
        mistakes: mistakesOf(call, r.text),
      });
    }
    out.push({ call, subject, lap: call.lap, said });
  }
  return out;
}

/**
 * The laps a mistake of these kinds was made on one part of the track: Map(lap -> [kind]).
 * Every single lock-up and wheelspin counts, also the ones that cost no time.
 */
export function repeats(data, topicList, subject, kinds) {
  const out = new Map();
  for (const { call, lap } of topicList) {
    const kind = call.eventType;
    if (!kinds.includes(kind) || !lap) continue;
    const at = call.payload?.place?.lap_dist_pct;
    if (segmentAt(data, isNum(at) ? at : call.payload?.lap_dist_pct) !== subject) continue;
    if (!out.has(lap)) out.set(lap, []);
    if (!out.get(lap).includes(kind)) out.get(lap).push(kind);
  }
  return out;
}

/** Where every off of a run was, when that place has a name of its own. */
function offPlace(topicList, subject, lap) {
  const names = new Set(topicList
    .filter((t) => t.subject === subject && t.call.eventType === 'offtrack' && t.lap
      && until(lap, t.lap))
    .map((t) => offMapName(t.call)));
  return names.size === 1 ? [...names][0] : null;
}

// --- the laps ------------------------------------------------------------------------

const until = (lap, n) => lap === null || n <= lap;

/** The finished laps with a time, as far as the lap shown. */
function knownLaps(data, lap) {
  return (data.laps || []).filter((r) => isNum(r.time_s) && (lap === null || r.lap < lap));
}

/** The fastest clean lap so far. */
export function bestLap(data, lap = null) {
  let best = null;
  for (const r of knownLaps(data, lap)) {
    if (r.kind === 'clean' && (best === null || r.time_s < best.time_s)) best = r;
  }
  return best;
}

/** Seconds lost to the best lap so far: segment id -> Map(lap -> seconds). */
export function lossesOf(data, lap) {
  const segments = data.segments || [];
  const out = new Map(segments.map((s) => [s.id, new Map()]));
  const best = bestLap(data, lap);
  if (!best?.split) return out;
  for (const r of knownLaps(data, lap)) {
    if (r.kind !== 'clean' || !r.split) continue;
    segments.forEach((s, i) => out.get(s.id).set(r.lap, r.split[i] - best.split[i]));
  }
  return out;
}

const raceRow = (data, lap) => (data.race || []).filter((r) => until(lap, r.lap)).at(-1) ?? null;
const stopLaps = (data, lap) => knownLaps(data, lap).filter((r) => r.kind === 'in').map((r) => r.lap);

/** Laps you could stop on, one `{from, to, stopLap}` per stop. */
function windowsOf(data, lap) {
  const kinds = new Map((data.laps || []).map((r) => [r.lap, r.kind]));
  const out = [];
  let joined = false;
  for (const r of data.race || []) {
    if (!until(lap, r.lap)) break;
    if (!isNum(r.stop_lap) || !r.window) {
      joined = false;
      continue;
    }
    if (joined && kinds.get(r.lap) !== 'out') {
      out.at(-1).to = r.window[1];
      out.at(-1).stopLap = r.stop_lap;
    } else {
      out.push({ from: r.window[0], to: r.window[1], stopLap: r.stop_lap });
    }
    joined = true;
  }
  return out;
}

/** The lap of the stop still to make; a stop that is overdue is due now. */
function plannedStop(data, lap) {
  const row = raceRow(data, lap);
  if (lap === null || !isNum(row?.stop_lap) || stopLaps(data, lap).includes(lap - 1)) return null;
  return Math.max(row.stop_lap, lap);
}

/** Lap 1 to the last lap known or expected. */
function columnsOf(data, lap, windows) {
  let last = Math.max(0, ...(data.laps || []).filter((r) => isNum(r.time_s)).map((r) => r.lap));
  if (lap !== null) {
    last = Math.max(last, lap, raceRow(data, lap)?.laps_total || 0, windows.at(-1)?.to || 0);
  }
  return Array.from({ length: last }, (_, i) => i + 1);
}

/** A lap's gap in a narrow cell: `+0.4`, `+23`, `best`. */
const behindText = (s) => (s < 0.001 ? 'best' : `+${num(s, s >= 10 ? 0 : 1)}`);

// --- the sheet -----------------------------------------------------------------------

/** How often the pit wall spoke about a subject, per lap. */
function toldPerLap(topicList, subject, lap) {
  const out = new Map();
  for (const t of topicList) {
    for (const s of t.said) {
      if (s.subject !== subject || !isNum(s.lap) || s.lap < 1 || !until(lap, s.lap)) continue;
      out.set(s.lap, (out.get(s.lap) || 0) + 1);
    }
  }
  return out;
}

/** Offs (one each) or incident points (their size) of a subject, per lap. */
function countPerLap(topicList, subject, lap, event) {
  const out = new Map();
  for (const t of topicList) {
    if (t.subject !== subject || t.call.eventType !== event || !t.lap || !until(lap, t.lap)) continue;
    const n = event === 'incident' ? size(t.call.payload?.delta) : 1;
    out.set(t.lap, (out.get(t.lap) || 0) + n);
  }
  return out;
}

const toldText = (told, nothing) => (told ? `told ${times(told)}` : nothing);

function fuelWords(data, lap, windows, told) {
  const said = toldText(told, 'nothing said yet');
  const row = raceRow(data, lap);
  if (lap === null) {
    const stops = stopLaps(data, lap);
    if (stops.length) return [`Stopped on lap ${list(stops.map(String))}`, said];
    return [row ? 'No stop made' : 'No fuel data', said];
  }
  const planned = plannedStop(data, lap);
  if (planned !== null) {
    const sub = windows.length ? `latest lap ${windows.at(-1).to}, ${said}` : said;
    return [planned === lap ? 'Box now' : `Stop on lap ${planned}`, sub];
  }
  if (!isNum(row?.fuel_laps)) return ['Learning', said];
  const toGo = isNum(row.laps_total) ? row.laps_total - row.lap : null;
  if (toGo !== null && row.fuel_laps >= toGo) return ['Enough to finish', said];
  return [`Fuel for ${num(row.fuel_laps, 1)} laps`, said];
}

function carWords(topicList, lap, told) {
  const warnings = topicList.filter(
    (t) => t.subject === CAR && CAR_EVENTS.includes(t.call.eventType)
      && (!isNum(t.lap) || until(lap, t.lap)),
  ).length;
  return [
    warnings ? plural(warnings, 'warning') : 'No warnings',
    toldText(told, 'nothing said yet'),
  ];
}

function bandAt(windows, lap) {
  const w = windows.find((x) => x.from <= lap && lap <= x.to);
  if (!w) return '';
  if (w.from === w.to) return 'only';
  if (lap === w.from) return 'start';
  return lap === w.to ? 'end' : 'mid';
}

const newCell = (lap, shown, told) => ({
  lap,
  current: lap === shown,
  mark: '',
  tone: '', // loss | off | stop | planned
  size: 0, // how much of a loss cell is filled, 0 to 1
  band: '', // start | mid | end | only: a lap you can stop on
  dots: Math.min(told.get(lap) || 0, MAX_DOTS),
  told: told.get(lap) || 0,
});

/** The race sheet as it stands on `lap` (`null`: after the race). */
export function build(payload, calls = null, shownLap = null) {
  const data = payload || {};
  const lap = shownLap ?? null;
  const topicList = topics(data, calls);
  const windows = windowsOf(data, lap);
  const columns = columnsOf(data, lap, windows);
  const known = new Map(knownLaps(data, lap).map((r) => [r.lap, r]));
  const best = bestLap(data, lap);
  const stops = stopLaps(data, lap);
  const planned = plannedStop(data, lap);
  const losses = lossesOf(data, lap);

  const points = [];
  let total = 0;
  const laps = columns.map((n) => {
    const r = known.get(n);
    const behind = r && best ? r.time_s - best.time_s : null;
    if (behind !== null) {
      total += behind;
      points.push({ lap: n, lost: total });
    }
    return {
      lap: n,
      current: n === lap,
      known: Boolean(r),
      kind: r?.kind ?? null,
      timeS: r?.time_s ?? null,
      behind: behind === null ? '' : behindText(behind),
    };
  });

  const newRow = (id, kind, name, told) => ({
    id,
    kind,
    name,
    cost: null,
    offs: 0,
    offPlace: null, // "Blanchimont": the named place of those offs, when not the row's own
    points: 0,
    told: sum([...told.values()]),
    head: '',
    sub: '',
    cells: columns.map((n) => newCell(n, lap, told)),
  });

  const fuel = newRow(FUEL, FUEL, 'Fuel and stop', toldPerLap(topicList, FUEL, lap));
  [fuel.head, fuel.sub] = fuelWords(data, lap, windows, fuel.told);
  for (const c of fuel.cells) {
    c.band = bandAt(windows, c.lap);
    if (stops.includes(c.lap) || c.lap === planned) {
      c.mark = 'stop';
      c.tone = !stops.includes(c.lap) && c.lap !== lap ? 'planned' : 'stop';
    }
  }

  const shown = [];
  const quiet = [];
  for (const s of data.segments || []) {
    const lost = losses.get(s.id);
    const offs = countPerLap(topicList, s.id, lap, 'offtrack');
    const hits = countPerLap(topicList, s.id, lap, 'incident');
    const r = newRow(s.id, s.kind, segmentName(s), toldPerLap(topicList, s.id, lap));
    r.cost = sum([...lost.values()]);
    r.offs = sum([...offs.values()]);
    r.offPlace = offPlace(topicList, s.id, lap);
    r.points = sum([...hits.values()]);
    const slow = sum([...lost.values()].filter((v) => v >= LOSS_S));
    for (const c of r.cells) {
      const v = lost.get(c.lap);
      if (v !== undefined && v >= LOSS_S) {
        c.mark = `+${num(v, 1)}`;
        c.tone = 'loss';
        c.size = Math.min(1, (v - LOSS_S) / FULL_AT_S);
      } else if (offs.get(c.lap)) {
        c.mark = 'off';
        c.tone = 'off';
      }
    }
    if (best === null) r.head = 'Not timed yet';
    else if (r.cost >= COST_S) r.head = `${num(r.cost, 1)} s lost`;
    // Quicker than the best lap there on some of the others.
    else r.head = slow ? `${num(slow, 1)} s lost, won back` : 'No time lost';
    const parts = [];
    if (r.offs) parts.push(plural(r.offs, 'off') + (r.offPlace ? ` at ${r.offPlace}` : ''));
    if (r.points) parts.push(plural(r.points, 'point'));
    parts.push(toldText(r.told, 'never told'));
    r.sub = parts.join(', ');
    if (r.cells.some((c) => c.tone || c.dots) || r.points || r.cost >= BIG_COST_S) shown.push(r);
    else quiet.push({ id: r.id, name: r.name, cost: r.cost });
  }
  shown.sort((a, b) => b.cost - a.cost);

  const car = newRow(CAR, CAR, 'Tyres and car', toldPerLap(topicList, CAR, lap));
  [car.head, car.sub] = carWords(topicList, lap, car.told);

  return {
    lap,
    lapCount: columns.length,
    best: best ? { lap: best.lap, time: lapTime(best.time_s) } : null,
    laps,
    pace: {
      points,
      total: points.length ? total : null,
      label: points.length ? `${num(total, 1)} s` : 'None yet',
    },
    rows: [fuel, ...shown, car],
    quiet,
    quietText: best ? quietText(quiet) : '',
    notes: [...(data.notes || [])],
  };
}

function quietText(quiet) {
  if (!quiet.length) return '';
  const names = quiet.map((q) => (q.cost >= COST_S ? `${q.name} ${num(q.cost, 1)} s` : q.name));
  return `No problems at ${list(names)}`;
}

// --- sentences -----------------------------------------------------------------------

function measureText(call) {
  const p = call.payload || {};
  const wheel = WHEELS[p.corner || ''];
  const measure = String(p.measure || '');
  if (call.eventType === 'tyre_out_of_band') {
    const what = measure.includes('pressure') ? 'pressure' : 'temperature';
    const who = wheel ? `${wheel} tyre ${what}` : `Tyre ${what}`;
    if (measure.includes('trend') && isNum(p.value)) {
      const way = p.value >= 0 ? 'rising' : 'falling';
      const unit = what === 'pressure' ? 'kPa' : 'degrees';
      return `${who} ${way} ${num(Math.abs(p.value), 1)} ${unit} a lap`;
    }
    return `${who} out of range`;
  }
  if (measure === 'engine_warning') return 'Engine warning light on';
  return measure ? `${sentence(humanise(measure))} out of range` : 'Car warning';
}

/** What set a call off, as one readable sentence without its full stop. */
export function happened(call) {
  const p = call.payload || {};
  const kind = call.eventType;
  const inLaps = isNum(p.window_laps) ? `in ${plural(p.window_laps, 'lap')}` : '';
  if (kind === 'driver_question') return p.text ? `You asked: ${p.text}` : 'You asked a question';
  if (kind === 'offtrack') return 'Ran wide';
  if (kind === 'incident') return plural(size(p.delta), 'incident point');
  if (kind === 'lockup') return 'Locked up';
  if (kind === 'wheelspin') return 'Spun the wheels';
  if (kind === 'recurring_issue') {
    const what = ISSUES[p.issue || ''] || sentence(humanise(p.issue || 'problem'));
    if (isNum(p.occurrences) && inLaps) return `${what} ${times(p.occurrences)} ${inLaps}`;
    return `${what} again`;
  }
  if (kind === 'track_limits') {
    return isNum(p.offs) && inLaps ? `${plural(p.offs, 'off')} ${inLaps}` : 'Track limits';
  }
  if (kind === 'fuel_margin_low' && isNum(p.margin_laps)) {
    if (p.margin_laps < 0) return `${num(-p.margin_laps, 1)} laps of fuel short of the flag`;
    return `Only ${num(p.margin_laps, 1)} laps of fuel to spare`;
  }
  if (['fuel_critical', 'pit_window_closing'].includes(kind) && isNum(p.laps_remaining)) {
    return `Fuel for ${num(p.laps_remaining, 1)} laps left`;
  }
  if (kind === 'pit_window_open') return 'You can stop from this lap on';
  if (kind === 'pit_entry') return 'Came in to the pits';
  if (kind === 'pit_exit') {
    return isNum(p.fuel) ? `Left the pits with ${integer(p.fuel)} litres` : 'Left the pits';
  }
  if (kind === 'stint_start') return 'Started a new stint';
  if (kind === 'stint_lap_milestone' && isNum(p.laps_on_tyres)) {
    return `${plural(p.laps_on_tyres, 'lap')} on these tyres`;
  }
  if (kind === 'plan_revised') return 'The race plan changed';
  if (kind === 'flag_change') {
    if (p.to === 'green') return p.from === 'yellow' ? 'Yellow flag cleared' : 'Green flag';
    if (p.to === 'white') return 'Last lap';
    return p.to ? `${sentence(humanise(p.to))} flag` : 'Flag changed';
  }
  if (kind === 'lap_completed' && isNum(p.lap)) return `Finished lap ${p.lap}`;
  if (kind === 'personal_best') return 'Your best lap so far';
  if (CAR_EVENTS.includes(kind)) return measureText(call);
  return call.title;
}

/** Why nobody spoke about an event. */
export function heldBack(call, topicList) {
  if (call.status === 'working') return 'The pit wall is working on it';
  const told = call.agents.find((a) => a.reason === 'already_told');
  if (told) return `The ${voice(told.agent).toLowerCase()} had already told you about this`;
  const subject = topicList.find((t) => t.call === call)?.subject;
  const owner = OWNERS[subject] || 'coach';
  for (const a of call.agents) {
    const who = voice(a.agent).toLowerCase();
    if (a.status === 'skipped' && a.reason === 'cooldown') {
      const now = call.sessionTime;
      const spoke = topicList
        .flatMap((t) => t.said)
        .filter((s) => s.agent === a.agent && isNum(s.aired) && isNum(now) && s.aired <= now)
        .at(-1)?.aired;
      if (spoke === undefined) return `Held back. The ${who} was busy with another call`;
      const ago = Math.trunc(now - spoke + 0.5);
      return `Held back. The ${who} had spoken ${plural(ago, 'second')} earlier`;
    }
    if (a.status === 'skipped' && a.agent === owner) {
      if (a.reason === 'disabled') return `The ${who} is turned off`;
      if (a.reason === 'roster') return `The ${who} is not on for this session`;
    }
    if (a.status === 'dropped') return `Held back. The ${who} answered something newer instead`;
  }
  if (call.blocked) return sentence(BLOCK_REASONS[call.blocked] || humanise(call.blocked));
  if (call.radio.some((r) => r.status === 'withheld')) {
    return 'An answer was written but failed the fact check, so it was not said';
  }
  if (call.radio.some((r) => ['dropped', 'superseded'].includes(r.status))) {
    return 'An answer was written but was out of date before it could be said';
  }
  if (call.runs.length) return 'The pit wall looked at it and had nothing to add';
  if (FUEL_EVENTS.includes(call.eventType)) return 'Nothing needed saying';
  return 'No engineer was asked';
}

/** One row's story, one entry per lap: `[{lap, saw, said, silent, callId}]`. */
export function rounds(payload, calls, subject, shownLap = null) {
  const data = payload || {};
  const lap = shownLap ?? null;
  const topicList = topics(data, calls);
  const byLap = new Map();
  const entry = (n) => {
    if (!byLap.has(n)) {
      byLap.set(n, {
        offs: 0, at: new Set(), points: 0, saw: [], said: [], silent: [], call: null, lost: null,
      });
    }
    return byLap.get(n);
  };

  for (const t of topicList) {
    const { call, lap: n } = t;
    if (!isNum(n) || n < 1 || !until(lap, n)) continue;
    const said = t.said.filter(
      (s) => s.subject === subject && (!isNum(s.lap) || until(lap, s.lap)),
    );
    if (t.subject !== subject && !said.length) continue;
    const e = entry(n);
    if (call.eventType === 'offtrack') {
      e.offs += 1;
      e.at.add(offMapName(call));
    } else if (call.eventType === 'incident') e.points += size(call.payload?.delta);
    else if (!['recurring_issue', 'track_limits'].includes(call.eventType) || !e.offs) {
      const text = happened(call);
      if (!e.saw.includes(text)) e.saw.push(text);
    }
    for (const s of said) e.said.push({ ...s, who: voice(s.agent), callId: call.id });
    if (!said.length && !['incident', 'track_limits', 'recurring_issue'].includes(call.eventType)) {
      e.silent.push(heldBack(call, topicList));
    }
    if (!e.call || (said.length && !e.call.spoke)) e.call = { id: call.id, spoke: said.length > 0 };
  }
  for (const [n, v] of lossesOf(data, lap).get(subject) || []) {
    if (v >= LOSS_S) entry(n).lost = v;
  }

  return [...byLap.keys()].sort((a, b) => a - b).map((n) => {
    const e = byLap.get(n);
    const saw = [];
    if (e.offs) {
      const at = e.at.size === 1 ? [...e.at][0] : null;
      saw.push((e.offs === 1 ? 'ran wide' : `ran wide ${times(e.offs)}`) + (at ? ` at ${at}` : ''));
    }
    if (e.lost !== null) saw.push(`lost ${num(e.lost, 1)} s`);
    if (e.points) saw.push(plural(e.points, 'incident point'));
    const first = saw.length ? [sentence(saw.join(', '))] : [];
    return {
      lap: n,
      saw: [...first, ...e.saw].join('. '),
      said: e.said,
      silent: e.said.length ? '' : e.silent[0] || NO_RULE,
      callId: e.call?.id ?? null,
    };
  });
}

// --- after the race ------------------------------------------------------------------

/** Where the time went, against driving every lap at your best; the parts add up. */
export function ledger(payload, shownLap = null, top = 3) {
  const data = payload || {};
  const lap = shownLap ?? null;
  const best = bestLap(data, lap);
  if (!best) return null;
  const laps = knownLaps(data, lap);
  const behind = (rows) => sum(rows.map((r) => r.time_s - best.time_s));
  const total = behind(laps);
  const parts = [];
  const add = (id, name, kinds) => {
    const rows = laps.filter((r) => kinds.includes(r.kind));
    if (rows.length) parts.push({ id, kind: id, name, seconds: behind(rows) });
  };
  add('stop', stopLaps(data, lap).length <= 1 ? 'Pit stop' : 'Pit stops', ['in', 'out']);
  add('start', 'Lap 1', ['start']);
  add('caution', 'Caution laps', ['caution']);
  const losses = lossesOf(data, lap);
  const costs = (data.segments || []).map((s) => ({
    id: s.id,
    kind: s.kind,
    name: segmentName(s),
    seconds: sum([...losses.get(s.id).values()]),
  }));
  costs.sort((a, b) => b.seconds - a.seconds);
  parts.push(...costs.slice(0, top).filter((c) => c.seconds >= COST_S));
  const rest = total - sum(parts.map((p) => p.seconds));
  parts.push({ id: 'rest', kind: 'rest', name: 'The rest', seconds: rest });
  return {
    total,
    laps: laps.length,
    best: { lap: best.lap, time: lapTime(best.time_s) },
    parts,
  };
}

function verdictOf(row, what, verdict, tone) {
  return {
    id: row.id,
    name: row.name,
    told: row.told,
    toldText: ['Never', 'Once', 'Twice'][row.told] || times(row.told),
    what,
    verdict,
    tone, // good | bad | muted
  };
}

function fuelVerdict(data, row) {
  const end = raceRow(data, null);
  if (!row.told || !end) return null;
  const stops = stopLaps(data, null);
  const did = stops.length ? `You stopped on lap ${list(stops.map(String))}` : 'You made no stop';
  if (!end.finished || !isNum(end.fuel_laps)) {
    return verdictOf(row, did, 'Too early to tell', 'muted');
  }
  const spare = num(end.fuel_laps, 1);
  return verdictOf(row, `${did} and finished with fuel for ${spare} more laps`, 'Worked', 'good');
}

/** One part of the track; the rules, in order, are in the Python port's docstring. */
function cornerVerdict(data, row, lost, topicList) {
  const columns = new Set(row.cells.map((c) => c.lap));
  const advice = topicList.flatMap((t) => t.said)
    .filter((s) => s.subject === row.id && s.advice && columns.has(s.lap));
  const toldLaps = advice.map((s) => s.lap).sort((a, b) => a - b);
  if (!toldLaps.length) {
    if (row.cost < BIG_COST_S) return null;
    const what = `Cost ${num(row.cost, 1)} s and nobody ${row.told ? 'gave advice' : 'said a word'}`;
    return verdictOf(row, what, 'Missed', 'bad');
  }
  const first = toldLaps[0];
  const last = toldLaps.at(-1);
  const before = sum([...lost].filter(([n, v]) => n < first && v > 0).map(([, v]) => v));
  if (before >= BIG_COST_S) {
    const what = `${num(before, 1)} s was gone before the first advice, on lap ${first}`;
    return verdictOf(row, what, 'Missed', 'bad');
  }
  const kinds = KINDS.filter((k) => advice.some((s) => s.mistakes.includes(k)));
  const made = repeats(data, topicList, row.id, kinds);
  const trouble = row.cells.filter((c) => c.tone || made.has(c.lap)).map((c) => c.lap);
  if (row.told >= TALK_CALLS && row.cost < BIG_COST_S) {
    const again = trouble.filter((n) => n > first).length;
    const dear = row.cost >= COST_S;
    const cost = dear ? `It cost ${num(row.cost, 1)} s` : 'It cost no time in all';
    const points = plural(row.points, 'incident point');
    const also = row.points ? `${dear ? ' and' : ', only'} ${points}` : '';
    const did = again ? `Went wrong on ${plural(again, 'more lap')}` : 'Did not happen again';
    return verdictOf(row, `${did}. ${cost}${also}`, 'Too much talk', 'bad');
  }
  const after = [...lost.keys()].filter((n) => n > last).length;
  if (after < JUDGE_LAPS) {
    return verdictOf(row, 'Not enough laps after the last advice', 'Too early to tell', 'muted');
  }
  const again = trouble.filter((n) => n > last);
  if (!again.length) {
    // Another mistake there does not undo the advice, but it is not "no problem" either.
    const rest = repeats(data, topicList, row.id, KINDS.filter((k) => !kinds.includes(k)));
    let fine = 'No problem';
    if ([...rest.keys()].some((n) => n > last && columns.has(n))) {
      fine = kinds.length ? 'It did not happen again' : 'No time lost';
    }
    const what = `${fine} on the ${plural(after, 'lap')} after the last advice`;
    return verdictOf(row, what, 'Worked', 'good');
  }
  const same = kinds.find((k) => again.every((n) => made.get(n)?.includes(k)));
  const what = `${same ? ISSUES[same] : 'Went wrong'} again on ${plural(again.length, 'lap')} `
    + 'after the last advice';
  return verdictOf(row, what, 'No change', 'bad');
}

/** Did the pit wall help? One line per subject, for a finished race. */
export function verdicts(payload, calls) {
  const data = payload || {};
  if (!bestLap(data)) return [];
  const losses = lossesOf(data, null);
  const topicList = topics(data, calls);
  const out = [];
  for (const row of build(data, calls).rows) {
    if (row.kind === CAR) continue; // nothing measured says whether tyre advice changed anything
    const found = row.kind === FUEL ? fuelVerdict(data, row)
      : cornerVerdict(data, row, losses.get(row.id), topicList);
    if (found) out.push(found);
  }
  return out;
}
