"""The Race screen: what matters right now, as plain text. Pure Python, no Qt.

The screen answers one question, so every block here is built from deterministic
data only (the race-state snapshot, the detector events and the call model), never
from what an agent said:

- ``header``: lap, position, time or laps left, last and best lap, the flag.
- ``next_action``: the one thing to do, from the race plan's rules (box this lap,
  box on lap N, no stop needed, serve a penalty...), and which agent is confirming it.
- ``fuel_card`` / ``tyre_card`` / ``car_card``: one status word and one number each.
- ``watch``: corners where the driver keeps going off, locking up or spinning the
  wheels, and track limits.
- ``agent_chips`` / ``working`` / ``on_air``: the pitwall in one column, from
  ``model.calls`` (who is working on what, and what aired, late or on time).

Missing data reads ``n/a`` with a reason, never zero (the n/a rule). The web Race
screen runs a JS twin (``frontend/js/shared/race-model.js``); both pass
``view_golden/race.json``.
"""

from __future__ import annotations

from typing import Any

from . import calls as cm
from . import view_model as vm
from .format import (
    NA,
    clock,
    corner_title,
    corner_words,
    humanise,
    integer,
    is_num,
    lap_time,
    num,
    signed,
)

AGENTS = ("strategist", "vehicle_engineer", "spotter", "coach", "race_control")
AGENT_NAME = {
    "strategist": "Strategist",
    "vehicle_engineer": "Engineer",
    "spotter": "Spotter",
    "coach": "Coach",
    "race_control": "Race control",
}
#: Above this spread across the four tyres (°C) the tyre card says "Uneven".
TYRE_SPREAD_C = 5.0
#: A pressure trend above this (kPa a lap) is worth a sentence.
PRESSURE_TREND_KPA = 1.0
#: Places with at least this many offs make the watch list.
WATCH_OFFS = 2
WATCH_LIMIT = 3
#: Repeated problems (``recurring_issue``) the watch list shows, in its words. Repeated
#: offs are already counted from the offtrack events themselves.
REPEAT_WORDS = {"lockup": "lockups", "wheelspin": "wheelspin"}
#: A repeated problem stays on the list while it happened on at least this many of the
#: detector's last ``window_laps`` laps, so a cured one leaves it.
WATCH_REPEAT_LAPS = 2
#: The voices whose calls about a place the watch list counts.
WATCH_VOICES = ("coach", "vehicle_engineer")
ON_AIR_LIMIT = 8
FLAG_WORD = {
    "green": "GREEN FLAG",
    "yellow": "YELLOW FLAG",
    "red": "RED FLAG",
    "white": "FINAL LAP",
    "checkered": "CHEQUERED",
    "unknown": "FLAG n/a",
}
#: Event types whose ``humanise`` reads badly in a sentence.
EVENT_WORDS = {"offtrack": "off track", "track_limits": "track limits"}
FLAG_TONE = {"green": "good", "yellow": "warn", "red": "bad", "white": "plain"}


def _d(value: Any) -> dict:
    return value if isinstance(value, dict) else {}


def agent_name(agent: Any) -> str:
    return AGENT_NAME.get(str(agent), humanise(agent).capitalize() if agent else "Pitwall")


def _laps(n: Any) -> str:
    return f"{integer(n)} lap{'' if integer(n) == '1' else 's'}"


# --- header ---------------------------------------------------------------------------


def _best_lap_number(state: dict, best: Any) -> int | None:
    if not is_num(best):
        return None
    for lap in state.get("laps") or []:
        t = _d(lap).get("lap_time")
        if is_num(t) and abs(t - best) < 0.01:
            return lap.get("lap")
    return None


def header(state: dict | None) -> dict:
    """The top band: ``{lap, position, remaining, remaining_note, last, last_delta,
    last_tone, best, best_note, flag, flag_tone}`` as display strings."""
    state = _d(state)
    player = _d(state.get("player"))
    session = _d(state.get("session"))
    fuel = _d(state.get("fuel"))
    flags = _d(state.get("flags"))
    lap = player.get("lap")
    position = player.get("position")
    if is_num(session.get("laps_remaining")):
        remaining = integer(session["laps_remaining"])
        remaining_label = "LAPS LEFT"
        note = f"of {integer(session['laps_total'])}" if is_num(session.get("laps_total")) else ""
    else:
        remaining = clock(session.get("time_remaining"))
        remaining_label = "TIME LEFT"
        laps = fuel.get("laps_to_finish")
        note = ("last lap" if laps < 1 else f"≈ {_laps(laps)}") if is_num(laps) else ""
    last = player.get("last_lap_time")
    best = player.get("best_lap_time")
    delta = last - best if is_num(last) and is_num(best) and last > 0 and best > 0 else None
    best_lap = _best_lap_number(state, best)
    phase = flags.get("phase") or "unknown"
    return {
        "lap": integer(lap) if is_num(lap) and lap >= 0 else NA,
        "position": f"P{integer(position)}" if is_num(position) and position > 0 else NA,
        "remaining_label": remaining_label,
        "remaining": remaining,
        "remaining_note": note,
        "last": lap_time(last),
        "last_delta": "" if delta is None else ("best" if delta < 0.0005 else signed(delta, 2)),
        "last_tone": "good" if delta is not None and delta < 0.0005 else "warn",
        "best": lap_time(best),
        "best_note": f"lap {best_lap}" if best_lap is not None else "",
        "flag": FLAG_WORD.get(phase, str(phase).upper()),
        "flag_tone": FLAG_TONE.get(phase, "muted"),
    }


# --- next action ----------------------------------------------------------------------


def _plan_value(plan: dict, name: str) -> Any:
    return _d(plan.get(name)).get("value")


def _plan_source(plan: dict) -> str:
    version = plan.get("version")
    revisions = [r for r in plan.get("revisions") or [] if _d(r).get("accepted", True)]
    since = revisions[-1].get("lap") if revisions else None
    text = "from the race plan (rule-based"
    if is_num(version):
        text += f", v{integer(version)}"
        if is_num(since):
            text += f" since lap {integer(since)}"
    return text + ")"


def _fuel_sentence(fuel: dict) -> str:
    level, laps, finish = fuel.get("level"), fuel.get("laps_remaining"), fuel.get("laps_to_finish")
    if not is_num(level):
        return ""
    text = f"You have {num(level, 1)} L"
    if is_num(laps):
        text += f", enough for {num(laps, 1)} laps"
        if is_num(finish):
            text += f", and about {integer(finish)} to the flag"
    return text + "."


def _working_on(calls: list[cm.Call], agent: str, now: Any) -> dict | None:
    for item in working(calls, now):
        if item["agent"] == agent:
            return item
    return None


def next_action(state: dict | None, calls: list[cm.Call] | None = None, now: Any = None) -> dict:
    """The one thing to do now: ``{headline, detail, source, tone, confirming}``.

    ``tone`` is ``bad`` (act this lap), ``warn`` (act soon) or ``plain``.
    ``confirming`` names an agent working on a call right now, or is ``""``.
    """
    state = _d(state)
    calls = calls or []
    caps = _d(state.get("capabilities"))
    if not caps.get("session"):
        return {
            "headline": "Waiting for telemetry",
            "detail": "Start a replay of a recorded race, or live capture from iRacing.",
            "source": "",
            "tone": "muted",
            "confirming": "",
        }
    player = _d(state.get("player"))
    fuel = _d(state.get("fuel"))
    flags = _d(state.get("flags"))
    lifecycle = _d(state.get("lifecycle"))
    control = _d(state.get("race_control"))
    plan = _d(state.get("plan"))
    lap = player.get("lap")
    out = {"source": "", "tone": "plain", "confirming": ""}

    if lifecycle.get("state") in ("checkered", "ended") or flags.get("phase") == "checkered":
        pos = player.get("position")
        out.update(
            headline="Race over",
            detail=(f"You finished P{integer(pos)}. " if is_num(pos) and pos > 0 else "")
            + "The Debrief screen has what to work on.",
            source="from the session state",
            tone="plain",
        )
    elif control.get("penalty"):
        flags_shown = ", ".join(humanise(p) for p in control["penalty"])
        where = "in the pit lane" if control.get("serve_in_pit") else "as race control says"
        out.update(
            headline="Serve the penalty",
            detail=f"{flags_shown.capitalize()} flag showing: serve it {where}.",
            source="from the driver flags",
            tone="bad",
        )
    elif player.get("on_pit_road"):
        add = _plan_value(plan, "fuel_to_add_l")
        out.update(
            headline="In the pit lane",
            detail=(f"The plan adds {num(add, 1)} L. " if is_num(add) else "")
            + "Watch the pit limiter.",
            source=_plan_source(plan) if plan else "from the session state",
            tone="warn",
        )
    elif flags.get("phase") == "yellow":
        out.update(
            headline="Yellow flag",
            detail="No overtaking until the green.",
            source="from the flags",
            tone="warn",
        )
    elif plan:
        out.update(_plan_action(plan, fuel, lap))
    else:
        lifecycle_type = lifecycle.get("session_type")
        out.update(
            headline="No plan yet",
            detail=(
                "The race plan exists only in a race."
                if lifecycle_type not in (None, "race")
                else "It appears once the fuel model has a clean green lap."
            ),
            source="",
            tone="muted",
        )

    if not out["confirming"]:
        busy = _working_on(calls, "strategist", now) if out["tone"] in ("bad", "warn") else None
        busy = busy or next(iter(working(calls, now)), None)
        if busy:
            who, about = agent_name(busy["agent"]), busy["because_short"]
            if busy["state"] == "queued for air":
                out["confirming"] = f"{who} has a call on {about} queued for the radio"
            else:
                took = f", {integer(busy['elapsed_s'])} s" if is_num(busy["elapsed_s"]) else ""
                out["confirming"] = f"{who} is working on {about} ({busy['state']}{took})"
    return out


def _plan_action(plan: dict, fuel: dict, lap: Any) -> dict:
    stops = _plan_value(plan, "stop_count")
    stop_lap = _plan_value(plan, "next_stop_lap")
    add = _plan_value(plan, "fuel_to_add_l")
    pace = _plan_value(plan, "pace_target_s")
    source = _plan_source(plan)
    add_text = f"Add {num(add, 1)} L. " if is_num(add) else ""
    if is_num(stops) and stops > 0 and is_num(stop_lap) and is_num(lap):
        to_go = int(stop_lap) - int(lap)
        laps_left = fuel.get("laps_remaining")
        if to_go <= 0 or (is_num(laps_left) and laps_left < 1):
            headline = "Box this lap"
            tone = "bad"
        elif to_go == 1:
            headline = "Box next lap"
            tone = "warn"
        else:
            headline = f"Box on lap {integer(stop_lap)}"
            tone = "plain"
        detail = add_text + _fuel_sentence(fuel)
        if to_go > 1:
            detail = f"{to_go} laps from now. " + detail
        return {"headline": headline, "detail": detail.strip(), "source": source, "tone": tone}
    if is_num(stops) and stops == 0:
        margin = fuel.get("margin_laps")
        detail = []
        if is_num(margin):
            detail.append(f"Fuel to the flag with {num(margin, 1)} laps in hand.")
        if is_num(pace):
            detail.append(f"Pace target {lap_time(pace)}.")
        return {
            "headline": "No stop: race to the flag",
            "detail": " ".join(detail),
            "source": source,
            "tone": "plain",
        }
    missing = _d(plan.get("missing"))
    reason = missing.get("next_stop_lap") or missing.get("stop_count") or ""
    return {
        "headline": "Keep it steady",
        "detail": str(reason) or "The plan has no stop lap yet.",
        "source": source,
        "tone": "plain",
    }


# --- cards ----------------------------------------------------------------------------


def _card(title: str, status: str, tone: str, value: str, detail: str) -> dict:
    return {"title": title, "status": status, "tone": tone, "value": value, "detail": detail}


def fuel_card(state: dict | None) -> dict:
    state = _d(state)
    if not _d(state.get("capabilities")).get("fuel"):
        return _card("FUEL", "", "muted", NA, "No fuel data in this session.")
    fuel = _d(state.get("fuel"))
    margin = fuel.get("margin_laps")
    per_lap = fuel.get("per_lap")
    rate = f" {num(per_lap, 2)} L a lap." if is_num(per_lap) else ""
    if not is_num(margin):
        level = fuel.get("level")
        return _card(
            "FUEL",
            "Learning",
            "muted",
            num(level, 1, " L"),
            "The margin appears after a clean green lap.",
        )
    if margin < 0:
        return _card(
            "FUEL", "Stop needed", "bad", f"{signed(margin, 1)} laps",
            "Short to the flag without a stop." + rate,
        )  # fmt: skip
    if margin < 1:
        return _card(
            "FUEL", "Tight", "warn", f"{signed(margin, 1)} laps",
            "Just enough to the flag: save a little." + rate,
        )  # fmt: skip
    return _card(
        "FUEL", "Enough", "good", f"{signed(margin, 1)} laps",
        "In hand at the flag." + rate,
    )  # fmt: skip


def tyre_card(state: dict | None) -> dict:
    state = _d(state)
    if not _d(state.get("capabilities")).get("tyres"):
        return _card("TYRES", "", "muted", NA, "No tyre data in this session.")
    tyres = _d(state.get("tyres"))
    temps = [v for v in _d(tyres.get("temps")).values() if is_num(v)]
    pressures = [v for v in _d(tyres.get("pressures")).values() if is_num(v)]
    if not temps:
        return _card("TYRES", "", "muted", NA, "No tyre temperatures yet.")
    avg_t = sum(temps) / len(temps)
    value = f"{integer(avg_t)} °C"
    if pressures:
        value += f" · {integer(sum(pressures) / len(pressures))} kPa"
    spread = max(temps) - min(temps)
    laps = _d(state.get("player")).get("laps_on_tyres")
    on_set = f" {_laps(laps)} on this set." if is_num(laps) else ""
    trend = [v for v in _d(tyres.get("pressure_trend")).values() if is_num(v)]
    rising = max(trend) if trend else None
    pressure = ""
    if is_num(rising) and rising > PRESSURE_TREND_KPA:
        pressure = f" Pressures rising {num(rising, 1)} kPa a lap."
    old = vm.temps_age(tyres)
    if old:  # says nothing about the tyres now, so it gets no verdict
        return _card("TYRES", "Old reading", "muted", value, old + on_set + pressure)
    if spread > TYRE_SPREAD_C:
        temps_by = _d(tyres.get("temps"))
        hot = max((k for k in temps_by if is_num(temps_by[k])), key=lambda k: temps_by[k])
        return _card(
            "TYRES", "Uneven", "warn", value,
            f"{hot} runs {integer(spread)} °C hotter than the coolest." + on_set,
        )  # fmt: skip
    detail = f"All four within {integer(max(spread, 1))} °C." + on_set + pressure
    return _card("TYRES", "Even", "good", value, detail)


def car_card(state: dict | None) -> dict:
    state = _d(state)
    if not _d(state.get("capabilities")).get("car_health"):
        return _card("CAR", "", "muted", NA, "No car health data in this session.")
    health = _d(state.get("car_health"))
    warnings = [humanise(w) for w in health.get("engine_warnings") or []]
    parts = []
    if is_num(health.get("oil_temp")):
        parts.append(f"oil {integer(health['oil_temp'])} °C")
    if is_num(health.get("water_temp")):
        parts.append(f"water {integer(health['water_temp'])} °C")
    temps = cm.sentence(", ".join(parts)) + "." if parts else ""
    if warnings:
        return _card("CAR", "Warning", "bad", cm.sentence(warnings[0]), temps)
    return _card("CAR", "Healthy", "good", "No warnings", temps)


# --- watch ----------------------------------------------------------------------------


def _place(payload: dict) -> tuple[str, str] | None:
    place = _d(payload.get("place"))
    if not place.get("label"):
        return None
    return str(place["label"]), corner_title(place)


def watch(
    state: dict | None, events: list[dict] | None, calls: list[cm.Call] | None = None
) -> list[dict]:
    """Up to three things to keep an eye on: ``[{title, detail, tone}]``, worst first.

    A place makes the list for repeated offs, or for a ``recurring_issue`` lockup or
    wheelspin there that is still going on: the radio gives one tip about it, so this
    card is where it is followed. The laps come from the pattern and from every single
    lockup or wheelspin at that place since. The detail says who on the radio has
    already called it, coach or engineer; an answer to a question is not a call.
    ``events`` may be in either order.
    """
    state = _d(state)
    places: dict[str, dict] = {}
    singles = _issue_laps(events)
    lap_now = _d(state.get("player")).get("lap")
    if not is_num(lap_now):
        lap_now = max((lap for laps in singles.values() for lap in laps), default=None)
    for event in events or []:
        kind = _d(event).get("event_type")
        payload = _d(_d(event).get("payload"))
        repeat = kind == "recurring_issue" and payload.get("issue") in REPEAT_WORDS
        if kind not in ("offtrack", "incident") and not repeat:
            continue
        found = _place(payload)
        if found is None:
            continue
        key, title = found
        entry = places.setdefault(
            key, {"title": title, "offs": 0, "incidents": 0, "repeats": {}, "said": []}
        )
        if repeat:
            kept = _d(entry["repeats"].get(payload["issue"])).get("last_lap")
            newest = payload.get("last_lap")
            if not (is_num(kept) and is_num(newest) and kept > newest):
                entry["repeats"][payload["issue"]] = payload
        else:
            entry["offs" if kind == "offtrack" else "incidents"] += 1
    names = {key: _d(e).get("name") for key, e in _place_names(events).items()}
    for call in calls or []:
        if call.event_type == "driver_question":
            continue
        found = _place(call.payload)
        for line in call.radio:
            if line["agent"] not in WATCH_VOICES or line["status"] not in ("on_time", "late"):
                continue
            text = line["text"] or ""
            for key, entry in places.items():
                name = names.get(key)
                if (found and found[0] == key) or (name and name.lower() in text.lower()):
                    entry["said"].append((line["agent"], text))
                    break
    for key, entry in places.items():
        for issue, repeat in list(entry["repeats"].items()):
            what = _repeat_text(issue, repeat, singles.get((issue, key)) or set(), lap_now)
            if what is None:
                del entry["repeats"][issue]
            else:
                entry["repeats"][issue] = what
    items = []
    ranked = sorted(
        places.values(), key=lambda e: (-e["offs"], -e["incidents"], -len(e["repeats"]))
    )
    for entry in ranked:
        parts = []
        if entry["offs"] >= WATCH_OFFS:
            what = f"{entry['offs']} offs"
            if entry["incidents"]:
                what += f" and {entry['incidents']} incident{'s' if entry['incidents'] > 1 else ''}"
            parts.append(what + " this race")
        for issue in sorted(entry["repeats"]):
            parts.append(entry["repeats"][issue])
        if not parts:
            continue
        items.append(
            {
                "title": f"{entry['title']}: {', '.join(parts)}",
                "detail": _said(entry["said"]),
                "tone": "warn" if entry["incidents"] or entry["repeats"] else "muted",
            }
        )
    control = _d(state.get("race_control"))
    offs, window = control.get("offs_in_window"), control.get("offs_window_laps")
    incidents = control.get("incidents")
    if is_num(offs) and offs > 0 and is_num(window) and window > 0:
        limit = control.get("incident_limit")
        tail = (
            f"Incidents {integer(incidents)} of {integer(limit)}."
            if is_num(limit) and is_num(incidents)
            else (f"Incidents so far: {integer(incidents)}x." if is_num(incidents) else "")
        )
        threshold = _track_limit_threshold(events)
        warn_at = f"Race control warns at {threshold}. " if threshold else ""
        items.append(
            {
                "title": f"Track limits: {integer(offs)} off{'s' if offs != 1 else ''}"
                f" in the last {integer(window)} laps",
                "detail": (warn_at + tail).strip(),
                "tone": "warn" if threshold and offs >= threshold else "muted",
            }
        )
    items.sort(key=lambda i: {"bad": 0, "warn": 1}.get(i["tone"], 2))
    return items[:WATCH_LIMIT]


def _issue_laps(events: list[dict] | None) -> dict[tuple[str, str], set]:
    """``{(issue, place label): laps}`` of every single lockup and wheelspin."""
    out: dict[tuple[str, str], set] = {}
    for event in events or []:
        event = _d(event)
        found = _place(_d(event.get("payload")))
        if event.get("event_type") in REPEAT_WORDS and found and is_num(event.get("lap")):
            out.setdefault((event["event_type"], found[0]), set()).add(event["lap"])
    return out


def _repeat_text(issue: str, repeat: dict, singles: set, lap_now: float | None) -> str | None:
    """``lockups on 4 of the last 5 laps``, or ``None`` once it has stopped."""
    window, laps = repeat.get("window_laps"), repeat.get("laps")
    if is_num(window) and is_num(lap_now) and isinstance(laps, list):
        hit = {lap for lap in {*laps, *singles} if lap_now - window < lap <= lap_now}
        if len(hit) < WATCH_REPEAT_LAPS:
            return None
        return f"{REPEAT_WORDS[issue]} on {len(hit)} of the last {integer(window)} laps"
    what, count = REPEAT_WORDS[issue], repeat.get("occurrences")
    if is_num(count):
        what += f" {integer(count)}x"
        if is_num(window):
            what += f" in {integer(window)} laps"
    return what


def _said(said: list[tuple[str, str]]) -> str:
    """Who has called it on the radio, how often, and the last words."""
    if not said:
        return "No radio call about it yet."
    who = [AGENT_NAME[a] for a in WATCH_VOICES if any(s[0] == a for s in said)]
    times = "once" if len(said) == 1 else f"{len(said)} times"
    verb = "has" if len(who) == 1 else "have"
    names = who[0] + "".join(f" and {name.lower()}" for name in who[1:])
    return f'{names} {verb} called it {times}, last: "{_short(said[-1][1])}"'


def _place_names(events: list[dict] | None) -> dict[str, dict]:
    out: dict[str, dict] = {}
    for event in events or []:
        place = _d(_d(_d(event).get("payload")).get("place"))
        if place.get("label") and place.get("name"):
            out[str(place["label"])] = place
    return out


def _track_limit_threshold(events: list[dict] | None) -> int | None:
    for event in events or []:
        if _d(event).get("event_type") == "track_limits":
            value = _d(event.get("payload")).get("threshold")
            if is_num(value):
                return int(value)
    return None


def _short(text: str, words: int = 12) -> str:
    parts = str(text).split()
    return " ".join(parts[:words]) + ("…" if len(parts) > words else "")


def field_note(state: dict | None) -> str:
    """Why there is no tower or gaps, when the recording has no field data."""
    caps = _d(_d(state).get("capabilities"))
    if caps.get("session") and not caps.get("standings"):
        return (
            "No field data in this recording, so no gaps, tower or traffic calls. "
            "They appear with live iRacing telemetry."
        )
    return ""


# --- the pitwall column ---------------------------------------------------------------


def _because(call: cm.Call) -> tuple[str, str]:
    """(long, short) reason a call exists, in the driver's words."""
    if call.event_type == "driver_question":
        text = call.payload.get("text")
        if text:
            return f'Because you asked: "{text}"', f'"{text}"'
        return "Because you asked", "your question"
    lap = f", lap {call.lap}" if call.lap is not None else ""
    found = _place(call.payload)
    where = f" at {corner_words(_d(_d(call.payload).get('place')))}" if found else ""
    title = EVENT_WORDS.get(call.event_type) or (
        call.title.lower() if call.title else humanise(call.event_type)
    )
    return f"Because: {title}{where}{lap}", f"{title}{where}"


def working(calls: list[cm.Call] | None, now: Any = None) -> list[dict]:
    """Agents on a call right now, newest first:
    ``[{agent, state, because, because_short, checked, elapsed_s, call_id}]``."""
    out = []
    for call in reversed(calls or []):
        if call.status != "working":
            continue
        because, short = _because(call)
        for run in call.runs:
            if run["status"] != "working":
                continue
            since = run.get("since")
            tools = ", ".join(cm.tool_label(t) for t in run["tools"])
            out.append(
                {
                    "agent": run["agent"],
                    "state": "thinking",
                    "because": because,
                    "because_short": short,
                    "checked": f"Checked {tools}" if tools else "",
                    "elapsed_s": now - since if is_num(now) and is_num(since) else None,
                    "call_id": call.id,
                }
            )
        ran = {r["agent"] for r in call.runs}
        for entry in call.agents:
            if entry["status"] == "took" and entry["agent"] not in ran:
                out.append(
                    {
                        "agent": entry["agent"],
                        "state": "waiting",
                        "because": because,
                        "because_short": short,
                        "checked": "",
                        "elapsed_s": now - call.session_time
                        if is_num(now) and is_num(call.session_time)
                        else None,
                        "call_id": call.id,
                    }
                )
        for line in call.radio:
            if line["status"] in ("queued", "held") and line["agent"] and line["text"]:
                out.append(
                    {
                        "agent": line["agent"],
                        "state": "queued for air",
                        "because": because,
                        "because_short": short,
                        "checked": "",
                        "elapsed_s": None,
                        "call_id": call.id,
                    }
                )
    return out


def agent_chips(calls: list[cm.Call] | None, status: dict | None, now: Any = None) -> list[dict]:
    """One chip per agent: ``[{agent, text, state: working|idle|off}]``."""
    status = _d(status)
    busy = {w["agent"] for w in working(calls, now)}
    info = {a.get("name"): a for a in status.get("agents") or [] if isinstance(a, dict)}
    mounted = bool(status.get("available"))
    chips = []
    for agent in AGENTS:
        entry = _d(info.get(agent))
        off = not mounted or entry.get("enabled") is False or bool(entry.get("disabled_reason"))
        if agent in busy:
            state = "working"
        elif off and mounted:
            state = "off"
        else:
            state = "idle" if mounted else "off"
        chips.append({"agent": agent, "text": f"{agent_name(agent)} {state}", "state": state})
    return chips


def on_air(calls: list[cm.Call] | None, limit: int = ON_AIR_LIMIT) -> list[dict]:
    """What aired, newest first:
    ``[{agent, name, when, timing, timing_tone, because, text, call_id}]``."""
    lines = []
    for call in calls or []:
        _long, short = _because(call)
        because = f"you asked {short}" if call.event_type == "driver_question" else short
        for entry in call.radio:
            if entry["status"] not in ("on_time", "late") or not entry["text"]:
                continue
            if entry["status"] == "late":
                secs = entry["late_by_s"]
                timing = f"{integer(secs)} s late" if is_num(secs) else "late"
                tone = "warn"
            elif entry["instant"]:
                timing, tone = "instant", "muted"
            else:
                timing, tone = "on time", "good"
            t = entry["air_time"] if is_num(entry["air_time"]) else call.session_time
            lines.append(
                {
                    "agent": entry["agent"],
                    "name": agent_name(entry["agent"]),
                    "when": clock(t),
                    "t": t if is_num(t) else float("-inf"),
                    "timing": timing,
                    "timing_tone": tone,
                    "because": because,
                    "text": entry["text"],
                    "call_id": call.id,
                }
            )
    lines.sort(key=lambda line: line["t"], reverse=True)
    return lines[:limit]


def agents_off_note(status: dict | None) -> str:
    """One line for when no agent can run, else ``""``."""
    status = _d(status)
    if status.get("available"):
        if status.get("enabled") is False:
            return "Agents are muted. Turn them on in Diagnostics → AI controls."
        if status.get("budget_exhausted"):
            return "The AI budget for this session is used up. Instant calls still air."
        return ""
    reason = str(status.get("reason") or "the agent layer is not mounted").rstrip(".")
    return f"Agents off: {reason}. Instant calls and the plan still run."
