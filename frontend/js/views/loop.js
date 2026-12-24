/** "How a call was made" as DOM, from shared/loop-model.js. Drawing only. */

import { clear, el } from '../pitwall/dom.js';
import { integer } from '../pitwall/format.js';
import { build } from '../shared/loop-model.js';

/** A line of a step, with the words the check refused marked. */
function lineNode(line) {
  const node = el('div', `${line.tone}${line.bold ? ' bold' : ''}`);
  let rest = line.text;
  while (rest) {
    const hits = (line.marks || []).map((m) => [rest.indexOf(m), m]).filter(([at]) => at >= 0);
    if (!hits.length) break;
    const [at, mark] = hits.sort((a, b) => a[0] - b[0])[0];
    node.append(document.createTextNode(rest.slice(0, at)), el('mark', '', mark));
    rest = rest.slice(at + mark.length);
  }
  node.append(document.createTextNode(rest));
  return node;
}

/**
 * Draw one call. `source` is `{sheet, calls, lap}`, `records` its journal records; `tools`
 * are the buttons at the top (every technical detail, back).
 */
export function renderLoop(host, source, call, records, tools = []) {
  const page = build(source.sheet, source.calls, call, records, source.lap);
  const next = JSON.stringify(page);
  if (host.dataset.drawn === next && host.childElementCount) return;
  host.dataset.drawn = next;
  clear(host);

  const head = el('div', 'head');
  const words = el('div', 'words');
  words.append(el('h1', '', page.title), el('p', 'lead', page.sub));
  const buttons = el('div', 'buttons');
  buttons.append(...tools);
  head.append(words, buttons);
  host.append(head);

  const loop = el('section', 'part');
  const often = { 1: 'once', 2: 'twice' }[page.sentBack] || `${page.sentBack} times`;
  if (page.sentBack) {
    const arrow = el('div', 'back-arrow');
    const text = el('span');
    text.append(el('em', '', `Sent back ${often}`));
    arrow.append(text);
    loop.append(arrow, el('div', 'sent-line', `Step 4 sent it back to step 3 ${often}.`));
  }
  const steps = el('div', 'steps');
  for (const step of page.steps) {
    const card = el('section', 'step-card');
    card.append(el('h2', '', step.title), ...step.lines.map(lineNode));
    steps.append(card);
  }
  const again = el('div', 'round-arrow');
  again.append(el('p', '', 'Then the car is watched again, and the next lap shows whether the call worked.'));
  loop.append(steps, again);
  host.append(loop);

  const shown = page.spent && page.spent.parts.length;
  if (shown || page.reason) {
    const two = el('section', 'sheet-card two');
    if (shown) {
      const n = integer(page.spent.total);
      const box = el('div');
      const bar = el('div', 'time-bar');
      const top = Math.max(...page.spent.parts.map((p) => p.seconds));
      for (const p of page.spent.parts) {
        const part = el('div', p.bad ? 'bad' : '', `${p.name}, ${p.seconds.toFixed(1)} s`);
        part.style.flex = `${p.seconds} 1 0`;
        part.style.setProperty('--share', `${(p.seconds / top) * 100}%`);
        bar.append(part);
      }
      box.append(el('h2', '', `Where the ${n} second${n === '1' ? '' : 's'} went`), bar,
        el('p', '', page.spentText));
      two.append(box);
    }
    if (page.reason) {
      const box = el('div');
      const text = page.reason.text.length > 700
        ? `${page.reason.text.slice(0, 700).replace(/\s+\S*$/, '')}\u2026\u201d` : page.reason.text;
      box.append(el('h2', '', page.reason.title), el('p', '', text));
      const { risks } = page.reason;
      if (risks.length) {
        box.append(el('p', 'quiet', `${risks.length > 1 ? 'Risks' : 'Risk'} it named: ${risks.join(' ')}`));
      }
      two.append(box);
    }
    host.append(two);
  }

  if (page.others.length) {
    const part = el('section', 'part');
    const row = el('div', 'others');
    for (const o of page.others) {
      const item = el('article');
      item.append(el('div', 'quiet', o.where), el('h3', '', o.title), el('p', '', o.text));
      row.append(item);
    }
    part.append(el('h2', '', 'Not every problem goes all the way round'), row);
    host.append(part);
  }
}
