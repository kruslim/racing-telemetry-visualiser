/**
 * The page header: which track, which car, what kind of session and which lap. Pure.
 *
 * The desktop app runs the same rules in src/rtv/desktop/model/shell.py; both pass the
 * shared golden file tests/fixtures/view_golden/shell.json.
 */

import { isNum } from '../pitwall/format.js';
import { sentence } from './call-model.js';

/** The lap the car is on: 0 before lap 1, `null` once the race is over. */
export function currentLap(state) {
  if (state?.lifecycle?.player_finished) return null;
  const lap = state?.player?.lap;
  return isNum(lap) && lap >= 1 ? lap : 0;
}

/** `['Circuit de Spa-Francorchamps', 'Audi R8 GT3, race replay, lap 12 of 17']`. */
export function header(state, sheet = null) {
  const session = state?.session || {};
  const track = sheet?.track || session.track_name;
  if (!track) return ['RTV', 'No session yet'];
  const kind = state?.lifecycle?.session_type || 'session';
  const parts = sheet?.car ? [sheet.car] : [];
  parts.push(session.source === 'replay' ? `${kind} replay` : kind);
  const lap = currentLap(state);
  if (lap) {
    const total = (sheet?.race || [])
      .filter((r) => isNum(r.laps_total) && r.lap <= lap).at(-1)?.laps_total;
    parts.push(total === undefined ? `lap ${lap}` : `lap ${lap} of ${Math.max(total, lap)}`);
  } else if (lap === null) parts.push('finished');
  return [track, sentence(parts.join(', '))];
}

/** The header while a page shows a recorded race instead of the one on air. */
export function recorded(sheet) {
  if (!sheet?.track) return ['RTV', ''];
  const laps = (sheet.laps || []).filter((r) => r.time_s != null).length;
  const parts = sheet.car ? [sheet.car] : [];
  parts.push(laps === 1 ? '1 recorded lap' : `${laps} recorded laps`);
  return [sheet.track, sentence(parts.join(', '))];
}
