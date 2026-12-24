/**
 * The Pitwall screen's view rules: summary cards, race-long lanes and topic filters.
 *
 * The Pitwall answers "why did an agent say that?". Its unit is the call strip
 * (call-model.js); this module adds the three things around the strips:
 *
 * - `cards(calls)`: the funnel as cards, from what the race engine noticed to what
 *   went on air, with the reasons in the driver's words;
 * - `lanes(calls)` and `lapMarks(calls)`: every call across the race, one lane per
 *   agent plus the driver's own questions, for the race-long chart;
 * - `TOPICS`, `filterCalls` and `topicCounts`: the filter list beside the strips.
 *
 * Pure: no DOM, no clock. The desktop runs a Python port of this module
 * (src/rtv/desktop/model/pitwall.py); both pass tests/fixtures/view_golden/pitwall.json.
 */

import { clock, humanise, integer, isNum, num } from '../pitwall/format.js';
import { SKIP_REASONS, summary, visible } from './call-model.js';

/** The lanes of the race-long chart, top to bottom: [key, title]. */
export const LANES = [
  ['strategist', 'Strategist'],
  ['vehicle_engineer', 'Engineer'],
  ['spotter', 'Spotter'],
  ['coach', 'Coach'],
  ['race_control', 'Race control'],
  ['you', 'You asked'],
];

/** The filter list: [key, label]. Each owns a slice of the calls. */
export const TOPICS = [
  ['all', 'All calls'],
  ['strategist', 'Strategist: fuel, stop'],
  ['coach', 'Coach: driving'],
  ['vehicle_engineer', 'Engineer: car, tyres'],
  ['spotter', 'Spotter, race control'],
  ['questions', 'Your questions'],
  ['trouble', 'Late, fixed or dropped'],
];

const TOPIC_AGENTS = {
  strategist: ['strategist'],
  coach: ['coach'],
  vehicle_engineer: ['vehicle_engineer'],
  spotter: ['spotter', 'race_control'],
};

/** The routing rules, in short (docs/PITWALL.md), shown under the filters. */
export const RULES = 'Each kind of moment goes to the agent that owns it. Agents never talk to each '
  + 'other; each hears the last few radio calls. Every number is checked against the '
  + 'data before it airs. A call over 20 s old airs marked late; one that is no longer '
  + 'true is dropped.';

const SKIPPED_WHY = {
  cooldown: 'the agent had just spoken on it',
  already_told: 'the driver already had this tip',
  disabled: 'the agent was turned off',
  roster: 'the agent was not on for this session',
  dropped: 'a newer moment replaced it',
};

const GONE = ['dropped', 'superseded', 'withheld'];

/** Counter.most_common(n) keys, ties in first-seen order (as Python's Counter). */
function top(counts, n) {
  return [...counts.entries()]
    .map(([k, v], i) => [k, v, i])
    .sort((a, b) => b[1] - a[1] || a[2] - b[2])
    .slice(0, n)
    .map(([k]) => k);
}

function bump(counts, key) {
  counts.set(key, (counts.get(key) || 0) + 1);
}

/** The funnel as cards: [{key, value, text, late?}], left to right. */
export function cards(calls) {
  const s = summary(calls);
  const quiet = new Map();
  for (const c of calls) if (c.route === 'none' || c.route === 'blocked') bump(quiet, c.eventType);
  const examples = top(quiet, 2).filter(Boolean).map(humanise);
  const noCall = `needed no call${examples.length ? ` (${examples.join(', ')}…)` : ''}`;
  const why = new Map();
  for (const call of calls) {
    if (call.route !== 'skipped') continue;
    for (const entry of call.agents) {
      if (entry.status === 'skipped') bump(why, entry.reason || '');
      else if (entry.status === 'dropped') bump(why, 'dropped');
    }
  }
  const reasons = top(why, 2).map((k) => SKIPPED_WHY[k] ?? SKIP_REASONS[k] ?? humanise(k));
  const skipped = `skipped${reasons.length ? `: ${reasons.join(' or ')}` : ''}`;
  const mean = s.meanRunS;
  const toAgent = `handed to an AI agent${mean != null ? `, ${num(mean, 1)} s average to answer` : ''}`;
  let onAir = 'calls on air';
  const extras = [];
  if (s.fixed) {
    extras.push(`${s.fixed} ${s.fixed === 1 ? 'was' : 'were'} caught by the fact check and fixed first`);
  }
  if (s.dropped) extras.push(`${s.dropped} dropped as out of date`);
  if (extras.length) {
    onAir += `. ${extras[0].charAt(0).toUpperCase()}${extras[0].slice(1)}`;
    if (extras.length > 1) onAir += `; ${extras[1]}`;
  }
  return [
    { key: 'noticed', value: s.noticed, text: 'things the race engine noticed (rules, no AI)' },
    { key: 'no_call', value: s.noCall, text: noCall },
    { key: 'instant', value: s.instant, text: 'instant calls from a fixed phrase, no AI' },
    { key: 'to_agent', value: s.toAgent, text: toAgent },
    { key: 'skipped', value: s.skipped, text: skipped },
    { key: 'on_air', value: s.onAir, text: onAir, late: s.late },
  ];
}

function airWords(entry) {
  const { status } = entry;
  if (status === 'on_time') return 'on time';
  if (status === 'late') return isNum(entry.lateByS) ? `${integer(entry.lateByS)} s late` : 'late';
  if (status === 'queued' || status === 'held') return 'queued';
  return { dropped: 'dropped', superseded: 'replaced', withheld: 'withheld' }[status];
}

function when(call) {
  return `${clock(call.sessionTime)}${call.lap != null ? ` · lap ${call.lap}` : ''}`;
}

/** Every call across the race as points: [{lane, t, status, callId, label}]. */
export function lanes(calls) {
  const known = new Set(LANES.map(([k]) => k));
  const out = [];
  for (const call of calls) {
    if (!isNum(call.sessionTime)) continue;
    if (call.eventType === 'driver_question') {
      out.push({
        lane: 'you',
        t: call.sessionTime,
        status: 'asked',
        callId: call.id,
        label: `${when(call)} · You asked ${call.detail}`.trimEnd(),
      });
    }
    for (const entry of call.radio) {
      if (!known.has(entry.agent)) continue;
      const status = GONE.includes(entry.status) ? 'dropped' : entry.status;
      const text = entry.text ? `: "${entry.text}"` : '';
      out.push({
        lane: entry.agent,
        t: call.sessionTime,
        status,
        callId: call.id,
        label: `${when(call)} · ${call.title} · ${humanise(entry.agent)}${text} (${airWords(entry)})`,
      });
    }
  }
  return out;
}

/** [[lap, sessionTime]] where each lap started, from the race engine's lap events. */
export function lapMarks(calls) {
  const marks = new Map();
  for (const call of calls) {
    if (call.eventType === 'lap_completed' && call.lap != null && isNum(call.sessionTime)
      && !marks.has(call.lap)) {
      marks.set(call.lap, call.sessionTime);
    }
  }
  if (!marks.size) {
    for (const call of calls) {
      if (call.lap == null || !isNum(call.sessionTime)) continue;
      if (!marks.has(call.lap) || call.sessionTime < marks.get(call.lap)) {
        marks.set(call.lap, call.sessionTime);
      }
    }
  }
  return [...marks.entries()].sort((a, b) => a[0] - b[0] || a[1] - b[1]);
}

function voiced(call, agents) {
  return call.agents.some((a) => agents.includes(a.agent))
    || call.radio.some((r) => agents.includes(r.agent));
}

function trouble(call) {
  return ['fixed', 'failed', 'withheld'].includes(call.factCheck)
    || call.radio.some((r) => r.status === 'late' || GONE.includes(r.status));
}

export function inTopic(call, topic) {
  if (topic in TOPIC_AGENTS) return voiced(call, TOPIC_AGENTS[topic]);
  if (topic === 'questions') return call.eventType === 'driver_question';
  if (topic === 'trouble') return trouble(call);
  return true;
}

/** The strips for a topic, newest first (only calls worth a strip). */
export function filterCalls(calls, topic = 'all') {
  return visible(calls).filter((c) => inTopic(c, topic));
}

export function topicCounts(calls) {
  const shown = visible(calls);
  const out = {};
  for (const [key] of TOPICS) out[key] = shown.filter((c) => inTopic(c, key)).length;
  return out;
}

/** The lanes a topic is about, to dim the rest of the chart; null keeps them all. */
export function topicLanes(topic) {
  if (topic in TOPIC_AGENTS) return [...TOPIC_AGENTS[topic]];
  if (topic === 'questions') return ['you'];
  return null;
}
