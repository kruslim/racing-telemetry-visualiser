/**
 * One corner: the server's study of it (`GET /sessions/{id}/corner-study`) as shown. Pure.
 *
 * The sentences and the traces are the server's. This module joins them to the race
 * sheet's row, which knows where the car ran wide, and lays out the axis and the strip of
 * laps. The desktop app runs the same rules in src/rtv/desktop/model/corner.py; both pass
 * the shared golden file tests/fixtures/view_golden/corner.json.
 */

import { isNum, num } from '../pitwall/format.js';
import { sentence } from './call-model.js';
import { LOSS_S } from './sheet-model.js';

/** Distances between the marks on the axis tried in turn until few enough fit (m). */
const STEPS_M = [100, 200, 250, 500, 1000, 2000];
const MAX_TICKS = 6;

const ranWide = (row, lap) => (row?.cells || []).some((c) => c.lap === lap && c.tone === 'off');
const isCorner = (study) => study.segment?.kind === 'corner';

/**
 * The headline and the sentence under it. A lap that ran wide without losing time is a
 * mistake that the clock does not show, so it is said first.
 */
export function words(study, row = null) {
  if (ranWide(row, study.lap) && ['none', 'best', 'not_compared'].includes(study.cause)) {
    const rest = study.cause === 'none' ? 'It cost no time.' : study.what;
    return [
      `${study.name}: you ran wide`,
      `You left the track here on lap ${study.lap}. ${rest}`,
    ];
  }
  return [study.headline, study.what];
}

/** The slowest speed on each lap: `[{lap, value, size, bad, off, chosen, best, tip}]`. */
export function lapBars(study, row = null) {
  const laps = study.laps || [];
  const top = Math.max(0, ...laps.map((r) => r.slowest_kmh)) || 1;
  return laps.map((r) => {
    const off = ranWide(row, r.lap);
    const bad = isNum(r.lost_s) && r.lost_s >= LOSS_S;
    let tip = `Lap ${r.lap}: slowest ${r.slowest_kmh} km/h`;
    if (bad) tip += `, ${num(r.lost_s, 1)} s lost`;
    if (off) tip += ', ran wide';
    return {
      lap: r.lap,
      value: String(r.slowest_kmh),
      size: r.slowest_kmh / top,
      bad,
      off,
      chosen: r.lap === study.lap,
      best: r.lap === study.best_lap,
      tip,
    };
  });
}

/** Marks on the distance axis: `[{x, text}]`, one of them at zero. */
export function ticks(study) {
  const xs = study.x_m || [];
  if (xs.length < 2) return [];
  const [low, high] = [xs[0], xs.at(-1)];
  const step = STEPS_M.find((s) => (high - low) / s <= MAX_TICKS) ?? STEPS_M.at(-1);
  const out = [];
  for (let i = Math.ceil(low / step); i <= Math.floor(high / step); i += 1) {
    const x = i * step || 0; // never -0
    let text = `${Math.abs(x)} m${x < 0 ? ' before' : ''}`;
    if (x === 0) text = study.zero || '0';
    else if (isCorner(study)) text = `${Math.abs(x)} m ${x < 0 ? 'before' : 'after'}`;
    out.push({ x, text });
  }
  return out;
}

/** Round speeds inside the range driven, four to seven of them. */
export function speedTicks(study) {
  const values = Object.values(study.traces || {}).flatMap((t) => t.speed || []);
  if (!values.length) return [];
  const [low, high] = [Math.min(...values), Math.max(...values)];
  const step = [10, 25, 50].find((s) => (high - low) / s <= 6) ?? 50;
  const out = [];
  for (let i = Math.ceil(low / step); i <= Math.floor(high / step); i += 1) out.push(i * step);
  return out;
}

/** Both laps at one point of the axis, in words: what the cursor shows. */
export function reading(study, index) {
  const x = study.x_m[index];
  const side = isCorner(study)
    ? `${x < 0 ? 'before' : 'after'} the slowest point`
    : `${x < 0 ? 'before the run' : 'into the run'}`;
  const parts = [`${num(Math.abs(x), 0)} m ${side}`];
  for (const key of study.lap === study.best_lap ? ['lap'] : ['lap', 'best']) {
    const t = study.traces[key];
    let text = `lap ${key === 'lap' ? study.lap : study.best_lap}: ${num(t.speed[index], 0)} km/h`;
    if (t.brake?.length) text += `, brake ${num(t.brake[index], 0)}%`;
    if (t.throttle?.length) text += `, throttle ${num(t.throttle[index], 0)}%`;
    parts.push(text);
  }
  return parts.map(sentence).join('   ');
}
