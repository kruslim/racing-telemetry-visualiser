/**
 * How one call was made: the six steps from the car to the driver and back.
 *
 * Pure: no DOM, no socket, no clock. The desktop app runs the same rules in
 * src/rtv/desktop/model/loop.py, where each one is explained; both pass the shared golden
 * file tests/fixtures/view_golden/loop.json.
 *
 *   build(data, calls, call, records, lap)   the page for one call
 *
 * `records` are the call's journal records (`GET /sessions/{id}/pitwall-log?kinds=KINDS`),
 * which hold the drafts and the looked-up numbers. Without them the steps are the same,
 * with less detail. Everything is a sentence a driver can read: checker text, payload keys,
 * tool names and ids stay in Diagnostics.
 */

import { humanise, integer, isNum, num } from '../pitwall/format.js';
import { HEARD, intoLap } from './board-model.js';
import { BLOCK_REASONS, sentence, toolLabel } from './call-model.js';
import { AGENTS } from './race-model.js';
import {
  ISSUES, NO_RULE, PLACED, build as buildSheet, happened, heldBack, lapAt, offMapName, repeats,
  rounds, segmentAt, segmentName, topics, voice,
} from './sheet-model.js';

/** The journal kinds `build` reads. `run_start` is left out: it holds the model's input. */
export const KINDS = [
  'race_event', 'dispatch', 'tool_call', 'llm_call_end', 'validate', 'run_end',
  'radio_queued', 'radio_held', 'radio_aired', 'radio_expired', 'radio_superseded',
];
/** Parts of the wait shorter than this are not drawn (s). */
const PART_S = 0.5;
/** Session seconds per wall second from which a replay is called fast. */
const FAST_REPLAY = 1.3;
/** Words of a call used as its name. */
const NAME_WORDS = 5;

/** What the rule that fired looks for. */
const RULES = {
  pit_window_open: 'A fixed rule works out which laps you can stop on.',
  pit_window_closing: 'A fixed rule spots that the last safe lap to stop is close.',
  fuel_margin_low: 'A fixed rule compares your fuel with the laps left.',
  fuel_critical: 'A fixed rule spots that the tank is nearly empty.',
  offtrack: 'The car itself reports when it leaves the track.',
  incident: 'The sim counted an incident point.',
  lockup: 'A fixed rule compares wheel speed with car speed under braking.',
  wheelspin: 'A fixed rule compares wheel speed with car speed on the throttle.',
  recurring_issue: 'A fixed rule counts the same mistake in the same place.',
  track_limits: 'A fixed rule counts how often you left the track.',
  flag_change: 'The flag comes straight from the sim.',
  tyre_out_of_band: 'A fixed rule watches tyre temperature and pressure.',
  car_health_warning: "A fixed rule watches the car's warning lights and temperatures.",
  driver_question: 'You asked, so the pit wall has to answer.',
  lap_completed: 'Every finished lap is looked at.',
  stint_lap_milestone: 'A fixed rule counts the laps on this set of tyres.',
  car_alongside: 'The sim says when a car is next to you.',
  penalty: 'The flag comes straight from the sim.',
};
/** Whose subject is what. */
const SUBJECTS = {
  strategist: "Fuel and stops are the strategist's subject",
  vehicle_engineer: "The car and its tyres are the engineer's subject",
  spotter: "Flags and other cars are the spotter's subject",
  coach: "Driving is the coach's subject",
  race_control: "Track limits and penalties are race control's subject",
};
const RELEASED = {
  straight: 'until you were on a straight',
  idle: 'until the car was slow',
  deadline: 'as long as it could',
  max_wait: 'as long as it is allowed to',
};

const isObj = (v) => Boolean(v) && typeof v === 'object' && !Array.isArray(v);
const obj = (v) => (isObj(v) ? v : {});
const sum = (values) => values.reduce((a, v) => a + v, 0);
const unique = (items) => [...new Set(items)];
const lowerFirst = (s) => `${s.slice(0, 1).toLowerCase()}${s.slice(1)}`;

/** One line of a step. `tone`: text | strong | quiet | said | problem; `marks`: wrong words. */
const line = (text, tone = 'text', marks = []) => ({ text, tone, marks });
const quoted = (text) => `\u201c${text}\u201d`;

function whole(seconds) {
  const n = Math.max(1, Math.trunc(seconds + 0.5));
  return `${n} second${n === 1 ? '' : 's'}`;
}

/** The figures of a written reason, rounded the way the screens show them. */
function figures(text) {
  return text
    // `slip 0.1742`: a share of one, said as a percentage.
    .replace(/\b(slip|throttle|brake|worst)( of)? 0?\.(\d+)(?![\d.])/g,
      (_, what, of, digits) => `${what}${of || ''} ${num(Number(`0.${digits}`) * 100, 0)}%`)
    .replace(/(?<![\w.:/])(-?\d+\.\d{2,})(?![\d.])(\s?s\b)?/g, (_, digits, seconds) => {
      const value = Number(digits);
      const tenths = Math.abs(value) >= (seconds ? 0.1 : 1);
      return `${num(value, tenths ? 1 : 2)}${seconds || ''}`;
    });
}

/** An agent's written reason without tool names, payload keys, corner numbers, raw figures. */
export function plain(text) {
  return sentence(figures(
    String(text || '')
      .replace(
        /\b(?:[a-z]+_?)+\.(?:[a-z]+_)*[a-z]+\b(?=[^\w]|$)|\b[a-z]+(?:_[a-z]+)+\b/g,
        (found) => {
          const name = found.split('.').at(-1);
          if (/^(?:get_|simulate_)/.test(name)) return toolLabel(name);
          return humanise(name.replace(/_(?:l|s|c|pct|kpa|kph)$/, '')); // the unit is not a word
        },
      )
      .replace(/\bT\d+ (?=[A-Z])/g, '')
      .replace(/\s+/g, ' ')
      .trim(),
  ));
}

// --- which part of a call is shown ---------------------------------------------------

/** The radio line the page is about: the first one heard, else the first one waiting. */
export function mainEntry(call) {
  return call.radio.find((r) => HEARD.includes(r.status))
    ?? call.radio.find((r) => ['held', 'queued'].includes(r.status))
    ?? call.radio[0] ?? null;
}

function mainRun(call, entry) {
  if (entry) {
    const found = call.runs.find((r) => r.messageId === entry.messageId);
    if (found || entry.instant) return found ?? null;
  }
  return call.runs[0] ?? null;
}

/** The first words of a call, to call it by: `Box this lap`. */
export function name(call, chosen = null) {
  const text = ((chosen || mainEntry(call))?.text || '').trim().replace(/^T\d+ (?=[A-Z])/, '');
  const first = text.split(/\s[\u2013\u2014-]\s|[,.;:!?\u2014](?:\s|$)/)[0];
  const words = first.split(/\s+/).filter(Boolean);
  return words.slice(0, NAME_WORDS).join(' ') + (words.length > NAME_WORDS ? '\u2026' : '');
}

/** The journal records that belong to one call, oldest first. */
export function ofCall(records, call) {
  const runs = new Set(call.runs.map((r) => r.runId).filter(Boolean));
  const messages = new Set(call.radio.map((r) => r.messageId));
  return (records || []).filter((r) => {
    if (r.run_id) return runs.has(r.run_id);
    if (String(r.kind).startsWith('radio')) return messages.has(obj(r.data).message_id);
    return r.event_key === call.eventKey && (r.session_time ?? null) === call.sessionTime;
  }).sort((a, b) => (a.seq || 0) - (b.seq || 0));
}

// --- 1 and 2 -------------------------------------------------------------------------

function placePct(call) {
  const at = call.payload?.place?.lap_dist_pct;
  return isNum(at) ? at : call.payload?.lap_dist_pct;
}

function carStep(data, call) {
  const lines = [line(`${happened(call)}.`.replace('?.', '?'), 'strong')];
  const id = PLACED.includes(call.eventType) ? segmentAt(data, placePct(call)) : null;
  const segment = id === null ? null : (data.segments || []).find((s) => s.id === id);
  const where = offMapName(call) || (segment ? segmentName(segment) : call.payload?.place?.name);
  const at = where ? [String(where)] : [];
  if (isNum(call.lap) && call.lap >= 1) at.push(`lap ${call.lap}`);
  if (at.length) lines.push(line(sentence(at.join(', ')), 'quiet'));
  const ai = call.eventType === 'driver_question' ? '' : ' No AI here.';
  lines.push(line((RULES[call.eventType] || 'A fixed rule spotted this.') + ai));
  return lines;
}

function whoStep(call) {
  const took = call.agents.filter((a) => ['took', 'instant'].includes(a.status)).map((a) => a.agent);
  for (const r of call.radio) if (r.agent && !took.includes(r.agent)) took.push(r.agent);
  const lines = AGENTS.map((a) => (took.includes(a)
    ? { ...line(voice(a), 'said'), bold: true }
    : line(voice(a), 'quiet')));
  if (!took.length) {
    if (call.blocked) {
      const why = sentence(BLOCK_REASONS[call.blocked] || humanise(call.blocked));
      return [...lines, line(`${why}, so nobody was asked.`)];
    }
    const told = call.agents.find((a) => a.reason === 'already_told');
    if (told) {
      return [...lines, line(`The ${voice(told.agent).toLowerCase()} had already told you about `
        + 'this, so nobody took it.')];
    }
    const away = call.agents.some((a) => ['skipped', 'dropped'].includes(a.status));
    return [...lines,
      line(away ? 'Nobody took it.' : 'This needs no words, so nobody was asked.')];
  }
  if (took.length === 1) {
    const why = SUBJECTS[took[0]] || 'This is their subject';
    lines.push(line(`${why}, so nobody else was asked.`));
  } else {
    const names = took.map((a) => voice(a).toLowerCase());
    lines.push(line(`The ${names.slice(0, -1).join(', ')} and the ${names.at(-1)} `
      + `${took.length === 2 ? 'both' : 'all'} have something to say about this.`));
  }
  for (const a of call.agents) {
    if (a.status === 'skipped' && a.reason === 'cooldown') {
      lines.push(line(`The ${voice(a.agent).toLowerCase()} had only just spoken, so it was left `
        + 'out.'));
    }
  }
  return lines;
}

// --- 3: looking up and writing -------------------------------------------------------

function span(values, digits = 0) {
  const known = Object.values(obj(values)).filter(isNum);
  if (!known.length) return '';
  const [low, high] = [num(Math.min(...known), digits), num(Math.max(...known), digits)];
  return low === high ? low : `${low} to ${high}`;
}

/** A Layer-1 finding in plain words: `lowest speed 8 km/h down`. */
function diagnostic(text) {
  const m = /^min speed ([+-])(\d+) km\/h vs reference/i.exec(text);
  return m ? `lowest speed ${m[2]} km/h ${m[1] === '-' ? 'down' : 'up'}` : lowerFirst(text);
}

const LOOKUPS = {
  get_fuel_projection(r) {
    if (!isNum(r.level_l)) return '';
    const per = isNum(r.per_lap_l) ? `, ${num(r.per_lap_l, 2)} a lap` : '';
    return `${num(r.level_l, 1)} litres on board${per}.`;
  },
  simulate_pit_outcome(r) {
    if (!isNum(r.stop_lap)) return '';
    const parts = [];
    if (isNum(r.fuel_to_add_l)) parts.push(`needs ${num(r.fuel_to_add_l, 1)} litres`);
    if (isNum(r.effective_loss_s)) parts.push(`costs ${integer(r.effective_loss_s)} seconds`);
    if (isNum(r.rejoin_position)) parts.push(`puts you out in P${integer(r.rejoin_position)}`);
    return parts.length ? `A stop on lap ${integer(r.stop_lap)} ${parts.join(' and ')}.` : '';
  },
  get_car_health(r) {
    const parts = [['oil', r.oil_temp], ['water', r.water_temp]]
      .filter(([, v]) => isNum(v)).map(([word, v]) => `${word} ${integer(v)} degrees`);
    if (!parts.length) return '';
    const lights = (r.engine_warnings || []).length;
    parts.push(lights ? `${lights} warning light${lights === 1 ? '' : 's'} on` : 'no warning lights');
    return `${sentence(parts.join(', '))}.`;
  },
  get_tyre_trend(r) {
    const temps = span(r.temps_c);
    const press = span(r.pressures_kpa);
    return temps ? `Tyres ${temps} degrees${press ? `, ${press} kPa` : ''}.` : '';
  },
  get_corner_detail(r) {
    const count = obj(r.live).count;
    const parts = [];
    if (isNum(count)) {
      const often = count === 1 ? 'once' : `${integer(count)} times`;
      parts.push(`Something went wrong there ${often} so far.`);
    }
    const found = (obj(obj(r.telemetry).corner).diagnostics || []).find((d) => !d?.good && d?.text);
    if (found) parts.push(`Against your best lap: ${diagnostic(found.text)}.`);
    return parts.join(' ');
  },
  get_recent_detector_events: (r) => (
    isNum(r.returned) ? `Read the last ${integer(r.returned)} things that happened.` : ''),
  get_standings_around_player(r) {
    if (!Array.isArray(r.cars)) return '';
    return r.cars.length ? `${r.cars.length} cars around you.` : 'No other cars in the data.';
  },
};

/** What one lookup said, in a sentence; its plain name when the numbers are not here. */
export function lookedUp(tool, result) {
  return LOOKUPS[tool]?.(obj(result)) || `${sentence(toolLabel(tool))}.`;
}

/** Why the check refused one thing, without its own jargon. */
export function reason(detail) {
  const text = String(detail || '');
  let what = text.split(/\s\((?!s\))/)[0].trim().replace(/(\d)\.0\b/g, '$1');
  if (text.includes('every lap')) return 'It did not happen on every lap.';
  if (text.includes('figure from the radio')) {
    return `${what} is the strategist's number, not one it looked up itself.`;
  }
  const named = /names '(.+?)', which is/.exec(text);
  if (named) return `It names ${named[1]}, but this was about another corner.`;
  if (text.includes('matches') && what) {
    what = text.includes('(lap number)') ? `Lap ${what}` : sentence(what);
    return `${what} is in none of the data it looked up.`;
  }
  return 'Something in it did not match the data.';
}

/** The words of a draft that hold the figures the check refused: `lap 14`. */
function marksOf(text, figures) {
  const out = [];
  for (const figure of figures) {
    const found = /\d+(?:\.\d+)?/.exec(String(figure));
    if (!found) continue;
    const number = found[0].replace(/\.0$/, '').replace('.', '\\.');
    const m = new RegExp(`\\b(?:lap |P)?${number}(?:\\.0)?(?![\\d.]*\\d)`, 'i').exec(text);
    if (m && !out.includes(m[0])) out.push(m[0]);
  }
  return out;
}

function newDraft({ text, ok, details, figures, tooLong, words = null, policy = false }) {
  const why = ok ? [] : unique(details.map(reason));
  if (!ok && policy) why.push('It broke a rule for this kind of call.');
  const marks = ok ? [] : marksOf(text, figures);
  if (tooLong && !why.length) {
    why.push(`Too long for the radio${isNum(words) ? ` at ${integer(words)} words` : ''}.`);
  } else if (!ok && !why.length) {
    why.push('Something in it did not match the data.');
  } else if (why.length && text && figures.length && !marks.length) {
    why.push('That was in the notes for the screen, not in the words for you.');
  }
  return { text, ok: ok && !(tooLong && why.length), marks, why, seconds: null, trimmed: false };
}

/** The drafts of a run: `[{text, ok, marks, why, seconds, trimmed}]`. */
function draftsOf(call, run, mine) {
  const own = (kind) => mine.filter((r) => r.kind === kind && r.run_id === run.runId)
    .map((r) => obj(r.data));
  const records = own('validate');
  const out = [];
  for (const d of records) {
    if (d.trimmed && out.length) { // the same words with a sentence cut from the notes
      out.at(-1).trimmed = true;
      continue;
    }
    out.push(newDraft({
      text: obj(d.output_full).spoken_text || '',
      ok: Boolean(d.ok),
      details: [...(d.unsupported_detail || []), ...(d.contradictions || [])],
      figures: d.unsupported || [],
      tooLong: Boolean(d.over_word_limit),
      words: d.word_count,
      policy: Boolean(d.policy),
    }));
  }
  if (!records.length) {
    for (const c of run.checks) {
      out.push(newDraft({
        text: '', ok: c.ok, details: c.reasons, figures: c.unsupported, tooLong: c.tooLong,
      }));
    }
  }
  const last = out.at(-1);
  if (last && !last.text && last.ok) {
    last.text = call.radio.find((r) => r.messageId === run.messageId)?.text || '';
  }
  let spent = 0;
  const seconds = [];
  for (const d of own('llm_call_end')) {
    spent += (d.latency_ms || 0) / 1000;
    if (d.answered) {
      seconds.push(spent);
      spent = 0;
    }
  }
  seconds.slice(0, out.length).forEach((s, i) => { out[i].seconds = s; });
  return out;
}

function writeStep(run, drafts, mine, entry) {
  if (!run) {
    if (!entry) return [line('Nothing was written.', 'quiet')];
    return [line('Nothing to write', 'strong'),
      line('These are fixed words filled in with numbers from the car. No AI, no waiting.')];
  }
  const results = new Map();
  for (const r of mine) {
    if (r.kind !== 'tool_call' || r.run_id !== run.runId || results.has(r.data.tool)) continue;
    results.set(r.data.tool, r.data.result_full);
  }
  const lines = [];
  const tools = unique([...results.keys(), ...run.tools]);
  if (tools.length) {
    lines.push(line('Looks up the numbers first', 'strong'));
    lines.push(line(tools.map((t) => lookedUp(t, results.get(t))).join(' ')));
    lines.push(line('Then writes', 'strong'));
  }
  const timed = drafts.map((d) => d.seconds).filter((s) => s !== null);
  if (run.status === 'working') lines.push(line('Writing now.'));
  else if (timed.length > 1) {
    lines.push(line(`First draft in ${whole(timed[0])}, second in ${integer(timed[1])}.`));
  } else if (timed.length) lines.push(line(`One draft, in ${whole(timed[0])}.`));
  else if (isNum(run.latencyMs)) lines.push(line(`Done in ${whole(run.latencyMs / 1000)}.`));
  else lines.push(line('No draft came back.', 'quiet'));
  return lines;
}

// --- 4, 5 and 6 ----------------------------------------------------------------------

function checkStep(run, drafts, entry) {
  if (!run) {
    if (!entry) return [line('Nothing to check.', 'quiet')];
    return [line('Nothing to check', 'strong'),
      line('The numbers come straight from the car, so they cannot be made up.')];
  }
  if (!drafts.length) {
    return [line(run.status === 'working' ? 'Waiting for a draft.' : 'No draft to check.', 'quiet')];
  }
  const lines = [];
  drafts.forEach((d, i) => {
    const which = drafts.length > 1 ? `Draft ${i + 1},` : 'The draft';
    if (d.ok) {
      lines.push(line(`${which} passed`, 'strong'));
      lines.push(line('Every number in it is in the data it looked up.'));
    } else {
      let verdict = 'sent back';
      if (i === drafts.length - 1) {
        verdict = ['withheld', 'failed'].includes(run.factCheck) ? 'not said' : 'trimmed';
      }
      lines.push(line(`${which} ${verdict}`, 'problem'));
      if (d.text) lines.push(line(quoted(d.text), 'text', d.marks));
      lines.push(...d.why.map((w) => line(w)));
    }
    if (d.trimmed) {
      lines.push(line('One sentence was cut from the notes on the screen. The words for you did '
        + 'not change.'));
    }
  });
  return lines;
}

function radioStep(call, entry, start) {
  if (!entry) {
    return [line(call.status === 'working' ? 'Not said yet.' : 'Nothing was said.', 'quiet')];
  }
  const lines = [];
  const { status } = entry;
  if (entry.text && status !== 'withheld') {
    lines.push({ ...line(quoted(entry.text), 'said'), bold: true });
  }
  const into = intoLap(entry.airTime, start);
  if (status === 'late') {
    lines.push(line(into ? `Late: ${into}` : 'Said late', 'strong'));
    if (isNum(entry.lateByS)) lines.push(line(`The words were ${whole(entry.lateByS)} old by then.`));
  } else if (status === 'on_time') lines.push(line(into ? sentence(into) : 'Said on time', 'strong'));
  else if (status === 'held') lines.push(line('Waiting for the straight', 'strong'));
  else if (status === 'queued') lines.push(line('Next on the radio', 'strong'));
  else if (status === 'withheld') {
    lines.push(line('Not said', 'strong'));
    lines.push(line('It could not be made to match the data, so it was held back.'));
  } else {
    lines.push(line('Never said', 'strong'));
    lines.push(line('It was out of date before the radio was free.'));
  }
  if (isNum(entry.heldS) && entry.heldS >= PART_S) {
    const until = RELEASED[entry.releasedBy] || 'for a better moment';
    lines.push(line(`It waited ${whole(entry.heldS)}, ${until}.`));
  }
  for (const other of call.radio) {
    if (other !== entry && HEARD.includes(other.status) && other.text) {
      lines.push(line(`${voice(other.agent)} also said: ${quoted(other.text)}`, 'quiet'));
    }
  }
  return lines;
}

/** `['locked up', 'spun the wheels']`. */
const didWords = (kinds) => Object.keys(ISSUES).filter((k) => kinds.includes(k))
  .map((k) => lowerFirst(ISSUES[k]));

/** The first lap after a call. `made`: the mistakes the call was about (`about`: it was about
 * any) that happened on it; `rest`: the other ones that did. */
function nextTime(cell, where, made, rest, about) {
  const again = didWords(made);
  if (cell.tone === 'off' && !made.includes('offtrack')) again.unshift('ran wide');
  if (cell.tone === 'loss') {
    const lost = `lost ${cell.mark.replace(/^\++/, '')} seconds there`;
    return `Lap ${cell.lap}: ${[lost, ...again.map((a) => `${a} again`)].join(' and ')}.`;
  }
  if (again.length) return `Lap ${cell.lap}: ${again.join(' and ')} there again.`;
  if (rest.length) {
    const fine = about ? 'it did not happen again' : 'no time lost';
    return `Lap ${cell.lap}: ${fine}, but you ${didWords(rest).join(' and ')} there.`;
  }
  return `Lap ${cell.lap}: no problem ${where.startsWith('Run ') ? 'there' : `at ${where}`}.`;
}

function stopped(data, calls, sheet, heard, lap) {
  const stop = sheet.rows[0].cells
    .find((c) => c.tone === 'stop' && (lap === null || c.lap < lap) && c.lap >= heard)?.lap;
  if (stop === undefined) {
    if (lap !== null && lap <= heard) return [line('The lap is not over yet.', 'quiet')];
    return [line(`You did not stop on lap ${heard}.`, 'strong')];
  }
  const lines = [line(`Pitted at the end of lap ${stop}.`, 'strong')];
  const entry = calls.find((c) => c.eventType === 'pit_entry' && c.lap === stop)?.payload.fuel;
  const left = calls.find(
    (c) => c.eventType === 'pit_exit' && [stop, stop + 1].includes(c.lap),
  )?.payload.fuel;
  if (isNum(left)) {
    const took = isNum(entry) ? `${integer(left - entry)} litres went in. ` : '';
    const after = (data.race || []).find((r) => r.lap === stop + 1);
    const enough = after && isNum(after.fuel_laps) && isNum(after.laps_total)
      && after.fuel_laps >= after.laps_total - after.lap;
    lines.push(line(`${took}You left with ${integer(left)}${enough ? ', enough to finish' : ''}.`));
  }
  return lines;
}

function didStep(data, calls, call, entry, lap) {
  if (!entry || !HEARD.includes(entry.status)) {
    return [line('Nothing to act on, because nothing was said.', 'quiet')];
  }
  const heard = lapAt(data, entry.airTime) || call.lap;
  if (!isNum(heard)) return [line('Too early to tell.', 'quiet')];
  const sheet = buildSheet(data, calls, lap);
  if (/^[^\w]*box\b/i.test(entry.text || '')) {
    return stopped(data, calls, sheet, Math.trunc(heard), lap);
  }
  // What the call is about: where its event happened, else the corner its words name.
  const topicList = topics(data, calls);
  const said = topicList.find((t) => t.call.id === call.id)?.said
    .find((s) => s.messageId === entry.messageId);
  const row = said && sheet.rows.find((r) => r.id === said.subject);
  if (!said?.advice || !row || !['corner', 'run'].includes(row.kind)) {
    return [line('Nothing to measure.', 'strong'),
      line('This call did not ask you to change how you drive.')];
  }
  const known = new Set(sheet.laps.filter((l) => l.known).map((l) => l.lap));
  const after = row.cells.filter((c) => c.lap > heard && known.has(c.lap));
  if (!after.length) {
    return [line(lap === null ? 'The race ended before you came back here.'
      : 'The next lap will show whether it helped.', 'quiet')];
  }
  const made = repeats(data, topicList, row.id, said.mistakes);
  const about = said.mistakes;
  const rest = repeats(data, topicList, row.id,
    Object.keys(ISSUES).filter((k) => !about.includes(k)));
  const first = after[0].lap;
  const lines = [line(nextTime(after[0], row.name, made.get(first) || [], rest.get(first) || [],
    about.length > 0), 'strong')];
  let since = 'It has not gone wrong there since.';
  if (after.slice(1).some((c) => rest.has(c.lap))) {
    since = about.length ? 'That has not happened there since.' : 'No time was lost there since.';
  }
  const again = after.slice(1).filter((c) => c.tone || made.has(c.lap)).length;
  if (after.length > 1) {
    lines.push(line(again
      ? `It went wrong again on ${again} of the ${after.length - 1} laps after that.`
      : since));
  }
  return lines;
}

// --- where the time went -------------------------------------------------------------

function wall(records, kind, data = {}) {
  const found = records.find((r) => r.kind === kind && isNum(r.wall_ms)
    && Object.entries(data).every(([k, v]) => obj(r.data)[k] === v));
  return found ? found.wall_ms / 1000 : null;
}

/** `{total, parts: [{name, seconds, bad}], rest, note}` in real seconds, or `null`. */
function timeSpent(call, entry, run, drafts, mine) {
  if (!entry || !HEARD.includes(entry.status)) return null;
  const began = wall(mine, 'race_event') || wall(mine, 'dispatch');
  const aired = wall(mine, 'radio_aired', { message_id: entry.messageId });
  if (began === null || aired === null || aired <= began) return null;
  const total = aired - began;
  const parts = [];
  const add = (what, seconds, bad = false) => parts.push({ name: what, seconds, bad });
  const waiting = isNum(entry.heldS) && entry.heldS > 0
    ? 'Waiting for the straight' : 'Waiting for the radio';
  const timed = drafts.filter((d) => d.seconds !== null);
  if (run && timed.length) {
    const writing = sum(timed.map((d) => d.seconds));
    const ended = wall(mine.filter((r) => r.run_id === run.runId), 'run_end');
    if (ended !== null) {
      const busy = ended - (run.latencyMs || writing * 1000) / 1000 - began;
      if (busy >= PART_S) add(`The ${voice(run.agent).toLowerCase()} was busy`, busy);
    }
    const names = timed.length > 1 ? ['First draft', 'Second draft', 'Third draft'] : ['Writing'];
    timed.forEach((d, i) => add(names[Math.min(i, names.length - 1)], d.seconds, i > 0));
    if (ended !== null && aired - ended >= PART_S) add(waiting, aired - ended);
  }
  if (!run && total >= PART_S) add(waiting, total);
  let note = '';
  if (isNum(entry.airTime) && isNum(call.sessionTime)) {
    const rate = (entry.airTime - call.sessionTime) / total;
    if (rate >= FAST_REPLAY && total >= 1) {
      const times = rate >= 1.7 && rate <= 2.3 ? 'double' : `${num(rate, 1)} times real`;
      note = `This replay ran at ${times} speed, which made the call later than it would be in a `
        + 'live race.';
    }
  }
  return { total, parts, rest: Math.max(0, total - sum(parts.map((p) => p.seconds))), note };
}

function restText(spent, run) {
  if (!run) return 'Fixed words need no thinking time.';
  if (spent.rest < 0.1) return 'Everything else took less than a tenth of a second.';
  return `Everything else took ${num(spent.rest, 1)} seconds.`;
}

// --- not every problem goes round ----------------------------------------------------

/**
 * Up to four real moments of this race that stopped earlier in the loop:
 * `[{where, title, text}]`, the ones nearest in time to `call`.
 */
export function others(payload, calls, call, lap = null) {
  const data = payload || {};
  const topicList = topics(data, calls);
  const near = isNum(call.lap) ? call.lap : 0;
  const seen = topicList.filter((t) => t.call.id !== call.id && isNum(t.lap) && t.lap >= 1);
  const closest = (test) => {
    let best = null;
    for (const t of seen) {
      if (!test(t.call)) continue;
      const [a, b] = [Math.abs(t.lap - near), best && Math.abs(best.lap - near)];
      if (!best || a < b || (a === b && t.lap < best.lap)) best = t;
    }
    return best;
  };
  const where = (t) => {
    const segment = (data.segments || []).find((s) => s.id === t.subject);
    const what = offMapName(t.call)
      || (segment ? segmentName(segment) : lowerFirst(happened(t.call)));
    return `Lap ${t.call.lap}, ${what}`;
  };
  const out = [];
  const held = closest((c) => c.route === 'skipped' && c.agents[0].reason === 'cooldown');
  if (held) {
    const why = heldBack(held.call, topicList).replace(/^Held back\. /, '');
    out.push({
      where: where(held),
      title: 'Held back',
      text: `${happened(held.call)}, but ${lowerFirst(why)}. It waits so it doesn't talk over you.`,
    });
  }
  const instant = (c) => c.route === 'instant' && c.radio[0].text;
  const asked = closest((c) => c.eventType === 'driver_question' && instant(c));
  if (asked) {
    const c = asked.call;
    out.push({
      where: `Lap ${c.lap}, ${quoted(c.payload.text || 'a question')}`,
      title: 'Answered with no AI',
      text: `A plain number lookup: ${quoted(c.radio[0].text)}`,
    });
  }
  const fixed = closest((c) => c.eventType !== 'driver_question' && instant(c));
  if (fixed) {
    out.push({
      where: where(fixed),
      title: 'Fixed words, no AI',
      text: `${quoted(fixed.call.radio[0].text)} Flags and incidents skip the drafting step.`,
    });
  }
  let nobody = null;
  for (const row of buildSheet(data, calls, lap).rows) {
    if (!['corner', 'run'].includes(row.kind)) continue;
    for (const r of rounds(data, calls, row.id, lap)) {
      if (r.silent !== NO_RULE) continue;
      const { mark } = row.cells.find((c) => c.lap === r.lap);
      const cost = Number(mark.replace(/^\++/, '')) || 0;
      if (!nobody || cost > nobody.cost) nobody = { cost, name: row.name, r };
    }
  }
  if (nobody) {
    out.push({
      where: `Lap ${nobody.r.lap}, ${nobody.name}`,
      title: 'Nobody was asked',
      text: `${nobody.r.saw}. No rule watches for that yet, so it only shows on the sheet.`,
    });
  }
  return out;
}

// --- the page ------------------------------------------------------------------------

/** The agent's own written reason: `{title, text, risks}`; `null` without one. */
function reasonOf(run, mine) {
  if (!run || ['withheld', 'failed'].includes(run.factCheck)) return null;
  const last = mine.filter((r) => r.kind === 'validate' && r.run_id === run.runId).at(-1);
  if (!last) return null;
  const output = obj(last.data.output_full);
  const text = plain(output.rationale || output.detail_text);
  if (!text) return null;
  const who = voice(run.agent);
  return {
    title: `${who === 'Pit wall' ? who : `The ${who.toLowerCase()}`}'s full reason`,
    text: quoted(text),
    risks: (output.risks || []).filter(Boolean).map((r) => `${plain(r).replace(/\.+$/, '')}.`),
  };
}

/** `[lap, session time]` at which the lap a call was heard on started. */
function heardStart(data, entry) {
  const lap = entry ? lapAt(data, entry.airTime) : null;
  if (lap === null) return null;
  const at = (n) => (data.laps || []).find((r) => r.lap === n);
  if (isNum(at(lap)?.start_s)) return [lap, at(lap).start_s];
  const before = at(lap - 1); // the lap being driven is not in the sheet yet
  return isNum(before?.start_s) && isNum(before?.time_s) ? [lap, before.start_s + before.time_s] : null;
}

/**
 * The page for one call: `{title, sub, sentBack, steps: [{key, title, lines}], spent,
 * spentText, reason, others}`. `lap` is the lap the car is on (`null`: the race is over).
 */
export function build(payload, callList, call, records = null, shownLap = null) {
  const data = payload || {};
  const calls = callList || [];
  const lap = shownLap ?? null;
  const mine = ofCall(records, call);
  const entry = mainEntry(call);
  const run = mainRun(call, entry);
  const drafts = run ? draftsOf(call, run, mine) : [];
  const sentBack = drafts.slice(0, -1).filter((d) => !d.ok).length;
  const spent = timeSpent(call, entry, run, drafts, mine);

  const words = name(call, entry);
  let title = 'Why nothing was said';
  if (words && entry.status !== 'withheld') title = `How ${quoted(words)} was made`;
  else if (call.status === 'working') title = 'A call in the making';

  let total = spent?.total ?? null;
  if (total === null && entry && HEARD.includes(entry.status)
    && isNum(call.sessionTime) && isNum(entry.airTime)) total = entry.airTime - call.sessionTime;
  let sub = 'It never reached the radio.';
  if (total !== null) {
    const noticed = call.eventType === 'driver_question' ? 'you asking' : 'the car noticing';
    sub = `${total >= 1 ? whole(total) : 'Less than a second'} from ${noticed} to the words in `
      + 'your ear.';
  } else if (call.status === 'working') sub = 'It has not been said yet.';
  if (sentBack) sub += ` ${sentBack === 1 ? 'One draft was' : `${sentBack} drafts were`} sent back.`;

  const step = (key, heading, lines) => ({ key, title: heading, lines });
  return {
    title,
    sub,
    sentBack,
    steps: [
      step('car', '1. The car', carStep(data, call)),
      step('who', '2. Who takes it', whoStep(call)),
      step('write', '3. Write the call', writeStep(run, drafts, mine, entry)),
      step('check', '4. Check the facts', checkStep(run, drafts, entry)),
      step('radio', '5. On the radio', radioStep(call, entry, heardStart(data, entry))),
      step('did', '6. What you did', didStep(data, calls, call, entry, lap)),
    ],
    spent,
    spentText: spent ? `${restText(spent, run)} ${spent.note}`.trimEnd() : '',
    reason: reasonOf(run, mine),
    others: others(data, calls, call, lap),
  };
}
