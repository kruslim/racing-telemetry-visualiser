/** The parts of "After the race" as DOM, from shared/after-model.js. Drawing only. */

import { clear, el } from '../pitwall/dom.js';
import { button } from './page.js';

/** Where the time went: one bar on a wide screen, a list of bars on a phone. */
export function renderWhere(host, where) {
  clear(host);
  host.hidden = !where;
  if (!where) return;
  const bar = el('div', 'where-bar');
  bar.style.setProperty('--parts', where.parts.map((p) => `minmax(76px, ${p.seconds}fr)`).join(' '));
  const top = Math.max(...where.parts.map((p) => p.seconds));
  for (const p of where.parts) {
    const part = el('div', `where-part ${p.tone}`);
    const fill = el('div', 'fill');
    fill.style.setProperty('--share', `${(p.seconds / top) * 100}%`);
    fill.title = `${p.name}, ${p.value} s`;
    fill.append(el('span', 'name', p.name), el('span', 'value', p.value));
    part.append(fill, el('span', 'out name', p.name), el('span', 'out value', p.value));
    bar.append(part);
  }
  const words = el('div');
  words.append(el('h2', '', where.title), el('p', 'quiet', where.text));
  host.append(words, bar);
}

/** The three most expensive parts of the track, and what already goes well. */
export function renderWork(host, cards, keep, onOpen) {
  clear(host);
  host.hidden = !cards.length;
  const row = el('div', 'cards');
  for (const c of cards) {
    const card = el('article', 'work');
    const line = el('div', 'line');
    line.append(el('h3', '', c.name), el('div', 'cost', c.cost));
    const open = button('See what happened there', 'more-link', () => onOpen(c.id));
    open.setAttribute('aria-label', `See what happened at ${c.name}`);
    card.append(line, el('p', '', c.text), open);
    row.append(card);
  }
  host.append(el('h2', '', 'Work on these next'), row);
  if (keep) host.append(el('p', 'quiet', `Keep doing this: ${keep.title}. ${keep.body}`));
}

/** Did the pit wall help? One line per subject. */
export function renderHelped(host, helped) {
  clear(host);
  host.append(el('h2', '', 'Did the pit wall help?'));
  if (helped.rows.length) {
    const table = el('div', 'helped');
    const heads = el('div', 'heads');
    for (const text of ['Subject', 'Told', 'What happened next', 'Verdict']) heads.append(el('span', '', text));
    table.append(heads);
    for (const r of helped.rows) {
      const row = el('div');
      const next = el('span', 'next');
      const told = r.told ? `Told ${r.toldText.toLowerCase()}. ` : '';
      next.append(el('span', 'dot', told), document.createTextNode(`${r.what}.`));
      row.append(el('span', 'name', r.name), el('span', 'told', r.toldText), next,
        el('span', `verdict ${r.tone}`, r.verdict));
      table.append(row);
    }
    host.append(table);
  }
  host.append(el('p', 'quiet', helped.note));
}
