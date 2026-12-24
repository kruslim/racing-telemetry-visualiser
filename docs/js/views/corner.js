/**
 * One corner as DOM: both laps on one chart, the track with the corner marked, what to do
 * next time and the slowest speed of every lap. Drawing only: the study is the server's
 * (`GET /sessions/{id}/corner-study`), the words come from shared/corner-model.js.
 */

import { clear, el } from '../pitwall/dom.js';
import { lapBars, reading, speedTicks, ticks, words } from '../shared/corner-model.js';
import { button, svg } from './page.js';

const PEDAL_H = 74;
const AXIS_H = 28;
const PAD = 14;
const RIGHT = 12;
const NS = { best: 'var(--ink)', lap: 'var(--bad)' };

const pen = document.createElement('canvas').getContext('2d');
function textWidth(text, size, weight) {
  pen.font = `${weight} ${size}px Archivo, Arial, sans-serif`;
  return pen.measureText(text).width;
}

/** Speed over the corner, brake and throttle under it, on one distance axis. */
class Chart {
  constructor(study, onRead) {
    this.study = study;
    this.onRead = onRead;
    const have = study.traces.lap || {};
    this.pedals = [['brake', 'Brake'], ['throttle', 'Throttle']].filter(([k]) => have[k]?.length);
    const speeds = Object.values(study.traces).flatMap((t) => t.speed);
    this.low = Math.min(...speeds);
    this.high = Math.max(...speeds);
    this.root = svg('svg', { class: 'chart', role: 'img', tabindex: '0' });
    this.root.setAttribute('aria-label', `Speed, brake and throttle. ${
      study.marks.map((m) => m.text).join('. ') || study.what}`);
    this.cursor = null;
    const move = (event) => this.point(event.clientX - this.root.getBoundingClientRect().left);
    this.root.addEventListener('pointermove', move);
    this.root.addEventListener('pointerdown', move);
    this.root.addEventListener('pointerleave', (e) => { if (e.pointerType === 'mouse') this.set(null); });
    this.root.addEventListener('keydown', (event) => {
      const step = { ArrowLeft: -1, ArrowRight: 1 }[event.key];
      if (!step) return;
      event.preventDefault();
      const n = study.x_m.length;
      this.set(Math.max(0, Math.min(n - 1, (this.cursor ?? Math.floor(n / 2)) + step)));
    });
  }

  x(metres) {
    const xs = this.study.x_m;
    return this.left + ((metres - xs[0]) / (xs.at(-1) - xs[0] || 1)) * (this.width - this.left - RIGHT);
  }

  y(kmh) {
    return PAD + 20 + ((this.high - kmh) / (this.high - this.low || 1)) * (this.speedH - 2 * PAD - 44);
  }

  pedalY(row, percent) {
    return this.speedH + AXIS_H + (row + 1) * PEDAL_H - 8 - (percent / 100) * (PEDAL_H - 24);
  }

  point(px) {
    if (px < this.left - 6 || px > this.width - RIGHT + 6) return;
    const xs = this.study.x_m;
    const metres = xs[0] + ((px - this.left) / (this.width - this.left - RIGHT)) * (xs.at(-1) - xs[0]);
    let best = 0;
    xs.forEach((x, i) => { if (Math.abs(x - metres) < Math.abs(xs[best] - metres)) best = i; });
    this.set(best);
  }

  set(index) {
    this.cursor = index;
    this.rule.setAttribute('visibility', index === null ? 'hidden' : 'visible');
    if (index !== null) {
      const x = this.x(this.study.x_m[index]);
      this.rule.setAttribute('x1', x);
      this.rule.setAttribute('x2', x);
    }
    this.onRead(index);
  }

  text(x, y, text, { size = 14, weight = 400, fill = 'var(--mute)', anchor = 'start' } = {}) {
    this.root.append(svg('text', {
      x, y, fill, 'font-size': size, 'font-weight': weight, 'text-anchor': anchor,
    }, text));
  }

  draw(width) {
    if (!width || width === this.width) return;
    const { study } = this;
    this.width = width;
    this.phone = width < 560;
    this.left = this.phone ? 34 : 62;
    this.speedH = this.phone ? 240 : 300;
    this.size = this.phone ? 14 : 16;
    this.height = this.speedH + AXIS_H + PEDAL_H * this.pedals.length;
    clear(this.root);
    this.root.setAttribute('viewBox', `0 0 ${width} ${this.height}`);
    this.root.setAttribute('height', this.height);
    this.lines = [];
    this.taken = [];
    this.grid();
    const same = study.lap === study.best_lap;
    for (const of of same ? ['best'] : ['best', 'lap']) {
      const trace = study.traces[of];
      this.line(trace.speed.map((v) => this.y(v)), of);
      this.pedals.forEach(([key], row) => {
        if (trace[key]?.length) this.line(trace[key].map((v) => this.pedalY(row, v)), of);
      });
    }
    this.labels();
    this.rule = svg('line', { y1: PAD, y2: this.height - 4, stroke: 'var(--say)', 'stroke-width': 2 });
    this.root.append(this.rule);
    this.set(this.cursor);
  }

  line(ys, of) {
    const points = this.study.x_m.map((m, i) => [this.x(m), ys[i]]);
    this.lines.push(points);
    this.root.append(svg('polyline', {
      points: points.map((p) => p.map((v) => v.toFixed(1)).join(',')).join(' '),
      fill: 'none', stroke: NS[of], 'stroke-width': of === 'best' ? 3 : 4, 'stroke-linejoin': 'round',
    }));
  }

  rowLine(y, x1 = this.left) {
    this.root.append(svg('line', { x1, x2: this.width - RIGHT, y1: y, y2: y, stroke: 'var(--line)' }));
  }

  grid() {
    for (const v of speedTicks(this.study)) {
      this.rowLine(this.y(v));
      this.text(this.left - 6, this.y(v) + 5, String(v), { anchor: 'end' });
    }
    // The slowest point keeps its label; the others give way where they would touch.
    const marks = ticks(this.study).map((t) => {
      const wide = textWidth(t.text, 14, 400);
      return { ...t, left: Math.min(Math.max(this.x(t.x) - wide / 2, 0), this.width - wide - 2), wide };
    });
    const kept = [];
    for (const t of [...marks.filter((m) => m.x === 0), ...marks.filter((m) => m.x !== 0)]) {
      if (kept.some((k) => t.left < k.left + k.wide + 12 && k.left < t.left + t.wide + 12)) continue;
      kept.push(t);
      this.text(t.left, this.speedH + 18, t.text, { fill: t.x === 0 ? 'var(--ink)' : 'var(--mute)' });
    }
    this.root.append(svg('line', {
      x1: this.x(0), x2: this.x(0), y1: PAD, y2: this.height - 6,
      stroke: 'var(--mute)', 'stroke-dasharray': '4 4',
    }));
    this.pedals.forEach(([, name], row) => {
      const top = this.speedH + AXIS_H + row * PEDAL_H;
      this.rowLine(top, 0);
      // On a phone the lines run under the names: a brake rests low, a throttle high.
      const beside = [0, top + PEDAL_H / 2 + 5];
      const at = this.phone ? [0, name === 'Throttle' ? top + PEDAL_H - 10 : top + 15] : beside;
      this.text(...at, name, { size: 13, weight: 600, fill: 'var(--ink)' });
      if (this.phone) this.taken.push([0, at[1] - 15, textWidth(name, 13, 600) + 6, 20]);
    });
  }

  /** No line runs through a label. */
  clear([x, y, w, h]) {
    return !this.lines.some((points) => points.some(([bx, by], i) => {
      if (!i) return false;
      const [ax, ay] = points[i - 1];
      if (bx < x || ax > x + w) return false;
      return Math.min(ay, by) <= y + h - 2 && Math.max(ay, by) >= y + 2;
    }));
  }

  /** Write `text` at the first of `spots` that touches nothing. */
  put(text, fill, spots, low, high) {
    const w = textWidth(text, this.size, 700) + 2;
    const boxes = spots.map(([x, y]) => [
      Math.min(Math.max(x, this.left + 2), this.width - RIGHT - w - 2),
      Math.min(Math.max(y, low), high - 20), w, 20,
    ]);
    const free = (b) => !this.taken.some((t) => b[0] < t[0] + t[2] && t[0] < b[0] + b[2]
      && b[1] < t[1] + t[3] && t[1] < b[1] + b[3]);
    const box = boxes.find((b) => free(b) && this.clear(b)) || boxes.find(free);
    if (!box) return; // the cursor still tells the figure
    this.taken.push(box);
    this.text(box[0], box[1] + 15, text, { size: this.size, weight: 700, fill });
  }

  labels() {
    const { study } = this;
    const rows = new Map(this.pedals.map(([key], i) => [key, i]));
    const marks = [...study.marks].sort((a, b) => (a.of !== 'lap') - (b.of !== 'lap'));
    for (const m of marks) {
      const x = this.x(m.x_m);
      const w = textWidth(m.text, this.size, 700);
      if (m.trace === 'speed') {
        const y = this.y(m.y);
        this.root.append(svg('circle', { cx: x, cy: y, r: 6, fill: NS[m.of] }));
        this.put(m.text, NS[m.of], [
          [x + 14, y - 8], [x - 14 - w, y - 8], [x + 14, y + 8], [x - 14 - w, y + 8],
          [x - w / 2, y + 12], [x + 40, y - 30], [x - 40 - w, y - 30],
        ], 0, this.speedH);
      } else if (rows.has(m.trace)) {
        const top = this.speedH + AXIS_H + rows.get(m.trace) * PEDAL_H;
        const spots = [4, 26, 48].flatMap(
          (dy) => [10, -10 - w, 60, -60 - w].map((dx) => [x + dx, top + dy]),
        );
        this.put(m.text, NS[m.of], spots, top, top + PEDAL_H);
      }
    }
    // Name each line where the two are furthest apart.
    const { best, lap } = study.traces;
    const n = best.speed.length;
    if (study.lap === study.best_lap) {
      const i = Math.floor(n / 8);
      this.put(`Lap ${study.best_lap}, your best`, NS.best,
        [[this.x(study.x_m[i]) + 10, this.y(best.speed[i]) - 26]], 0, this.speedH);
      return;
    }
    const edge = Math.floor(n / 12);
    const order = Array.from({ length: n - 2 * edge }, (_, i) => i + edge)
      .sort((a, b) => Math.abs(best.speed[b] - lap.speed[b]) - Math.abs(best.speed[a] - lap.speed[a]));
    const step = Math.max(1, Math.floor(order.length / 30));
    for (const [of, text] of [['best', `Lap ${study.best_lap}, your best`], ['lap', `Lap ${study.lap}`]]) {
      const w = textWidth(text, this.size, 700);
      const other = study.traces[of === 'lap' ? 'best' : 'lap'].speed;
      const spots = order.filter((_, i) => i % step === 0).flatMap((i) => {
        const x = this.x(study.x_m[i]);
        const y = this.y(study.traces[of].speed[i]);
        return study.traces[of].speed[i] >= other[i]
          ? [[x - 12 - w, y - 22], [x + 12, y - 24]]
          : [[x + 14, y + 4], [x - 14 - w, y + 6]];
      });
      this.put(text, NS[of], spots, 0, this.speedH);
    }
  }
}

/** The whole lap, with this part of it marked and named. */
function outline(study) {
  const points = study.map || [];
  if (points.length < 2) return el('p', 'quiet', 'No track map in this recording.');
  const [W, H] = [340, 260];
  const wide = Math.max(...points.map((p) => p[0])) || 1;
  const tall = Math.max(...points.map((p) => p[1])) || 1;
  const scale = Math.min((W - 32) / wide, (H - 60) / tall);
  const [dx, dy] = [(W - wide * scale) / 2, (H - tall * scale) / 2];
  const at = (p) => [dx + p[0] * scale, dy + p[1] * scale];
  const root = svg('svg', { class: 'outline', viewBox: `0 0 ${W} ${H}`, role: 'img' });
  root.setAttribute('aria-label', `Track map with ${study.name} marked`);
  const draw = (list, stroke, width) => root.append(svg('polyline', {
    points: list.map((p) => at(p).map((v) => v.toFixed(1)).join(',')).join(' '),
    fill: 'none', stroke, 'stroke-width': width, 'stroke-linecap': 'round', 'stroke-linejoin': 'round',
  }));
  draw([...points, points[0]], 'var(--ink)', 3.5);
  const part = points.filter((p) => study.segment.from <= p[2] && p[2] <= study.segment.to);
  if (part.length < 2) return root;
  draw(part, 'var(--bad)', 9);
  // The name goes beside its corner, on the side with the least track under it.
  const spots = part.map(at);
  const w = textWidth(study.name, 17, 700) + 2;
  const [xs, ys] = [spots.map((s) => s[0]), spots.map((s) => s[1])];
  const mid = spots[Math.floor(spots.length / 2)];
  const track = points.flatMap((p, i) => {
    const [a, b] = [at(p), at(points[(i + 1) % points.length])];
    return [0, 0.25, 0.5, 0.75].map((f) => [a[0] + (b[0] - a[0]) * f, a[1] + (b[1] - a[1]) * f]);
  });
  let chosen = null;
  for (const [x0, y0] of [
    [Math.max(...xs) + 12, mid[1] - 11], [Math.min(...xs) - w - 12, mid[1] - 11],
    [mid[0] - w / 2, Math.max(...ys) + 10], [mid[0] - w / 2, Math.min(...ys) - 32],
    [W - w, 0], [0, 0], [W - w, H - 22], [0, H - 22],
  ]) {
    const x = Math.min(Math.max(x0, 2), W - w - 2);
    const y = Math.min(Math.max(y0, 2), H - 24);
    const under = track.filter((q) => q[0] > x - 4 && q[0] < x + w + 4 && q[1] > y && q[1] < y + 22).length;
    if (!chosen || under < chosen.under) chosen = { x, y, under };
  }
  root.append(svg('text', {
    x: chosen.x, y: chosen.y + 17, fill: 'var(--bad)', 'font-size': 17, 'font-weight': 700,
  }, study.name));
  return root;
}

function lapStrip(study, row, onLap) {
  const bars = lapBars(study, row);
  const wrap = el('div', 'scrolls');
  const strip = el('div', `lap-strip${bars.length > 20 ? ' scrolls-wide' : ''}`);
  strip.style.setProperty('--laps', String(Math.max(1, bars.length)));
  const every = Math.max(1, Math.ceil(bars.length / 34));
  bars.forEach((b, i) => {
    const pick = button('', `speed-bar${b.chosen ? ' chosen' : ''}${b.bad ? ' low' : ''}`, () => onLap(b.lap));
    pick.title = b.tip;
    pick.setAttribute('aria-label', b.tip);
    pick.setAttribute('aria-pressed', String(b.chosen));
    const bar = el('span', `b${b.bad ? ' bad' : ''}`);
    bar.style.height = `${Math.round(54 * b.size)}px`;
    pick.append(el('span', 'v', i % every ? '' : b.value), bar, el('span', 'n', b.lap));
    if (b.off) pick.append(el('span', 'o', 'off'));
    strip.append(pick);
  });
  wrap.append(strip);
  return wrap;
}

/**
 * Draw one corner. `row` is its row of the race sheet; `tools` are the buttons at the top;
 * `onLap(lap)` shows another lap.
 */
export function renderCorner(host, study, row, { tools = [], onLap = () => {} } = {}) {
  host.cornerWatch?.disconnect();
  clear(host);
  const [headline, sentence] = words(study, row);
  const head = el('div', 'head');
  const text = el('div', 'words');
  text.append(el('h1', '', headline), el('p', 'lead', sentence));
  const buttons = el('div', 'buttons');
  buttons.append(...tools);
  head.append(text, buttons);

  const grid = el('div', 'corner-grid');
  const card = el('section', 'sheet-card');
  const hint = el('div', 'reading');
  const say = (i) => {
    hint.textContent = i === null ? 'Move along the chart to read both laps.' : reading(study, i);
  };
  const chart = new Chart(study, say);
  const holder = el('div');
  holder.append(chart.root);
  card.append(el('h2', '', chart.pedals.length
    ? 'Speed, km/h, with brake and throttle below' : 'Speed, km/h'), holder, hint);
  const right = el('div', 'right');
  const map = el('section', 'sheet-card');
  map.append(outline(study));
  right.append(map);
  if (study.next) {
    const next = el('section', 'next-time');
    next.append(el('h2', '', 'Next time'), el('p', '', study.next));
    right.append(next);
  }
  grid.append(card, right);

  const laps = el('section', 'sheet-card');
  laps.append(el('h2', '', 'Slowest speed on each lap, km/h'), lapStrip(study, row, onLap));
  host.append(head, grid, laps);

  chart.draw(holder.clientWidth);
  host.cornerWatch = new ResizeObserver(() => chart.draw(holder.clientWidth));
  host.cornerWatch.observe(holder);
  document.fonts?.ready.then(() => {
    chart.width = null;
    chart.draw(holder.clientWidth);
  });
}
