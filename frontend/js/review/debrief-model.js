/**
 * The Debrief board as the web review shows it: "what do I work on?".
 *
 * The board is GET /api/v1/sessions/{id}/debrief/board?run= (rtv.debrief.board): the
 * server picks the three things to work on, the result row and the lap bars, by fixed
 * rules and with no model. These helpers only format it, join it to the run's calls
 * (call-model.js) and to the Layer-1 findings of the lap pair on screen.
 *
 * Pure: no DOM, no fetch. The desktop runs a Python port of these helpers
 * (src/rtv/desktop/model/debrief.py); both pass tests/fixtures/view_golden/debrief.json.
 */

import { NA, integer, isNum, lapTime, num, signed } from '../pitwall/format.js';
import { summary } from '../shared/call-model.js';

const RANK_TONE = { most_repeated: 'warn', time_loss: 'warn', keep_doing: 'good' };

const obj = (v) => (v && typeof v === 'object' && !Array.isArray(v) ? v : {});
const pos = (v) => (isNum(v) && v ? `P${Math.trunc(v)}` : NA);

/** The result row: positions, best and typical lap, the stop, incidents. */
export function boardHeader(board, track = null) {
  const res = obj(obj(board).result);
  const start = pos(res.start_position);
  const finish = pos(res.finish_position);
  const stop = obj(res.stop);
  const stopLaps = (stop.laps || []).filter(isNum);
  let stopText;
  if (stopLaps.length) stopText = stopLaps.map((n) => `Lap ${Math.trunc(n)}`).join(', ');
  else if (isNum(stop.count) && stop.count) stopText = `${Math.trunc(stop.count)} stop${stop.count !== 1 ? 's' : ''}`;
  else stopText = 'None';
  const fuel = stop.fuel_added_l;
  const session = obj(board).session_type;
  const where = [track, session ? `${session} session` : ''].filter(Boolean).join(', ');
  return {
    result: start !== NA && finish !== NA ? `${start} → ${finish}` : finish,
    best: lapTime(res.best_time),
    bestLap: isNum(res.best_lap) ? `lap ${Math.trunc(res.best_lap)}` : '',
    typical: lapTime(res.median_time),
    stop: stopText,
    stopFuel: isNum(fuel) && fuel > 0 ? `+${num(fuel, 1)} L` : '',
    incidents: integer(res.incidents, 'x'),
    offs: isNum(res.offs) ? `${integer(res.offs)} offs` : '',
    laps: `${integer(res.laps)} laps · ${integer(res.clean_laps)} clean`,
    where,
  };
}

const escape = (s) => s.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');

/** How many on-air lines of one agent named this corner (by name or label). */
export function mentions(calls, corner, name, agent = 'coach') {
  if (!corner && !name) return 0;
  const words = [name, corner].filter(Boolean);
  const pattern = new RegExp(
    words.map((w) => (w === corner ? `\\b${escape(w)}\\b` : escape(w))).join('|'),
    'i',
  );
  let count = 0;
  for (const call of calls || []) {
    for (const line of call.radio || []) {
      if (line.agent !== agent || !['on_time', 'late'].includes(line.status)) continue;
      if (pattern.test(line.text || '')) count += 1;
    }
  }
  return count;
}

/** The three things to work on, ready to paint (rank, tone, footer line). */
export function focusCards(board, calls = null) {
  return (obj(board).focus || []).map((item, i) => {
    let foot = item.source || '';
    if (item.kind === 'most_repeated') {
      const n = mentions(calls || [], item.corner, item.name);
      if (n) foot = `The coach called this ${n === 1 ? 'once' : `${n} times`} on the radio.`;
    }
    const { lap } = item;
    return {
      rank: `${i + 1} · ${String(item.label || '').toUpperCase()}`,
      tone: RANK_TONE[item.kind] || 'muted',
      title: item.title || '',
      meta: item.meta || '',
      body: item.body || '',
      foot,
      ref: isNum(lap) ? { kind: 'corner', corner: item.corner, lap, text: `Open lap ${lap}` } : null,
    };
  });
}

/** One bar per timed lap: height = seconds off the best, a tag, a dot for an off. */
export function lapBars(board) {
  return (obj(board).laps || []).map((lap) => {
    const delta = lap.delta_s;
    const { tag } = lap;
    let text;
    if (tag === 'best') text = 'best';
    else if (['start', 'in', 'out'].includes(tag)) text = tag;
    else text = isNum(delta) ? `+${num(delta, 1)}` : NA;
    return {
      lap: lap.lap,
      delta: isNum(delta) ? delta : null,
      text,
      tag,
      clean: Boolean(lap.clean),
      off: Boolean(lap.offs || lap.incidents),
      incident: Boolean(lap.incidents),
      time: lapTime(lap.lap_time_s),
    };
  });
}

/** The "How the pitwall did" card: on air, late, fixed, questions; the stop line. */
export function pitwallStats(calls, board = null) {
  const list = calls || [];
  const s = summary(list);
  const late = list.flatMap((c) => c.radio)
    .filter((r) => r.status === 'late' && isNum(r.lateByS))
    .map((r) => r.lateByS);
  const questions = list.filter((c) => c.eventType === 'driver_question');
  const answered = questions.filter((c) => c.radio.some((r) => ['on_time', 'late'].includes(r.status)));
  const instant = answered.filter((c) => c.route === 'instant');
  const stop = obj(obj(obj(board).result).stop);
  const laps = (stop.laps || []).filter(isNum).map(Math.trunc);
  let stopLine = '';
  if (laps.length) {
    const fuel = stop.fuel_added_l;
    stopLine = `${laps.length === 1 ? 'One stop' : `${laps.length} stops`}, on lap ${laps.join(', ')}`
      + (isNum(fuel) && fuel > 0 ? `, ${num(fuel, 1)} L of fuel added.` : '.');
  }
  return {
    hasCalls: list.length > 0,
    tiles: [
      ['on_air', integer(s.onAir), 'calls on air', 'plain'],
      [
        'late',
        integer(s.late),
        `aired late${late.length ? `, worst by ${integer(Math.max(...late))} s` : ''}`,
        s.late ? 'warn' : 'plain',
      ],
      ['fixed', integer(s.fixed), 'wrong numbers caught and fixed before airing', 'plain'],
      [
        'questions',
        integer(answered.length),
        `of your questions answered${instant.length ? `, ${instant.length} instantly` : ''}`,
        'plain',
      ],
    ],
    stop: stopLine,
  };
}

function driverWords(text) {
  return String(text || '')
    .replace(/ than ref/g, ' than on your best lap')
    .replace(/ vs reference/g, ' vs your best lap')
    .replace(/ - ref /g, ', best lap ');
}

/** The corner table of one lap pair, worst first: time and what changed. */
export function cornerRows(findings) {
  const rows = [];
  for (const c of obj(findings).corners || []) {
    if (c.off_map) continue;
    const diags = (c.diags || []).filter((d) => !d.variance);
    const bad = diags.filter((d) => !d.good)
      .map((d, i) => [d, i])
      .sort((a, b) => -(a[0].time_loss || 0) + (b[0].time_loss || 0) || a[1] - b[1])
      .map(([d]) => d);
    const good = diags.filter((d) => d.good);
    const dt = c.net_dt;
    let picked = (isNum(dt) && dt > 0 ? bad : [...good, ...bad]).slice(0, 2);
    if (!picked.length) picked = bad.slice(0, 2);
    const text = picked.filter((d) => d.text).map((d) => driverWords(d.text)).join('; ');
    const { name } = c;
    rows.push({
      corner: c,
      title: name ? `${c.label} ${name}` : String(c.label || NA),
      time: signed(dt, 3),
      tone: isNum(dt) && dt > 0 ? 'bad' : 'good',
      text: text ? text.charAt(0).toUpperCase() + text.slice(1) : '',
      dt: isNum(dt) ? dt : 0.0,
    });
  }
  return rows.map((r, i) => [r, i]).sort((a, b) => b[0].dt - a[0].dt || a[1] - b[1]).map(([r]) => r);
}

/** The corner table's title and meta: which lap pair, the lap delta. */
export function cornerHead(findings, bestLap = null) {
  const f = obj(findings);
  const main = f.main_lap;
  const ref = f.ref_lap;
  if (!isNum(main) || !isNum(ref)) return ['Corners', ''];
  const against = ref === bestLap ? `your best (lap ${Math.trunc(ref)})` : `lap ${Math.trunc(ref)}`;
  const title = `Corners: lap ${Math.trunc(main)} vs ${against}`;
  const net = obj(f.chief).net_lap;
  return [title, isNum(net) ? `${signed(net, 3)} s over the lap · worst first` : 'worst first'];
}
