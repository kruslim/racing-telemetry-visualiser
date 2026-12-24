/**
 * The one thing to do now, from the race state alone (never from what an agent said).
 *
 * Pure: no DOM, no clock. The desktop app runs the same rules in
 * src/rtv/desktop/model/now.py, where they are explained; both pass the shared golden
 * file tests/fixtures/view_golden/now.json.
 *
 * Order: a car alongside, a red or yellow flag, a stopped engine, a penalty, then the stop.
 */

import { isNum, num } from '../pitwall/format.js';
import { sentence } from './call-model.js';

export const SAFETY = 'safety';
export const STOP = 'stop';

/** A car stays "alongside" this long after the last word from the sensor (s). */
const ALONGSIDE_S = 20;
const SIDES = {
  car_left: 'Car left',
  car_right: 'Car right',
  car_left_right: 'Cars both sides',
  two_cars_left: 'Two cars left',
  two_cars_right: 'Two cars right',
};
const FLAGS = {
  red: ['Red flag', 'Slow down, the race is stopped'],
  yellow: ['Yellow flag', 'No overtaking until it clears'],
};
/** The driver flags of `race_control.penalty`, the most serious first. */
const PENALTIES = {
  disqualify: ['Disqualified', 'Race control has ended your race'],
  black: ['Black flag', 'Come in and serve the penalty'],
  repair: ['Repair flag', 'Come in and have the car repaired'],
  furled: ['Penalty warning', 'Slow down and give the time back'],
};
const STALLED = 'engine_stalled';

/** Radio entries whose words may be shown: said, or passed the fact check and waiting. */
const USABLE = ['on_time', 'late', 'held', 'queued'];
const BOX = /^(?:(?:box[^\p{L}\p{N}_]+)*box\s+(?:now|this\s+lap)(?![\p{L}\p{N}_])[\s,.:;!-]*)+/iu;
/** A call's own sentence is used as the line under the headline up to this many words. */
const SUB_WORDS = 9;

/** One number of the race plan, or `null`. */
export function planValue(state, name) {
  return state?.plan?.[name]?.value ?? null;
}

/** The player's race is over. */
export function finished(state) {
  const life = state?.lifecycle || {};
  return Boolean(life.player_finished) || ['cool_down', 'ended'].includes(life.state);
}

/** Laps until the planned stop (0: this lap, or overdue); `null` without one. */
export function lapsToStop(state) {
  const lap = state?.player?.lap;
  const stopLap = planValue(state, 'next_stop_lap');
  const stops = planValue(state, 'stop_count');
  if (!isNum(lap) || !isNum(stopLap) || (isNum(stops) && stops <= 0)) return null;
  return Math.max(Math.trunc(stopLap) - Math.trunc(lap), 0);
}

const item = (kind, head, sub = '', call = null) => ({
  kind,
  head,
  sub,
  note: '',
  also: '',
  callId: call?.id ?? null,
  messageId: call?.radio.at(-1)?.messageId ?? null,
});

/** The newest call of one kind, at or after `since` (session time). */
function latest(calls, eventType, since = null, payload = {}) {
  for (const call of [...calls].reverse()) {
    const t = call.sessionTime;
    if (isNum(since) && isNum(t) && t < since - 1) return null;
    if (call.eventType === eventType
      && Object.entries(payload).every(([k, v]) => call.payload[k] === v)) return call;
  }
  return null;
}

function alongside(calls, now) {
  if (!isNum(now)) return null;
  const call = latest(calls, 'car_alongside', now - ALONGSIDE_S);
  const head = call ? SIDES[call.payload.side] : null;
  return head ? item(SAFETY, head, 'Leave room', call) : null;
}

/**
 * What a "box this lap" call adds to it: `['Fuel only, 17.4 litres', 'Rejoin ...']`, the
 * line under the headline and the rest; two empty strings for any other words.
 */
export function stopWords(text) {
  const found = BOX.exec(text || '');
  if (!found) return ['', ''];
  const parts = text.slice(found[0].length).split(/(?<=[.!?])\s+/)
    .map((p) => sentence(p.trim()).replace(/\.+$/, ''))
    .filter((p) => p);
  if (parts.length && parts[0].split(/\s+/).length <= SUB_WORDS) {
    return [parts[0], parts.slice(1).join('. ')];
  }
  return ['', parts.join('. ')];
}

/** The newest call to stop, made between laps `first` and `lap`. */
function stopCall(calls, lap, first) {
  for (const call of [...calls].reverse()) {
    if (isNum(call.lap) && call.lap < first) return null;
    for (const entry of [...call.radio].reverse()) {
      if (entry.agent === 'strategist' && USABLE.includes(entry.status)
        && isNum(call.lap) && call.lap <= lap && BOX.test(entry.text || '')) return [call, entry];
    }
  }
  return null;
}

function stopItem(state, calls) {
  const player = state.player || {};
  const fuel = state.fuel || {};
  if (!isNum(player.lap) || player.lap < 1) return null;
  const lap = Math.trunc(player.lap);
  const toStop = lapsToStop(state);
  const inPits = Boolean(player.on_pit_road);
  const left = fuel.laps_remaining;
  // A stop that is still laps away is due now when the tank will not last this lap.
  const due = toStop !== null && (toStop === 0 || (isNum(left) && left < 1));
  if (!inPits && !due) return null;
  const out = item(STOP, inPits ? 'In the pit lane' : 'Box this lap');
  if (toStop === null) return out;
  if (inPits && isNum(fuel.margin_laps) && fuel.margin_laps >= 0) {
    out.sub = 'Enough fuel to finish';
    return out;
  }
  const litres = planValue(state, 'fuel_to_add_l');
  out.sub = isNum(litres) ? `Take ${num(litres, 1)} litres of fuel` : '';
  // The lap counter goes up in the pit lane, so the call is from the lap before.
  const found = stopCall(calls, lap, inPits ? lap - 1 : lap);
  if (found) {
    const [call, entry] = found;
    const [sub, note] = stopWords(entry.text);
    out.sub = sub || out.sub;
    out.note = note;
    out.callId = call.id;
    out.messageId = entry.messageId;
  }
  return out;
}

/**
 * What to do now, or `null` for "Nothing to do":
 * `{kind: safety | stop, head, sub, note, also, callId, messageId}`.
 */
export function instruction(raceState, callList = null, at = null) {
  const state = raceState || {};
  const calls = callList || [];
  const now = isNum(at) ? at : state.session_time;
  const player = state.player || {};
  if (!Object.keys(player).length || state.stale || finished(state)) return null;
  const found = [alongside(calls, now)];
  const { phase, since_session_time: since } = state.flags || {};
  if (phase in FLAGS) {
    found.push(item(SAFETY, ...FLAGS[phase], latest(calls, 'flag_change', since, { to: phase })));
  }
  const racing = isNum(player.lap) && player.lap >= 1;
  if (racing && (state.car_health?.engine_warnings || []).includes(STALLED)) {
    const call = latest(calls, 'car_health_warning', isNum(now) ? now - 60 : null);
    found.push(item(SAFETY, 'Engine stopped', 'Restart it', call));
  }
  const control = state.race_control || {};
  const flag = Object.keys(PENALTIES).find((f) => (control.penalty || []).includes(f));
  if (flag) {
    const call = latest(calls, 'penalty', control.penalty_since, { flag });
    found.push(item(SAFETY, ...PENALTIES[flag], call));
  }
  found.push(stopItem(state, calls));
  const [first, second] = found.filter(Boolean);
  if (!first) return null;
  if (second) first.also = second.head;
  return first;
}
