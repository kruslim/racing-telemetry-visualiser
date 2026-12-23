/**
 * The Race screen on the web: what matters right now (the December 2026 redesign).
 *
 * Drawing only. Every block comes from shared/race-model.js (pinned with the desktop's
 * model/race.py by the view golden file) over the race-state snapshot, the detector
 * events and the call strips (shared/call-model.js); nothing here is an agent's claim
 * except the on-air lines, which are labelled as what aired. Text goes in through
 * textContent.
 */

import { clear, el, setText } from '../pitwall/dom.js';
import {
  agentChips,
  agentName,
  agentsOffNote,
  carCard,
  fieldNote,
  fuelCard,
  header,
  nextAction,
  onAir,
  tyreCard,
  watch,
  working,
} from '../shared/race-model.js';

const q = (role) => document.querySelector(`[data-role="${role}"]`);

function figure(label, value, small = '', cls = '') {
  const box = el('div', 'figure');
  const v = el('div', `v ${cls}`.trim(), value);
  if (small) v.append(el('small', '', small));
  box.append(el('div', 'kicker', label), v);
  return box;
}

function renderHeader(view, phase) {
  const host = q('race-header');
  clear(host);
  const last = figure('Last lap', view.last);
  if (view.lastDelta) last.querySelector('.v').append(el('small', `tone-${view.lastTone}`, view.lastDelta));
  host.append(
    figure('Lap', view.lap, '', 'big'),
    figure('Position', view.position, '', 'big'),
    figure(view.remainingLabel.toLowerCase().replace(/^./, (c) => c.toUpperCase()), view.remaining, view.remainingNote),
    last,
    figure('Best', view.best, view.bestNote, 'tone-best'),
  );
  const flag = el('div', `flag-chip ${phase === 'green' ? '' : phase || 'unknown'}`.trim(), view.flag);
  const where = el('div', 'where');
  where.append(flag);
  host.append(where);
}

function renderAction(action) {
  const host = q('next-action');
  clear(host);
  host.className = `next-action ${action.tone === 'bad' ? '' : 'calm'}`.trim();
  const kicker = el('div', 'kicker', 'Next action');
  if (action.source) kicker.append(el('span', '', action.source));
  host.append(kicker, el('div', 'headline', action.headline), el('div', 'why', action.detail));
  if (action.confirming) host.append(el('div', 'confirm', `● ${action.confirming}`));
}

function renderCards(cards) {
  const host = q('race-cards');
  clear(host);
  for (const c of cards) {
    const box = el('section', 'card race-card');
    const top = el('div', 'top');
    top.append(el('span', 'kicker', c.title), el('span', `badge tone-${c.tone}`, c.status));
    box.append(top, el('div', 'v', c.value), el('div', 'text', c.detail));
    host.append(box);
  }
}

function renderWatch(items) {
  const host = q('watch');
  clear(host);
  q('watch-card').hidden = !items.length;
  for (const item of items) {
    const row = el('div', `watch-item ${item.tone}`);
    const body = el('div');
    body.append(el('div', 'title', item.title), el('div', 'text', item.detail));
    row.append(body);
    host.append(row);
  }
}

function renderPitwall(calls, status, now) {
  const chips = q('agent-chips');
  clear(chips);
  for (const c of agentChips(calls, status, now)) chips.append(el('span', `chip ${c.agent} ${c.state}`, c.text));
  setText(q('agents-off'), agentsOffNote(status));

  const busy = q('working');
  clear(busy);
  for (const w of working(calls, now)) {
    const box = el('div', 'thinking');
    const top = el('div', 'top');
    const who = el('span', '');
    who.append(el('span', `agent-name ${w.agent}`, agentName(w.agent)), document.createTextNode(` · ${w.state}`));
    top.append(who, el('span', 'secs', w.elapsedS != null ? `${Math.round(w.elapsedS)} s` : ''));
    box.append(top, el('div', '', w.because));
    if (w.checked) box.append(el('div', 'checked', `${w.checked} ✓`));
    busy.append(box);
  }

  const list = q('on-air-list');
  clear(list);
  const lines = onAir(calls);
  if (!lines.length) list.append(el('div', 'muted', 'Nothing has aired yet.'));
  for (const line of lines) {
    const item = el('div', 'item');
    const meta = el('div', 'meta');
    meta.append(
      el('span', `agent-name ${line.agent}`, line.name),
      document.createTextNode(`  ${line.when}  `),
      el('span', line.timingTone === 'warn' ? 'late' : '', line.timing),
      document.createTextNode(line.because ? ` · ${line.because}` : ''),
    );
    item.append(meta, el('div', 'said', line.text));
    list.append(item);
  }
}

/** Paint the whole screen from the latest snapshot, events (newest first) and calls. */
export function renderRace({ state, events, calls, status, now }) {
  const s = state || {};
  renderHeader(header(s), (s.flags || {}).phase);
  renderAction(nextAction(s, calls, now));
  renderCards([fuelCard(s), tyreCard(s), carCard(s)]);
  renderWatch(watch(s, events, calls));
  setText(q('field-note'), fieldNote(s));
  renderPitwall(calls, status, now);
  const session = s.session || {};
  const replay = (s.session && s.session.source) || '';
  setText(q('race-context'), [replay, session.track_name || session.track, s.player && s.player.car_name].filter(Boolean).join(' · ') || '—');
}
