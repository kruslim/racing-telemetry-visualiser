"""Calls: the race journal folded into one strip per moment the race engine noticed.

A port of ``frontend/js/shared/call-model.js``; both pass the golden file
``tests/fixtures/view_golden/calls.json``.

The journal spreads one call over many records: the detector's ``race_event``, the
orchestrator's ``dispatch`` (accepted, skipped or blocked agents), ``inbox_superseded``
when a newer event replaced a queued one, the agent's run (``run_start``,
``llm_call_*``, ``tool_call``, ``validate``, ``run_end``), a ``template_call`` for a
fixed phrase, and the radio's ``radio_queued`` / ``radio_late`` / ``radio_aired`` /
``radio_expired`` / ``radio_superseded`` plus the final ``radio`` message. A call that
waits for the driver to be off the brakes has a ``radio_held`` record (``pitwall/hold.py``);
it carries the words, which are otherwise only known on air. ``build`` joins them back into
``Call`` objects:

    what happened -> who took it (or skipped, why) -> what it checked
                  -> fact check -> on air (on time / N s late / dropped)

``strip(call)`` turns a call into those five steps as display text, so every screen
(Race, Pitwall, Debrief) draws the same strip. ``summary(calls)`` counts the funnel.

Joins: a dispatch, template call or run start belongs to the latest call with its
``event_key``; a run that waited in an agent's inbox is matched to the oldest dispatch
that handed that agent that key; radio records join by ``message_id``. Pure: no Qt,
no clock. Kinds this module does not know are ignored.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from .activity import round_figures
from .format import humanise, integer, is_num, num

#: Why an agent did not take an event, in the driver's words.
SKIP_REASONS = {
    "cooldown": "spoke on this moments ago",
    "already_told": "already told you about this",
    "disabled": "turned off",
    "roster": "not on for this session",
}
#: Why no agent ran at all.
BLOCK_REASONS = {
    "disabled": "AI agents are off",
    "suspended": "AI agents are paused",
    "standby": "waiting for the race to start",
    "budget_exhausted": "the AI budget for this session is used up",
}
#: Voices that are not one of the five agents.
VOICES = {"driver_questions": None, "driver": None}

LATE_PREFIX = "Late call: "

#: Tool names a driver would not guess from ``humanise``.
TOOL_LABELS = {
    "simulate_pit_outcome": "pit stop sim",
    "get_recent_detector_events": "recent events",
    "get_standings_around_player": "cars around you",
}


@dataclass
class Call:
    id: str
    seq: int
    session_time: float | None
    lap: int | None
    event_type: str
    event_key: str | None
    severity: str | None
    title: str
    detail: str
    payload: dict = field(default_factory=dict)
    #: agent | instant | skipped | blocked | none
    route: str = "none"
    #: [{agent, status: took|instant|skipped|dropped, reason}]
    agents: list = field(default_factory=list)
    #: [{run_id, agent, model, status: working|done, outcome, turns, tools, latency_ms,
    #:   checks: [{ok, unsupported, reasons, repaired, too_long}], fact_check, message_id}]
    runs: list = field(default_factory=list)
    #: passed | fixed | withheld | failed | pending | not_needed | none
    fact_check: str = "none"
    #: [{message_id, agent, text, priority, status: queued|held|on_time|late|dropped|
    #:   superseded|withheld, late_by_s, reason, air_time, instant, held_reason: braking|
    #:   cornering|straight (too short a one), held_s, released_by}]
    radio: list = field(default_factory=list)
    #: Events this call's agent dropped for it ("two at once"): [{agent, event_type}].
    replaced: list = field(default_factory=list)
    blocked: str | None = None
    #: working (an agent is on it or a call is queued) | done
    status: str = "done"


def sentence(text: Any) -> str:
    """``pit window closing`` -> ``Pit window closing``."""
    s = str(text or "")
    return s[:1].upper() + s[1:]


def tool_label(name: Any) -> str:
    """``get_fuel_projection`` -> ``fuel projection``; a few get plainer names."""
    s = str(name or "")
    if s in TOOL_LABELS:
        return TOOL_LABELS[s]
    if s.startswith("get_"):
        s = s[4:]
    return humanise(s)


def _detail(event_type: str, payload: dict) -> str:
    if event_type == "driver_question":
        text = payload.get("text")
        return f'"{text}"' if text else ""
    return ""


def _title(event_type: str) -> str:
    if event_type == "driver_question":
        return "You asked"
    return sentence(humanise(event_type))


def _new_call(record: dict, event_type: str, data: dict) -> Call:
    payload = data.get("payload") if isinstance(data.get("payload"), dict) else {}
    lap = data.get("lap")
    return Call(
        id=f"c{record.get('seq') or 0}",
        seq=record.get("seq") or 0,
        session_time=record.get("session_time"),
        lap=lap if is_num(lap) else None,
        event_type=event_type,
        event_key=record.get("event_key") or data.get("key") or event_type,
        severity=data.get("severity"),
        title=_title(event_type),
        detail=_detail(event_type, payload),
        payload=payload,
    )


class _Builder:
    def __init__(self) -> None:
        self.calls: list[Call] = []
        self.by_key: dict[str, Call] = {}
        self.by_run: dict[str, tuple[Call, dict]] = {}
        self.by_message: dict[str, tuple[Call, dict]] = {}
        self.templates: set[str] = set()
        #: agent -> [(event_key, call)] dispatched but not started yet
        self.inbox: dict[str, list[tuple[str, Call]]] = {}

    def call_for(self, record: dict) -> Call:
        key = record.get("event_key") or "unknown"
        call = self.by_key.get(key)
        if call is None:
            call = _new_call(record, key, {})
            self._add(call)
        return call

    def _add(self, call: Call) -> None:
        self.calls.append(call)
        self.by_key[call.event_key or call.event_type] = call

    def agent_entry(self, call: Call, agent: str) -> dict | None:
        return next((a for a in call.agents if a["agent"] == agent), None)

    def set_agent(self, call: Call, agent: str, status: str, reason: str | None = None) -> None:
        entry = self.agent_entry(call, agent)
        if entry is None:
            call.agents.append({"agent": agent, "status": status, "reason": reason})
        else:
            entry["status"] = status
            entry["reason"] = reason

    def radio_entry(self, call: Call, message_id: str, agent: str | None) -> dict:
        found = self.by_message.get(message_id)
        if found is not None:
            entry = found[1]
            if agent and agent not in VOICES and not entry["agent"]:
                entry["agent"] = agent
            return entry
        entry = {
            "message_id": message_id,
            "agent": agent if agent not in VOICES else None,
            "text": "",
            "priority": None,
            "status": "queued",
            "late_by_s": None,
            "reason": None,
            "air_time": None,
            "instant": message_id in self.templates,
            "held_reason": None,
            "held_s": None,
            "released_by": None,
        }
        call.radio.append(entry)
        self.by_message[message_id] = (call, entry)
        return entry

    def apply(self, record: dict) -> None:  # noqa: C901 - one switch
        kind = record.get("kind")
        data = record.get("data") or {}
        agent = record.get("agent")
        t = record.get("session_time")

        if kind == "race_event":
            self._add(_new_call(record, data.get("event_type") or "unknown", data))
        elif kind == "dispatch":
            call = self.call_for(record)
            if data.get("blocked"):
                call.blocked = data["blocked"]
            for name in data.get("accepted") or []:
                self.set_agent(call, name, "took")
                self.inbox.setdefault(name, []).append((call.event_key, call))
            for name, why in (data.get("skipped") or {}).items():
                self.set_agent(call, name, "skipped", why)
        elif kind == "inbox_superseded":
            queue = self.inbox.get(agent) or []
            dropped = data.get("dropped")
            for i, (key, call) in enumerate(queue):
                if key == dropped:
                    queue.pop(i)
                    self.set_agent(call, agent, "dropped", data.get("kept"))
                    kept = self.by_key.get(data.get("kept") or "")
                    if kept is not None:
                        kept.replaced.append({"agent": agent, "event_type": call.event_type})
                    break
        elif kind == "run_start":
            key = record.get("event_key")
            queue = self.inbox.get(agent) or []
            call = None
            for i, (k, _c) in enumerate(queue):
                if k == key:
                    call = queue.pop(i)[1]
                    break
            if call is None:
                call = self.call_for(record)
                self.set_agent(call, agent, "took")
            run = {
                "run_id": record.get("run_id"),
                "agent": agent,
                "model": data.get("model"),
                "status": "working",
                "since": t,
                "outcome": None,
                "turns": 0,
                "tools": [],
                "latency_ms": None,
                "checks": [],
                "fact_check": "pending",
                "message_id": None,
            }
            call.runs.append(run)
            if record.get("run_id"):
                self.by_run[record["run_id"]] = (call, run)
        elif kind in ("llm_call_end", "tool_call", "validate", "run_end"):
            found = self.by_run.get(record.get("run_id") or "")
            if found is None:
                return
            call, run = found
            if kind == "llm_call_end":
                run["turns"] = max(run["turns"], int(data.get("call") or 0))
            elif kind == "tool_call":
                tool = data.get("tool")
                if tool and tool not in run["tools"]:
                    run["tools"].append(tool)
            elif kind == "validate":
                run["checks"].append(
                    {
                        "ok": bool(data.get("ok")),
                        "unsupported": [round_figures(u) for u in data.get("unsupported") or []],
                        "reasons": [round_figures(r) for r in data.get("unsupported_detail") or []],
                        "repaired": bool(data.get("repaired")),
                        "too_long": bool(data.get("over_word_limit")),
                    }
                )
            else:
                run["status"] = "done"
                run["outcome"] = data.get("outcome")
                run["latency_ms"] = data.get("latency_ms")
                run["turns"] = data.get("turns") or run["turns"]
                for tool in data.get("tools_used") or []:
                    if tool not in run["tools"]:
                        run["tools"].append(tool)
                run["message_id"] = data.get("message_id")
                if data.get("message_id"):
                    entry = self.radio_entry(call, data["message_id"], agent)
                    entry["priority"] = data.get("priority") or entry["priority"]
            run["fact_check"] = _run_fact_check(run)
        elif kind == "template_call":
            mid = data.get("message_id")
            if not mid:
                return
            self.templates.add(mid)
            call = self.call_for(record)
            entry = self.radio_entry(call, mid, agent)
            entry["instant"] = True
            entry["priority"] = data.get("priority")
            entry["text"] = _said(data.get("spoken_text"))
            if entry["agent"]:
                self._mark_instant(call, entry["agent"])
        elif kind in (
            "radio_queued",
            "radio_late",
            "radio_held",
            "radio_aired",
            "radio_expired",
            "radio_superseded",
            "radio",
        ):
            mid = data.get("message_id")
            if not mid or agent == "driver":
                return  # the driver's own question is the event, not a call
            found = self.by_message.get(mid)
            call = found[0] if found else self.call_for(record)
            entry = self.radio_entry(call, mid, agent)
            if entry["instant"] and entry["agent"]:
                self._mark_instant(call, entry["agent"])
            entry["priority"] = data.get("priority") or entry["priority"]
            if kind == "radio_late":
                entry["late_by_s"] = data.get("late_by_s")
            elif kind == "radio_held":
                entry["status"] = "held"
                entry["held_reason"] = data.get("held_reason")
                entry["text"] = _said(data.get("spoken_text")) or entry["text"]
            elif kind == "radio_aired":
                late = bool(data.get("late"))
                entry["status"] = "late" if late else "on_time"
                if late and data.get("late_by_s") is not None:
                    entry["late_by_s"] = data.get("late_by_s")
                entry["held_s"] = data.get("held_s")
                entry["released_by"] = data.get("released_by")
                entry["air_time"] = t
            elif kind == "radio_expired":
                entry["status"] = "dropped"
                entry["reason"] = data.get("reason")
                entry["air_time"] = t
            elif kind == "radio_superseded":
                entry["status"] = "superseded"
                entry["reason"] = data.get("reason")
                entry["air_time"] = t
            elif kind == "radio":
                entry["text"] = _said(data.get("spoken_text")) or entry["text"]
                if data.get("refused"):
                    entry["status"] = "withheld"

    def _mark_instant(self, call: Call, agent: str) -> None:
        entry = self.agent_entry(call, agent)
        if entry is None or entry["status"] == "skipped":
            self.set_agent(call, agent, "instant")

    def finish(self) -> list[Call]:
        for call in self.calls:
            _settle(call)
        return self.calls


def _said(text: Any) -> str:
    s = str(text or "")
    return s[len(LATE_PREFIX) :] if s.startswith(LATE_PREFIX) else s


def _run_fact_check(run: dict) -> str:
    checks = run["checks"]
    if run["status"] != "done":
        return "pending"
    if run["outcome"] == "refused":
        return "withheld"
    if not checks:
        return "none"
    if not checks[-1]["ok"]:
        return "failed"
    return "fixed" if any(not c["ok"] for c in checks) else "passed"


_FACT_ORDER = ("pending", "withheld", "failed", "fixed", "passed", "none")


def _settle(call: Call) -> None:
    took = any(a["status"] == "took" for a in call.agents)
    if call.runs or took:
        call.route = "agent"
    elif call.radio:
        call.route = "instant"
    elif any(a["status"] in ("skipped", "dropped") for a in call.agents):
        call.route = "skipped"
    elif call.blocked:
        call.route = "blocked"
    else:
        call.route = "none"

    if call.runs:
        facts = [r["fact_check"] for r in call.runs]
        call.fact_check = next(f for f in _FACT_ORDER if f in facts)
    elif took:
        call.fact_check = "pending"
    elif call.route == "instant":
        call.fact_check = "not_needed"
    else:
        call.fact_check = "none"

    working = any(r["status"] == "working" for r in call.runs)
    waiting = took and len(call.runs) < sum(1 for a in call.agents if a["status"] == "took")
    queued = any(r["status"] in ("queued", "held") for r in call.radio)
    call.status = "working" if working or waiting or queued else "done"


def _seq_key(record: dict) -> int:
    seq = record.get("seq")
    return seq if isinstance(seq, int) else 0


def build(records: list[dict] | None, up_to: float | None = None) -> list[Call]:
    """Every call in the journal, oldest first; only records at or before ``up_to``.

    A ``radio`` record carries the time its text was computed, so at a cursor between
    computing and airing it shows the words with the call still queued.
    """
    builder = _Builder()
    for record in sorted(records or [], key=_seq_key):
        if not isinstance(record, dict):
            continue
        t = record.get("session_time")
        if up_to is not None and t is not None and t > up_to:
            continue
        builder.apply(record)
    return builder.finish()


def visible(calls: list[Call], agent: str | None = None) -> list[Call]:
    """Calls worth a strip (something was said, tried or skipped), newest first.

    ``agent`` keeps the calls that agent took, voiced or skipped.
    """
    out = [c for c in calls if c.route != "none"]
    if agent:
        out = [
            c
            for c in out
            if any(a["agent"] == agent for a in c.agents)
            or any(r["agent"] == agent for r in c.radio)
        ]
    return list(reversed(out))


def summary(calls: list[Call]) -> dict:
    """The funnel: noticed -> no call / instant / to an agent / skipped -> on air."""
    radio = [r for c in calls for r in c.radio]
    runs = [r for c in calls for r in c.runs if r["status"] == "done"]
    latencies = [r["latency_ms"] for r in runs if is_num(r["latency_ms"])]
    return {
        "noticed": len(calls),
        "no_call": sum(1 for c in calls if c.route in ("none", "blocked")),
        "instant": sum(1 for c in calls if c.route == "instant"),
        "to_agent": sum(1 for c in calls if c.route == "agent"),
        "skipped": sum(1 for c in calls if c.route == "skipped"),
        "runs": len(runs),
        "mean_run_s": sum(latencies) / len(latencies) / 1000 if latencies else None,
        "on_air": sum(1 for r in radio if r["status"] in ("on_time", "late")),
        "late": sum(1 for r in radio if r["status"] == "late"),
        "dropped": sum(1 for r in radio if r["status"] in ("dropped", "superseded")),
        "fixed": sum(1 for c in calls if c.fact_check == "fixed"),
        "working": sum(1 for c in calls if c.status == "working"),
    }


# --- the five steps -------------------------------------------------------------------


def _agent_names(agents: list[str]) -> str:
    return " + ".join(sentence(humanise(a)) for a in agents)


def _seconds(ms: Any) -> str:
    return f"{num(ms / 1000, 1)} s" if is_num(ms) else ""


def _caught(run: dict) -> str:
    failed = [c for c in run["checks"] if not c["ok"]]
    figures = [u for c in failed for u in c["unsupported"]]
    if figures:
        return ", ".join(f'"{u}"' for u in figures)
    if any(c["too_long"] for c in failed):
        return "too long"
    return "a problem"


def _fact_step(call: Call) -> dict:
    fact = call.fact_check
    runs = [r for r in call.runs if r["fact_check"] == fact]
    many = len([r for r in call.runs if r["status"] == "done"]) > 1
    if fact == "fixed":
        run = runs[0]
        reasons = [r for c in run["checks"] if not c["ok"] for r in c["reasons"]]
        caught = _caught(run)
        if reasons:
            detail = reasons[0]
        elif caught == "too long":
            detail = "the first answer was over the word limit"
        else:
            detail = "rewritten before it aired"
        title = "Too long, rewritten" if caught == "too long" else f"Caught {caught}, fixed"
        return _step("fact", "Fact check", title, detail, "warn")
    if fact == "withheld":
        run = runs[0]
        reasons = [r for c in run["checks"] if not c["ok"] for r in c["reasons"]]
        return _step(
            "fact", "Fact check", "Withheld", reasons[0] if reasons else "not backed by data", "bad"
        )
    if fact == "failed":
        return _step("fact", "Fact check", "Failed", f"caught {_caught(runs[0])}", "bad")
    if fact == "passed":
        return _step(
            "fact", "Fact check", "All passed" if many else "Passed", "every number traced", "good"
        )
    if fact == "pending":
        return _step("fact", "Fact check", "Waiting", "checked before it airs", "muted")
    if fact == "not_needed":
        return _step("fact", "Fact check", "Not needed", "fixed phrase from the data", "muted")
    return _step("fact", "Fact check", "No check", "", "muted")


def _step(key: str, label: str, title: str, detail: str, tone: str, **extra: Any) -> dict:
    return {"key": key, "label": label, "title": title, "detail": detail, "tone": tone, **extra}


def _who_step(call: Call) -> dict:
    took = [a["agent"] for a in call.agents if a["status"] in ("took", "instant")]
    skipped = [a for a in call.agents if a["status"] == "skipped"]
    dropped = [a for a in call.agents if a["status"] == "dropped"]
    if call.route == "agent":
        detail = ""
        if call.replaced:
            older = ", ".join(humanise(r["event_type"]) for r in call.replaced)
            detail = f"kept this, dropped the older {older}"
        elif len(took) > 1:
            detail = "in parallel"
        waiting = [r for r in call.runs if r["status"] == "working"]
        if not call.runs and took:
            detail = "waiting to start"
        elif waiting and not detail:
            detail = "working on it"
        return _step("who", "Who took it", _agent_names(took), detail, "agent", agents=took)
    if call.route == "instant":
        voices = [r["agent"] for r in call.radio if r["agent"]]
        voices = list(dict.fromkeys(voices))
        title = _agent_names(voices) or "Pitwall"
        if skipped:
            title = f"{_agent_names([skipped[0]['agent']])} skipped · {title}"
            detail = f"{humanise(skipped[0]['agent'])} {SKIP_REASONS.get(skipped[0]['reason'], '')}"
        else:
            detail = "instant, no AI"
        return _step("who", "Who took it", title, detail.strip(), "agent", agents=voices)
    if call.route == "skipped":
        entry = (skipped or dropped)[0]
        names = [a["agent"] for a in skipped + dropped]
        if entry["status"] == "dropped":
            title = f"{_agent_names(names)} dropped it"
            detail = f"took the newer {humanise(entry['reason'])} instead"
        else:
            title = f"{_agent_names(names)} skipped"
            detail = SKIP_REASONS.get(entry["reason"] or "", humanise(entry["reason"]))
        return _step("who", "Who took it", title, detail, "muted", agents=names)
    if call.route == "blocked":
        return _step(
            "who",
            "Who took it",
            "Nobody",
            BLOCK_REASONS.get(call.blocked or "", humanise(call.blocked)),
            "muted",
            agents=[],
        )
    return _step("who", "Who took it", "No call needed", "", "muted", agents=[])


def _checked_step(call: Call) -> dict:
    if call.route != "agent":
        if call.route == "instant":
            return _step("checked", "What it checked", "No AI needed", "fixed phrase", "muted")
        return _step("checked", "What it checked", "Nothing", "", "muted")
    tools: list[str] = []
    for run in call.runs:
        for tool in run["tools"]:
            if tool not in tools:
                tools.append(tool)
    title = sentence(", ".join(tool_label(t) for t in tools)) or "Its own notes"
    done = [r for r in call.runs if r["status"] == "done"]
    if not done:
        return _step("checked", "What it checked", title if tools else "Working", "", "muted")
    turns = sum(r["turns"] for r in done)
    parts = [f"{turns} model turn{'' if turns == 1 else 's'}"] if turns else []
    parts += [s for s in (_seconds(r["latency_ms"]) for r in done) if s]
    return _step("checked", "What it checked", title, " · ".join(parts), "plain")


def _air_label(entries: list[dict]) -> tuple[str, str]:
    statuses = [e["status"] for e in entries]
    if not entries:
        return "Nothing on air", "muted"
    if all(s in ("queued", "held") for s in statuses):
        return ("Waiting for the straight" if "held" in statuses else "Queued"), "muted"
    if all(s in ("dropped", "superseded", "withheld") for s in statuses):
        first = entries[0]
        word = {"dropped": "Dropped", "superseded": "Replaced", "withheld": "Withheld"}
        return word[first["status"]], "bad"
    gone = sum(1 for s in statuses if s in ("dropped", "superseded", "withheld"))
    tail = f", {gone} not aired" if gone else ""
    late = [e for e in entries if e["status"] == "late"]
    if late:
        secs = late[0]["late_by_s"]
        when = f"{integer(secs)} s late" if is_num(secs) else "late"
        if len(late) < len(entries) - gone:
            return f"On air · on time, then {when}{tail}", "warn"
        return f"On air · {when}{tail}", "warn"
    return f"On air · on time{tail}", "warn" if gone else "good"


def _air_step(call: Call) -> dict:
    label, tone = _air_label(call.radio)
    lines = [
        {"agent": e["agent"], "text": e["text"], "status": e["status"], "reason": e["reason"]}
        for e in call.radio
    ]
    reason = next((e["reason"] for e in call.radio if e["reason"]), "")
    title = lines[0]["text"] if len(lines) == 1 else ""
    return _step("air", label, title, reason or "", tone, lines=lines)


def strip(call: Call) -> list[dict]:
    """The five steps of a call as display text: ``[{key, label, title, detail, tone}]``.

    ``tone`` is good | warn | bad | muted | plain | agent; the "who" step lists its
    ``agents`` and the "air" step its ``lines`` so a view can colour names.
    """
    lap = f"lap {call.lap}" if call.lap is not None else ""
    happened = _step(
        "happened", "What happened", call.title, call.detail or lap, "plain", lap=call.lap
    )
    return [happened, _who_step(call), _checked_step(call), _fact_step(call), _air_step(call)]


# --- live feeds -----------------------------------------------------------------------


def _time(record: dict) -> float:
    t = record.get("session_time")
    return t if is_num(t) else float("-inf")


def merge_live(
    activity: list[dict] | None, events: list[dict] | None, radio: list[dict] | None
) -> list[dict]:
    """One journal-shaped record list from the three live feeds, ready for ``build``.

    The server pushes the agent activity (``/pitwall/activity``, ``activity`` frames),
    the detector events (``/racestate/events``, ``event`` frames) and the radio
    messages (``radio`` frames) separately, without one shared ``seq``. Activity keeps
    its own order; each event goes in before the first activity record at or after its
    time, so its call exists before the dispatch that names it; radio messages, which
    only add the spoken words, go last. Records get a fresh ``seq`` in that order.
    """
    acts = sorted(
        (r for r in activity or [] if isinstance(r, dict)),
        key=lambda r: r.get("seq") if isinstance(r.get("seq"), int) else 0,
    )
    evs = sorted(
        (
            {
                "kind": "race_event",
                "session_time": e.get("session_time"),
                "tick": e.get("tick"),
                "agent": None,
                "run_id": None,
                "event_key": e.get("key") or e.get("event_type"),
                "data": e,
            }
            for e in events or []
            if isinstance(e, dict)
        ),
        key=_time,
    )
    out: list[dict] = []
    i = 0
    for record in acts:
        while i < len(evs) and _time(evs[i]) <= _time(record):
            out.append(evs[i])
            i += 1
        out.append(record)
    out.extend(evs[i:])
    for message in radio or []:
        if isinstance(message, dict) and message.get("message_id"):
            out.append(
                {
                    "kind": "radio",
                    "session_time": message.get("session_time"),
                    "agent": message.get("agent"),
                    "event_key": (message.get("event_ref") or {}).get("key"),
                    "data": message,
                }
            )
    return [{**r, "seq": n} for n, r in enumerate(out, 1)]
