/** The top of the Race page as DOM, from shared/board-model.js. Drawing only. */

import { clear, el } from '../pitwall/dom.js';
import { button } from './page.js';

export function renderBoard(host, view, onHow) {
  const next = JSON.stringify(view);
  if (host.dataset.drawn === next) return;
  host.dataset.drawn = next;
  clear(host);
  host.className = `board${view.act ? ' act' : ''}`;
  const head = el('h1', '', view.head);
  head.setAttribute('aria-live', 'polite');
  host.append(head);
  if (view.sub) host.append(el('div', 'sub', view.sub));
  if (view.air) host.append(el('div', 'air', view.air));
  if (view.callId) {
    host.append(button('See how this call was made', 'more-link', () => onHow(view.callId)));
  }
}

export function renderFacts(host, facts, cars) {
  const next = JSON.stringify([facts, cars]);
  if (host.dataset.drawn === next) return;
  host.dataset.drawn = next;
  clear(host);
  const row = el('div', 'facts');
  for (const f of facts) {
    const box = el('div', 'fact');
    box.append(el('div', 't', f.title), el('div', 'v', f.value), el('div', 'note', f.note));
    row.append(box);
  }
  const line = el('div', `cars${cars.known ? '' : ' unknown'}`);
  if (cars.known) {
    for (const [name, car] of [['Ahead', cars.ahead], ['Behind', cars.behind]]) {
      line.append(document.createTextNode(`${name} `), el('b', car.bad ? 'bad' : '', car.value),
        document.createTextNode(`${car.note ? ` (${car.note})` : ''}. `));
    }
  }
  line.append(document.createTextNode(cars.text));
  host.append(row, line);
}
