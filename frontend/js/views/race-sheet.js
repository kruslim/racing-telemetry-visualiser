/**
 * The race sheet and the story of its chosen row, as DOM. Drawing only: the rows, cells
 * and sentences come from shared/sheet-model.js.
 *
 * On a phone each row is a button with its laps as a strip, and the story opens under the
 * row that was tapped; on a wider screen it is a table with the story beside it. Both are
 * the same elements, laid out by design.css.
 */

import { clear, el } from '../pitwall/dom.js';
import { plural } from '../shared/sheet-model.js';
import { PHONE, button, svg } from './page.js';

/** The pace line is drawn against at least this much time lost (s). */
const PACE_MIN_S = 10;
const PACE_H = 87;
const LEGEND = [
  ['loss', 'Lost half a second or more, taller is worse'],
  ['off', 'Off the track, little or no time lost'],
  ['band', 'Laps you can stop on'],
  ['dot', 'The pit wall told you'],
];

/** What a cell says in words. */
function tip(row, cell) {
  const parts = [];
  if (cell.tone === 'loss') parts.push(`lost ${cell.mark.replace(/^\++/, '')} s`);
  else if (cell.tone === 'off') parts.push('off the track, little or no time lost');
  else if (cell.tone === 'stop') parts.push('pit stop');
  else if (cell.tone === 'planned') parts.push('planned pit stop');
  if (cell.band && !['stop', 'planned'].includes(cell.tone)) parts.push('you can stop on this lap');
  if (cell.told) parts.push(`the pit wall spoke ${cell.told === 1 ? 'once' : `${cell.told} times`}`);
  return `${row.name}, lap ${cell.lap}: ${parts.join(', ') || 'nothing to report'}`;
}

/** How far the race is; without a known length the current lap is the last column. */
function lapsText(sheet) {
  if (sheet.lap === null) return plural(sheet.lapCount, 'lap');
  return sheet.lapCount > sheet.lap ? `Lap ${sheet.lap} of ${sheet.lapCount}` : `Lap ${sheet.lap}`;
}

export class RaceSheet {
  /** `onRow(id, lap)`: a row was chosen, on `lap` when one of its cells was; `onLap(lap)`. */
  constructor(host, { onRow = () => {}, onLap = null } = {}) {
    this.host = host;
    this.onRow = onRow;
    this.onLap = onLap;
    this.sheet = null;
    this.selected = null;
    this.open = false; // phones: the story is shown under the chosen row
    this.story = null;
    this.drawn = '';
    host.classList.add('rs');
    PHONE.addEventListener('change', () => this.placeStory());
  }

  /** The story panel that belongs to this sheet; `side` is its place on a wide screen. */
  attach(story, side) {
    this.story = story;
    this.side = side;
    this.placeStory();
  }

  row(id = this.selected) {
    return this.sheet?.rows.find((r) => r.id === id) ?? null;
  }

  setSheet(sheet) {
    const next = JSON.stringify(sheet);
    if (next === this.drawn) return;
    const lapMoved = sheet.lap !== this.sheet?.lap;
    this.drawn = next;
    this.sheet = sheet;
    if (!this.row()) this.selected = sheet.rows[0]?.id ?? null;
    this.draw(lapMoved);
  }

  select(id) {
    if (id === this.selected || !this.row(id)) return;
    this.selected = id;
    this.mark();
  }

  draw(follow) {
    const { sheet, host } = this;
    const focused = host.contains(document.activeElement) ? document.activeElement.dataset.row : null;
    const at = this.scroller?.scrollLeft ?? 0;
    this.story?.root.remove();
    clear(host);
    const title = el('div', 'rs-title');
    title.append(el('h2', '', 'Race sheet'), el('span', 'quiet', lapsText(sheet)));
    this.scroller = el('div', 'rs-scroll scrolls');
    const table = el('div', 'rs-table');
    table.style.setProperty('--laps', String(Math.max(1, sheet.laps.length)));
    table.append(this.header(), this.times(), this.pace(), ...sheet.rows.map((r) => this.problem(r)));
    this.scroller.append(table);
    host.append(title, this.scroller);
    const quiet = [sheet.quietText, ...sheet.notes].filter(Boolean).join('. ');
    if (quiet) host.append(el('div', 'rs-quiet', quiet));
    const legend = el('div', 'rs-legend');
    for (const [kind, text] of LEGEND) {
      const item = el('span');
      item.append(el('i', kind), document.createTextNode(text));
      legend.append(item);
    }
    host.append(legend);
    this.mark();
    this.scroller.scrollLeft = at;
    if (follow) this.follow();
    if (focused) host.querySelector(`[data-row="${CSS.escape(focused)}"]`)?.focus({ preventScroll: true });
  }

  /** Keep the current lap, and a few after it, in view. */
  follow() {
    const now = this.host.querySelector('.rs-lap.now');
    if (!now || this.scroller.scrollWidth <= this.scroller.clientWidth) return;
    const right = now.offsetLeft + now.offsetWidth * 4;
    this.scroller.scrollLeft = Math.max(0, right - this.scroller.clientWidth);
  }

  line(kind, name, cells, cost) {
    const row = el('div', `rs-row ${kind}`);
    const label = el('div', 'rs-name');
    const value = el('div', 'rs-cost');
    label.append(...name);
    value.append(...cost);
    row.append(label, cells, value);
    return row;
  }

  header() {
    const cells = el('div', 'rs-cells');
    for (const lap of this.sheet.laps) {
      const cls = ['rs-lap'];
      if (lap.current) cls.push('now');
      else if (!lap.known && this.sheet.lap !== null) cls.push('later');
      if (lap.lap === 1 || lap.lap % 5 === 0) cls.push('fifth');
      const node = this.onLap && lap.known
        ? button(String(lap.lap), cls.join(' '), () => this.onLap(lap.lap))
        : el('div', cls.join(' '), lap.lap);
      if (this.onLap && lap.known) node.title = `Look at lap ${lap.lap}`;
      cells.append(node);
    }
    return this.line('top', [el('div', 'rs-top', 'Lap')], cells,
      [el('span', 'rs-head', this.sheet.lap === null ? 'Cost' : 'Cost so far')]);
  }

  times() {
    const cells = el('div', 'rs-cells');
    for (const lap of this.sheet.laps) {
      cells.append(el('div', `rs-time${lap.current ? ' now-col' : ''}`, lap.behind));
    }
    return this.line('top times', [el('div', 'rs-under', 'Lap time')], cells,
      [el('span', 'rs-sub', 'vs your best lap')]);
  }

  pace() {
    const { laps, pace } = this.sheet;
    const cells = el('div', 'rs-pace');
    const n = Math.max(1, laps.length);
    const now = laps.findIndex((l) => l.current);
    if (now >= 0) {
      const column = el('div', 'now-col');
      column.style.left = `${(now / n) * 100}%`;
      column.style.width = `${100 / n}%`;
      cells.append(column);
    }
    const chart = svg('svg', { viewBox: `0 0 ${n} ${PACE_H}`, preserveAspectRatio: 'none', 'aria-hidden': 'true' });
    chart.append(svg('line', { x1: 0, x2: n, y1: 8, y2: 8, class: 'zero' }));
    if (pace.points.length) {
      const scale = (PACE_H - 20) / Math.max(PACE_MIN_S, ...pace.points.map((p) => p.lost));
      const index = new Map(laps.map((l, i) => [l.lap, i]));
      const points = pace.points.map((p) => `${index.get(p.lap) + 0.5},${8 + p.lost * scale}`);
      chart.append(svg('polyline', { points: ['0,8', ...points].join(' '), class: 'lost' }));
    }
    cells.append(chart);
    const name = el('div', 'rs-under');
    name.append(el('b', 'rs-head', 'Pace'), document.createTextNode('total time lost'));
    name.firstChild.style.color = 'var(--ink)';
    return this.line('pace', [name], cells,
      [el('b', 'rs-head', pace.label), el('span', 'rs-sub', 'a flat line is your best pace')]);
  }

  problem(row) {
    const cells = el('div', 'rs-cells');
    for (const cell of row.cells) {
      const node = el('div', `rs-cell${cell.current ? ' now-col' : ''}`);
      node.dataset.lap = String(cell.lap);
      node.title = tip(row, cell);
      const box = el('div', `rs-box ${cell.band}`.trim());
      if (cell.tone) {
        const mark = el('span', `rs-mark ${cell.tone}`, cell.mark);
        if (cell.size) mark.style.setProperty('--size', String(cell.size));
        box.append(mark);
      }
      const dots = el('div', 'rs-dots');
      for (let i = 0; i < cell.dots; i += 1) dots.append(el('i'));
      node.append(box, dots);
      cells.append(node);
    }
    cells.setAttribute('aria-hidden', 'true'); // the row's button says it in words
    const pick = button(row.name, 'rs-pick');
    pick.dataset.row = row.id;
    pick.setAttribute('aria-label', `${row.name}: ${row.head}, ${row.sub}`);
    const line = this.line('pick', [pick], cells,
      [el('span', 'rs-head', row.head), el('span', 'rs-sub', row.sub)]);
    line.dataset.id = row.id;
    line.addEventListener('click', (event) => {
      if (event.target.closest('.story')) return;
      const lap = PHONE.matches ? null : event.target.closest('[data-lap]')?.dataset.lap;
      const same = this.selected === row.id;
      this.open = !(same && this.open);
      this.selected = row.id;
      this.mark();
      this.onRow(row.id, lap ? Number(lap) : null);
    });
    return line;
  }

  mark() {
    for (const line of this.host.querySelectorAll('.rs-row.pick')) {
      const chosen = line.dataset.id === this.selected;
      line.classList.toggle('chosen', chosen && (!PHONE.matches || this.open));
      const pick = line.querySelector('.rs-pick');
      if (PHONE.matches) {
        pick.setAttribute('aria-expanded', String(chosen && this.open));
        pick.removeAttribute('aria-pressed');
      } else {
        pick.setAttribute('aria-pressed', String(chosen));
        pick.removeAttribute('aria-expanded');
      }
    }
    this.placeStory();
  }

  placeStory() {
    if (!this.story) return;
    const { root } = this.story;
    if (!PHONE.matches) {
      if (root.parentNode !== this.side) this.side.append(root);
      return;
    }
    const line = this.open && [...this.host.querySelectorAll('.rs-row.pick')]
      .find((r) => r.dataset.id === this.selected);
    if (!line) root.remove();
    else if (root.parentNode !== line) line.append(root);
  }
}

/** The chosen row, lap by lap: what happened, who said what, or why nobody did. */
export class RowStory {
  constructor({ onCall = () => {} } = {}) {
    this.onCall = onCall;
    this.root = el('section', 'story');
    this.root.setAttribute('aria-label', 'What happened, lap by lap');
    this.title = el('h2');
    this.sub = el('div', 'quiet');
    this.list = el('div');
    this.foot = el('div', 'story-foot');
    this.root.append(this.title, this.sub, this.list, this.foot);
    this.drawn = '';
  }

  setStory(row, rounds) {
    this.title.textContent = row ? row.name : '';
    this.sub.textContent = row ? `${row.head}, ${row.sub}` : '';
    const next = JSON.stringify([row?.id, rounds]);
    if (next === this.drawn) return; // keep the reader's place
    this.drawn = next;
    clear(this.list);
    if (!rounds.length) this.list.append(el('p', 'quiet round-none', 'Nothing has gone wrong here yet.'));
    for (const r of rounds) this.list.append(this.round(r));
  }

  round(r) {
    const box = el('div', 'round');
    box.append(el('div', 'lap', `Lap ${r.lap}`));
    if (r.saw) box.append(el('div', 'saw', r.saw));
    for (const s of r.said) {
      const late = s.status === 'late' ? ' (said late)' : '';
      box.append(el('div', 'said', `${s.who}${late}: \u201c${s.text}\u201d`));
    }
    if (r.silent) box.append(el('div', 'quiet', `${r.silent}.`));
    if (r.said.length) {
      box.append(button('See how this call was made', 'more-link', () => this.onCall(r.callId)));
    }
    return box;
  }
}
