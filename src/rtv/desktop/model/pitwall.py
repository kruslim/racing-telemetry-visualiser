"""The Pitwall screen's view rules: summary cards, race-long lanes and topic filters.

The Pitwall answers "why did an agent say that?". Its unit is the call strip
(``model.calls``); this module adds the three things around the strips:

- ``cards(calls)``: the funnel as cards, from what the race engine noticed to what
  went on air, with the reasons in the driver's words;
- ``lanes(calls)`` and ``lap_marks(calls)``: every call across the race, one lane per
  agent plus the driver's own questions, for the race-long chart;
- ``TOPICS``, ``filter_calls`` and ``topic_counts``: the filter list beside the strips.

Pure: no Qt, no clock. Built only from ``Call`` objects, so a live session and a
recorded journal read the same. The web review's Pitwall screen runs a JS twin
(``frontend/js/shared/pitwall-model.js``); both pass ``view_golden/pitwall.json``.
"""

from __future__ import annotations

from collections import Counter

from .calls import SKIP_REASONS, Call, summary, visible
from .format import clock, humanise, integer, is_num, num

#: The lanes of the race-long chart, top to bottom: (key, title).
LANES = [
    ("strategist", "Strategist"),
    ("vehicle_engineer", "Engineer"),
    ("spotter", "Spotter"),
    ("coach", "Coach"),
    ("race_control", "Race control"),
    ("you", "You asked"),
]

#: The filter list: (key, label). Each owns a slice of the calls.
TOPICS = [
    ("all", "All calls"),
    ("strategist", "Strategist: fuel, stop"),
    ("coach", "Coach: driving"),
    ("vehicle_engineer", "Engineer: car, tyres"),
    ("spotter", "Spotter, race control"),
    ("questions", "Your questions"),
    ("trouble", "Late, fixed or dropped"),
]

#: Which agents a topic covers (the others filter on something else).
TOPIC_AGENTS = {
    "strategist": {"strategist"},
    "coach": {"coach"},
    "vehicle_engineer": {"vehicle_engineer"},
    "spotter": {"spotter", "race_control"},
}

#: The routing rules, in short (``docs/PITWALL.md``), shown under the filters.
RULES = (
    "Each kind of moment goes to the agent that owns it. Agents never talk to each "
    "other; each hears the last few radio calls. Every number is checked against the "
    "data before it airs. A call over 20 s old airs marked late; one that is no longer "
    "true is dropped."
)

#: Why a call was skipped, as the end of "skipped: ...".
SKIPPED_WHY = {
    "cooldown": "the agent had just spoken on it",
    "already_told": "the driver already had this tip",
    "disabled": "the agent was turned off",
    "roster": "the agent was not on for this session",
    "dropped": "a newer moment replaced it",
}

GONE = ("dropped", "superseded", "withheld")


# --- summary cards --------------------------------------------------------------------


def _top(counter: Counter, n: int = 2) -> list[str]:
    return [humanise(k) for k, _ in counter.most_common(n) if k]


def cards(calls: list[Call]) -> list[dict]:
    """The funnel as cards: ``[{key, value, text, late?}]``, left to right.

    noticed -> (no call | instant | to an agent | skipped) -> on air. The texts give
    the real reasons from these calls (which moments needed no call, why calls were
    skipped), not fixed examples.
    """
    s = summary(calls)
    quiet = Counter(c.event_type for c in calls if c.route in ("none", "blocked"))
    examples = _top(quiet)
    no_call = "needed no call" + (f" ({', '.join(examples)}…)" if examples else "")
    why: Counter = Counter()
    for call in calls:
        if call.route != "skipped":
            continue
        for entry in call.agents:
            if entry["status"] == "skipped":
                why[entry.get("reason") or ""] += 1
            elif entry["status"] == "dropped":
                why["dropped"] += 1
    reasons = [SKIPPED_WHY.get(k, SKIP_REASONS.get(k, humanise(k))) for k, _ in why.most_common(2)]
    skipped = "skipped" + (f": {' or '.join(reasons)}" if reasons else "")
    mean = s["mean_run_s"]
    to_agent = "handed to an AI agent" + (
        f", {num(mean, 1)} s average to answer" if mean is not None else ""
    )
    on_air = "calls on air"
    extras = []
    if s["fixed"]:
        extras.append(
            f"{s['fixed']} {'was' if s['fixed'] == 1 else 'were'} caught by the fact check"
            " and fixed first"
        )
    if s["dropped"]:
        extras.append(f"{s['dropped']} dropped as out of date")
    if extras:
        on_air += ". " + extras[0][:1].upper() + extras[0][1:]
        if len(extras) > 1:
            on_air += f"; {extras[1]}"
    return [
        {
            "key": "noticed",
            "value": s["noticed"],
            "text": "things the race engine noticed (rules, no AI)",
        },
        {"key": "no_call", "value": s["no_call"], "text": no_call},
        {
            "key": "instant",
            "value": s["instant"],
            "text": "instant calls from a fixed phrase, no AI",
        },
        {"key": "to_agent", "value": s["to_agent"], "text": to_agent},
        {"key": "skipped", "value": s["skipped"], "text": skipped},
        {"key": "on_air", "value": s["on_air"], "text": on_air, "late": s["late"]},
    ]


# --- race-long lanes ------------------------------------------------------------------


def _air_words(entry: dict) -> str:
    status = entry["status"]
    if status == "on_time":
        return "on time"
    if status == "late":
        secs = entry.get("late_by_s")
        return f"{integer(secs)} s late" if is_num(secs) else "late"
    if status in ("queued", "held"):
        return "queued"
    return {"dropped": "dropped", "superseded": "replaced", "withheld": "withheld"}[status]


def _when(call: Call) -> str:
    lap = f" · lap {call.lap}" if call.lap is not None else ""
    return f"{clock(call.session_time)}{lap}"


def lanes(calls: list[Call]) -> list[dict]:
    """Every call across the race as points: ``[{lane, t, status, call_id, label}]``.

    One point per radio line in its agent's lane, at the time of the moment that caused
    it (status on_time | late | queued | dropped), and one in the "you" lane for each
    question the driver asked (status asked). Calls without a time are left out.
    """
    known = {key for key, _ in LANES}
    out: list[dict] = []
    for call in calls:
        if not is_num(call.session_time):
            continue
        if call.event_type == "driver_question":
            out.append(
                {
                    "lane": "you",
                    "t": call.session_time,
                    "status": "asked",
                    "call_id": call.id,
                    "label": f"{_when(call)} · You asked {call.detail}".rstrip(),
                }
            )
        for entry in call.radio:
            agent = entry.get("agent")
            if agent not in known:
                continue
            status = "dropped" if entry["status"] in GONE else entry["status"]
            text = f': "{entry["text"]}"' if entry.get("text") else ""
            out.append(
                {
                    "lane": agent,
                    "t": call.session_time,
                    "status": status,
                    "call_id": call.id,
                    "label": f"{_when(call)} · {call.title} · {humanise(agent)}{text} "
                    f"({_air_words(entry)})",
                }
            )
    return out


def lap_marks(calls: list[Call]) -> list[tuple[int, float]]:
    """``[(lap, session_time)]`` where each lap started: the race engine's lap events.

    A ``lap_completed`` event at time t carries the lap that starts then. Without any,
    the first call seen on each lap stands in.
    """
    marks: dict[int, float] = {}
    for call in calls:
        if (
            call.event_type == "lap_completed"
            and call.lap is not None
            and is_num(call.session_time)
        ):
            marks.setdefault(call.lap, call.session_time)
    if not marks:
        for call in calls:
            if call.lap is not None and is_num(call.session_time):
                if call.lap not in marks or call.session_time < marks[call.lap]:
                    marks[call.lap] = call.session_time
    return sorted(marks.items())


# --- topic filters --------------------------------------------------------------------


def _voiced(call: Call, agents: set[str]) -> bool:
    return any(a["agent"] in agents for a in call.agents) or any(
        r["agent"] in agents for r in call.radio
    )


def _trouble(call: Call) -> bool:
    return call.fact_check in ("fixed", "failed", "withheld") or any(
        r["status"] in ("late",) + GONE for r in call.radio
    )


def in_topic(call: Call, topic: str) -> bool:
    if topic in TOPIC_AGENTS:
        return _voiced(call, TOPIC_AGENTS[topic])
    if topic == "questions":
        return call.event_type == "driver_question"
    if topic == "trouble":
        return _trouble(call)
    return True


def filter_calls(calls: list[Call], topic: str = "all") -> list[Call]:
    """The strips for a topic, newest first (only calls worth a strip)."""
    return [c for c in visible(calls) if in_topic(c, topic)]


def topic_counts(calls: list[Call]) -> dict[str, int]:
    shown = visible(calls)
    return {key: sum(1 for c in shown if in_topic(c, key)) for key, _ in TOPICS}


def topic_lanes(topic: str) -> set[str] | None:
    """The lanes a topic is about, to dim the rest of the chart; None keeps them all."""
    if topic in TOPIC_AGENTS:
        return set(TOPIC_AGENTS[topic])
    if topic == "questions":
        return {"you"}
    return None
