/**
 * What every page shares: day or night colours, the menus of the header and small DOM
 * helpers. The choice of colours lives in the URL (`?night=1`), never in storage.
 */

import { clear, el } from '../pitwall/dom.js';

/** Up to this width the pages use their phone layout (design.css has the same number). */
export const PHONE = window.matchMedia('(max-width: 760px)');

const params = () => new URLSearchParams(window.location.search);
export const isNight = () => document.documentElement.classList.contains('night');

export function button(text, className, onClick) {
  const node = el('button', className, text);
  node.type = 'button';
  if (onClick) node.addEventListener('click', onClick);
  return node;
}

/** Apply `?night=1`, and let `control` switch it. `onChange` redraws the canvases. */
export function wireNight(control, onChange = () => {}) {
  const apply = (on) => {
    document.documentElement.classList.toggle('night', on);
    control.textContent = on ? 'Day' : 'Night';
    control.setAttribute('aria-label', on ? 'Use the day colours' : 'Use the night colours');
    for (const a of document.querySelectorAll('a[data-page]')) {
      const url = new URL(a.getAttribute('href'), window.location.href);
      if (on) url.searchParams.set('night', '1');
      else url.searchParams.delete('night');
      a.setAttribute('href', `${url.pathname}${url.search}`);
    }
  };
  apply(params().get('night') === '1');
  control.addEventListener('click', () => {
    const on = !isNight();
    apply(on);
    const url = new URL(window.location.href);
    if (on) url.searchParams.set('night', '1');
    else url.searchParams.delete('night');
    window.history.replaceState(window.history.state, '', url);
    onChange();
  });
}

/**
 * A menu under a button. `items()` is asked each time it opens:
 * `{text, run, checked}` an entry, `{head}` a heading, `null` a line between groups.
 */
export function wireMenu(opener, items) {
  const wrap = el('div', 'menu');
  opener.replaceWith(wrap);
  const list = el('div', 'menu-list');
  list.hidden = true;
  list.setAttribute('role', 'menu');
  wrap.append(opener, list);
  opener.setAttribute('aria-haspopup', 'menu');
  opener.setAttribute('aria-expanded', 'false');

  const outside = (event) => {
    if (!wrap.contains(event.target)) close();
  };
  const close = (refocus = false) => {
    if (list.hidden) return;
    list.hidden = true;
    document.removeEventListener('pointerdown', outside);
    opener.setAttribute('aria-expanded', 'false');
    if (refocus) opener.focus();
  };
  const place = () => {
    // Under its button, but never past the left edge of a narrow screen.
    list.style.right = '0';
    const { left } = list.getBoundingClientRect();
    if (left < 16) list.style.right = `${left - 16}px`;
  };
  const open = () => {
    clear(list);
    for (const item of items()) {
      if (!item) list.append(el('hr'));
      else if (item.head) list.append(el('div', 'menu-head', item.head));
      else {
        const entry = button(item.text, '', () => {
          close(true);
          item.run();
        });
        const choice = item.checked !== undefined;
        entry.setAttribute('role', choice ? 'menuitemcheckbox' : 'menuitem');
        if (choice) entry.setAttribute('aria-checked', String(Boolean(item.checked)));
        list.append(entry);
      }
    }
    list.hidden = false;
    document.addEventListener('pointerdown', outside);
    opener.setAttribute('aria-expanded', 'true');
    place();
    (list.querySelector('[aria-checked="true"]') || list.querySelector('button'))?.focus();
  };
  opener.addEventListener('click', () => (list.hidden ? open() : close()));
  wrap.addEventListener('focusout', (event) => {
    if (event.relatedTarget && !wrap.contains(event.relatedTarget)) close();
  });
  wrap.addEventListener('keydown', (event) => {
    if (event.key === 'Escape') {
      event.stopPropagation();
      close(true);
    }
    if (!['ArrowDown', 'ArrowUp'].includes(event.key) || list.hidden) return;
    event.preventDefault();
    const entries = [...list.querySelectorAll('button')];
    const at = entries.indexOf(document.activeElement) + (event.key === 'ArrowDown' ? 1 : -1);
    entries[(at + entries.length) % entries.length]?.focus();
  });
  return { close };
}

const SVG = 'http://www.w3.org/2000/svg';
export function svg(tag, attrs = {}, text = null) {
  const node = document.createElementNS(SVG, tag);
  for (const [k, v] of Object.entries(attrs)) node.setAttribute(k, String(v));
  if (text !== null) node.textContent = text;
  return node;
}
