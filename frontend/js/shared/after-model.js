/**
 * After the race: the result in one line, where the time went, what to work on.
 *
 * Pure templates over the race sheet (sheet-model.js) and the run's summary
 * (`GET /sessions/{id}/summary`); nothing here is a model's opinion. The desktop app runs
 * the same rules in src/rtv/desktop/model/after.py; both pass the shared golden file
 * tests/fixtures/view_golden/after.json.
 */

import { isNum, lapTime, num } from '../pitwall/format.js';
import { sentence, summary as callSummary } from './call-model.js';
import {
  COST_S, LOSS_S, bestLap, build, ledger, list, lossesOf, plural, verdicts,
} from './sheet-model.js';

/** Laps that cost `LOSS_S` or more hold at least this share of a part's loss: mistakes. */
const MISTAKE_SHARE = 0.8;
/** At least this share of the laps lost something: it is a habit, not a mistake. */
const HABIT_SHARE = 0.7;
/** A lap that lost at least this much counts towards the habit (s). */
const HABIT_S = 0.05;
/** Parts of the track the time is shown for by name. */
const TOP = 3;

const sum = (values) => values.reduce((a, v) => a + v, 0);

function median(values) {
  const sorted = [...values].sort((a, b) => a - b);
  const mid = sorted.length >> 1;
  return sorted.length % 2 ? sorted[mid] : (sorted[mid - 1] + sorted[mid]) / 2;
}

const place = (value) => (isNum(value) && value >= 1 ? `P${Math.trunc(value)}` : null);

/** Start and finish; the sheet's first and last lap when there is no summary. */
function positions(data, summary) {
  const race = (data.race || []).filter((r) => place(r.position));
  return [
    place(summary.start_position) || place(race[0]?.position),
    place(summary.finish_position) || place(race.at(-1)?.position),
  ];
}

/** Whether the run saw the flag; true for a session without a run (nothing to wait for). */
export function finished(data) {
  const race = data?.race || [];
  return !race.length || Boolean(race.at(-1).finished);
}

/** The result in one line, and the facts under it. */
export function headline(payload, runSummary = null) {
  const data = payload || {};
  const summary = runSummary || {};
  const book = ledger(data);
  const [start, end] = positions(data, summary);
  let result = end || '';
  if (start && end) result = start !== end ? `${start} to ${end}` : `Started and finished ${end}`;
  if (result && !finished(data)) result += ' so far';
  if (!book) {
    return [result || 'No clean lap yet', 'There is no clean lap to compare the others with.'];
  }
  const left = sum(
    book.parts.filter((p) => ['corner', 'run', 'rest'].includes(p.kind)).map((p) => p.seconds),
  );
  const seconds = left >= 1 ? plural(Math.trunc(left + 0.5), 'second') : 'less than a second';
  const line = result
    ? `${result}, with ${seconds} left in the corners`
    : `${sentence(seconds)} left in the corners`;
  const facts = [`Best lap ${book.best.time} on lap ${book.best.lap}`];
  const clean = (data.laps || []).filter((r) => r.kind === 'clean').map((r) => r.time_s);
  if (clean.length >= 3) facts.push(`typical lap ${lapTime(median(clean))}`);
  const points = summary.incidents;
  if (isNum(points)) {
    facts.push(points ? plural(Math.trunc(points), 'incident point') : 'no incident points');
  }
  const used = summary.fuel_used_l;
  if (isNum(used) && used > 0) facts.push(`${num(used, 0)} litres of fuel used`);
  return [line, `${facts.join(', ')}.`];
}

/** The bar: `{title, text, parts: [{id, name, seconds, value, tone}]}`; `bad` can be won back. */
export function where(data) {
  const book = ledger(data, null, TOP);
  if (!book) return null;
  const tones = { stop: 'stop', start: 'start', caution: 'start' };
  return {
    title: `Where ${plural(Math.trunc(book.total + 0.5), 'second')} went`,
    text: `Compared with driving all ${book.laps} laps at your best, ${book.best.time}. `
      + 'Orange is time you can win back.',
    parts: book.parts
      .filter((p) => p.seconds >= 0.05) // "the rest" can come out at nothing, or below it
      .map((p) => ({
        id: p.id,
        name: p.name,
        seconds: p.seconds,
        value: num(p.seconds, 1),
        tone: tones[p.kind] || 'bad',
      })),
  };
}

const NUMBERS = ['No', 'One', 'Two', 'Three', 'Four', 'Five', 'Six'];
const numberWord = (n) => NUMBERS[n] ?? String(n);
const often = (n) => ({ 1: 'once', 2: 'twice' })[n] || `${n} times`;

/** One mistake, a few, or a little on every lap: those need different practice. */
function pattern(lost, cost) {
  const all = [...lost];
  const big = all.filter(([, v]) => v >= LOSS_S);
  const others = all.filter(([, v]) => v < LOSS_S).map(([, v]) => v);
  const gains = sum(all.map(([, v]) => v).filter((v) => v > 0));
  const worst = sum(big.map(([, v]) => v));
  const laps = big.length ? list(big.map(([n]) => n).sort((a, b) => a - b).map(String)) : '';
  if (big.length && gains && worst / gains >= MISTAKE_SHARE) {
    if (big.length === 1) return `One lap cost nearly all of it: lap ${laps}. The others were fine.`;
    return `${numberWord(big.length)} laps cost nearly all of it: ${laps}.`;
  }
  const habit = others.filter((v) => v >= HABIT_S);
  const middle = habit.length ? num(median(habit), 1) : '';
  const isHabit = others.length > 0 && habit.length >= HABIT_SHARE * others.length
    && middle !== '0.0';
  if (big.length) {
    const on = big.length > 1 ? 'laps' : 'lap';
    if (worst > cost) { // quicker than the best lap there on some of the others
      return `${sentence(on)} ${laps} cost ${num(worst, 1)} s. You won some of it back on `
        + 'other laps.';
    }
    const text = `${num(worst, 1)} of it on ${on} ${laps}.`;
    return isHabit ? `${text} Most other laps lose about ${middle}.` : text;
  }
  if (isHabit) {
    return `No big mistake, but about ${middle} lost nearly every lap. This one is practice, `
      + 'not errors.';
  }
  return 'No big mistake. It went a little at a time.';
}

/** The most expensive parts of the track: `[{id, name, cost, text}]`. */
export function workOn(payload, calls, limit = TOP) {
  const data = payload || {};
  if (!bestLap(data)) return [];
  const losses = lossesOf(data, null);
  const sheet = build(data, calls);
  const rows = new Map(sheet.rows.map((r) => [r.id, r]));
  return [...sheet.rows, ...sheet.quiet]
    .filter((r) => r.cost !== null)
    .sort((a, b) => b.cost - a.cost)
    .slice(0, limit)
    .filter((r) => r.cost >= COST_S)
    .map(({ id, name, cost }) => {
      const row = rows.get(id);
      const also = [];
      if (row?.offs) {
        also.push(`ran wide ${often(row.offs)}${row.offPlace ? ` at ${row.offPlace}` : ''}`);
      }
      if (row?.points) also.push(`took ${plural(row.points, 'incident point')}`);
      const more = also.length ? ` You also ${also.join(' and ')}.` : '';
      return { id, name, cost: `${num(cost, 1)} s`, text: pattern(losses.get(id), cost) + more };
    });
}

/** The lap that explains a part of the track best: the worst one, else the last off. */
export function lapToOpen(payload, calls, segmentId) {
  const data = payload || {};
  let worst = null;
  for (const [n, v] of lossesOf(data, null).get(segmentId) || []) {
    if (worst === null || v > worst[1] || (v === worst[1] && n < worst[0])) worst = [n, v];
  }
  if (worst && worst[1] >= COST_S) return worst[0];
  const row = build(data, calls).rows.find((r) => r.id === segmentId);
  const off = (row?.cells || []).filter((c) => c.tone === 'off').at(-1);
  return off?.lap ?? worst?.[0] ?? null;
}

/** `{rows: [verdict], note}`: per subject, then the ones nobody spoke about as one. */
export function helped(data, calls) {
  if (!calls?.length) return { rows: [], note: 'The pit wall was not on for this race.' };
  const found = verdicts(data, calls);
  const spoken = found.filter((v) => v.told);
  let silent = found.filter((v) => !v.told);
  if (silent.length > 1) {
    const costs = new Map(build(data, calls).rows.map((r) => [r.id, r.cost]));
    const names = silent.map((v) => `${v.name} (${num(costs.get(v.id), 1)} s)`);
    silent = [{
      id: null,
      name: plural(silent.length, 'more place'),
      told: 0,
      toldText: 'Never',
      what: `Nobody said a word about ${list(names)}`,
      verdict: 'Missed',
      tone: 'bad',
    }];
  }
  const s = callSummary(calls);
  let note = `${plural(s.onAir, 'call')} on the radio`;
  if (s.late) note += `, ${s.late} of them late`;
  if (s.fixed) {
    note += `. The fact check stopped ${plural(s.fixed, 'wrong draft')} from being said`;
  }
  return { rows: [...spoken, ...silent], note: `${note}.` };
}

/** One session in the list of races: track, then when it was driven or imported. */
export function raceLabel(session) {
  const when = String(session?.started_at || '').slice(0, 16).replace('T', ' ');
  return [session?.track_name || 'Unknown track', when].filter(Boolean).join(', ');
}
