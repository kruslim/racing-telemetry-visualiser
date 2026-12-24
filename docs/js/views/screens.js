/**
 * The two screens that open from another one, on the live page and in the review alike:
 * how one call was made, and one corner. Each asks the server for what it needs and stands
 * without the answer.
 *
 * A source says where a call or a corner comes from: `{sessionId, runId, sheet, calls, lap,
 * records, rows}`. `lap` is the lap the car is on (`null` once the race is over),
 * `records` the run's journal when it is already here.
 */

import { clear, el } from '../pitwall/dom.js';
import { lapToOpen } from '../shared/after-model.js';
import { KINDS, mainEntry } from '../shared/loop-model.js';
import { build } from '../shared/sheet-model.js';
import { renderCorner } from './corner.js';
import { renderLoop } from './loop.js';

/** Journal records are read until this long after the words were heard (s). */
const AFTER_S = 60;

export class LoopScreen {
  /** `tools()` gives the buttons at the top, new ones for each drawing. */
  constructor(host, { getJson, tools }) {
    this.host = host;
    this.getJson = getJson;
    this.tools = tools;
    this.call = null;
  }

  show(call, source) {
    this.call = call;
    this.source = source;
    this.records = source.records || [];
    this.asked = null;
    this.host.dataset.drawn = '';
    this.draw();
    return this.load();
  }

  /** Keep up with a live call: its id changes as the feeds grow, its event does not. */
  follow(source) {
    if (!this.call || source.sessionId !== this.source.sessionId) return;
    const found = source.calls.find(
      (c) => c.eventKey === this.call.eventKey && c.sessionTime === this.call.sessionTime,
    );
    if (!found) return;
    this.source = source;
    this.call = found;
    this.draw();
    this.load();
  }

  draw() {
    renderLoop(this.host, this.source, this.call, this.records, this.tools(this.call));
  }

  async load() {
    const { call, source } = this;
    if (source.records || !source.sessionId || !source.runId || call.sessionTime == null) return;
    const entry = mainEntry(call);
    const checks = call.runs.reduce((n, r) => n + r.checks.length, 0);
    const stage = [source.sessionId, source.runId, call.eventKey, call.sessionTime, call.status,
      checks, entry?.status].join();
    if (stage === this.asked) return;
    this.asked = stage;
    const last = Math.max(call.sessionTime, ...call.radio.map((r) => r.airTime || 0));
    const query = new URLSearchParams({
      run: source.runId,
      kinds: KINDS.join(','),
      from: String(Math.max(0, call.sessionTime - 1)),
      to: String(last + AFTER_S),
    });
    try {
      const body = await this.getJson(`/sessions/${source.sessionId}/pitwall-log?${query}`);
      if (this.asked !== stage) return;
      this.records = body.records || [];
      this.draw();
    } catch (_) {
      /* the page stands without the journal */
    }
  }
}

export class CornerScreen {
  constructor(host, { getJson, tools, onLap }) {
    this.host = host;
    this.getJson = getJson;
    this.tools = tools;
    this.onLap = onLap;
    this.asked = 0;
  }

  /** Show one part of the track on one lap; without a lap, on the lap that explains it best. */
  async show(source, segment, lap = null) {
    this.asked += 1;
    const mine = this.asked;
    const sheet = build(source.sheet, source.calls, source.lap);
    const row = sheet.rows.find((r) => r.id === segment) ?? null;
    const at = lap ?? lapToOpen(source.sheet, source.calls, segment);
    if (this.host.dataset.segment !== segment) this.message('Reading this part of the track', '');
    if (at === null) {
      this.message('Nothing to compare yet', 'This page needs a finished lap.');
      return;
    }
    const query = new URLSearchParams({ segment, lap: String(at) });
    if (source.runId) query.set('run', source.runId);
    try {
      const study = await this.getJson(`/sessions/${source.sessionId}/corner-study?${query}`);
      if (mine !== this.asked) return;
      this.host.dataset.segment = segment;
      renderCorner(this.host, study, row, {
        tools: this.tools(segment, at), onLap: (n) => this.onLap(segment, n),
      });
    } catch (error) {
      if (mine === this.asked) this.message('This part of the track cannot be shown', error.message);
    }
  }

  message(title, text) {
    this.host.cornerWatch?.disconnect();
    this.host.dataset.segment = '';
    clear(this.host);
    const head = el('div', 'head');
    const words = el('div', 'words');
    words.append(el('h1', '', title), el('p', 'lead', text));
    const buttons = el('div', 'buttons');
    buttons.append(...this.tools(null, null));
    head.append(words, buttons);
    this.host.append(head);
  }
}
