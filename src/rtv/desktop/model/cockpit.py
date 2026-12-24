"""The Cockpit: one thing in big text, to read at a glance while driving. Pure, no Qt.

Two states. With something to do (:func:`rtv.desktop.model.now.instruction`) the screen is
that instruction. Otherwise it is the last lap and how far off your best it was. Under it are
at most three facts that help with that state.

Only what the race state holds is shown. A recording has no other cars in it, so there the
gaps are left out instead of shown empty.
"""

from __future__ import annotations

import math
from typing import Any

from . import now as todo
from .calls import Call
from .format import clock, integer, is_num, num

#: A car this close behind (s) can attack, so its gap is a problem.
THREAT_S = 1.0
#: iRacing's own time for the last lap may differ from the engine's by this much (s). Further
#: apart and it is still the lap before: it arrives about two seconds after the line.
SAME_LAP_S = 0.1
#: A call is on the radio for its words times this (s), at least ``MIN_AIR_S``; the server's
#: own rule (``rtv.pitwall.radio.airtime_s``).
SECONDS_PER_WORD = 0.4
MIN_AIR_S = 0.6


def _d(value: Any) -> dict:
    return value if isinstance(value, dict) else {}


def short_time(seconds: float) -> str:
    """A lap time to the tenth: ``2:21.0``."""
    tenths = int(seconds * 10 + 0.5)
    minutes, rest = divmod(tenths, 600)
    return f"{minutes}:{rest // 10:02d}.{rest % 10}" if minutes else f"{rest // 10}.{rest % 10}"


def _laps(n: int) -> str:
    return "1 lap" if n == 1 else f"{n} laps"


# --- laps -----------------------------------------------------------------------------


def _records(state: dict) -> list[dict]:
    return [r for r in state.get("laps") or [] if is_num(_d(r).get("lap"))]


def _timed(state: dict) -> dict[int, float]:
    """Lap times you can compare: not lap 1 (from the grid) and not a lap through the pits."""
    return {
        r["lap"]: r["lap_time"]
        for r in _records(state)
        if r["lap"] >= 2 and not r.get("pit") and is_num(r.get("lap_time"))
    }


def last_lap(state: dict | None) -> tuple[float, str] | None:
    """The last finished lap: ``(seconds, "0.4 off your best")``, or ``None`` before one."""
    state = _d(state)
    records = _records(state)
    done = records[-1] if records else {}
    if not is_num(done.get("lap")) or done["lap"] < 1:
        return None
    lap = done["lap"]
    own = _d(state.get("player")).get("last_lap_time")
    own = own if is_num(own) and own > 0 else None
    if lap == 1:
        # The engine times lap 1 from the line, iRacing from the start: only its own will do.
        return (own, "Your first lap") if own else None
    time = done.get("lap_time")
    if not is_num(time):
        return None
    if own is not None and abs(own - time) < SAME_LAP_S:
        time = own
    if done.get("pit"):
        return time, "With the pit stop"
    others = [t for n, t in _timed(state).items() if n != lap]
    if not others:
        return time, "Your first lap at full speed"
    behind = time - min(others)
    if behind <= 0:
        return time, "Your best lap"
    text = num(behind, 1)
    return time, "Level with your best" if text == "0.0" else f"{text} off your best"


# --- facts ----------------------------------------------------------------------------


def _fact(label: str, value: str, problem: bool = False) -> dict:
    return {"label": label, "value": value, "problem": problem}


def _fuel(state: dict) -> dict | None:
    fuel = _d(state.get("fuel"))
    left = fuel.get("laps_remaining")
    if not is_num(left):
        return None
    margin = fuel.get("margin_laps")
    short = is_num(margin) and margin < 0
    planned = todo.laps_to_stop(state) is not None
    return _fact("Fuel left", f"{num(left, 1)} laps", short and (left < 1 or not planned))


def _to_go(state: dict) -> dict | None:
    session = _d(state.get("session"))
    laps = _d(state.get("fuel")).get("laps_to_finish")
    if not is_num(laps):
        laps = session.get("laps_remaining")
    if is_num(laps):
        # Counts the lap you are on; a hair over a whole lap is rounding, not another lap.
        return _fact("To go", _laps(max(math.ceil(laps - 0.01), 1)))
    left = session.get("time_remaining")
    return _fact("To go", clock(left)) if is_num(left) and left >= 0 else None


def _position(state: dict) -> dict | None:
    position = _d(state.get("player")).get("position")
    return _fact("Position", f"P{integer(position)}") if is_num(position) and position > 0 else None


def _stop_in(state: dict) -> dict | None:
    laps = todo.laps_to_stop(state)
    return _fact("Stop in", _laps(laps)) if laps else None


def _gap(seconds: float) -> str:
    return f"{num(seconds, 0 if seconds >= 10 else 1)} s"


def cars(state: dict | None) -> list[dict]:
    """The gaps ahead and behind, or ``[]`` when the session has no other cars or no gaps."""
    state = _d(state)
    if _d(state.get("lifecycle")).get("session_type") not in (None, "race"):
        return []  # outside a race the running order says nothing about who is near
    order = [_d(c) for c in _d(state.get("standings")).get("cars") or []]
    at = next((i for i, c in enumerate(order) if c.get("is_player")), None)
    if at is None or len(order) < 2:
        return []
    ahead, behind = order[at].get("gap_ahead"), order[at].get("gap_behind")
    out = []
    if at == 0:
        out.append(_fact("Car ahead", "None"))
    elif is_num(ahead):
        out.append(_fact("Car ahead", _gap(ahead)))
    if at == len(order) - 1:
        out.append(_fact("Car behind", "None"))
    elif is_num(behind):
        out.append(_fact("Car behind", _gap(behind), behind < THREAT_S))
    known = is_num(ahead) or is_num(behind)
    return out if known else []


# --- the screen -----------------------------------------------------------------------


def radio_state(item: dict, calls: list[Call] | None, now: Any) -> str:
    """Where the instruction's radio call is, while that matters: waiting, or being said."""
    entry = next(
        (
            r
            for c in reversed(calls or [])
            if c.id == item["call_id"]
            for r in c.radio
            if r["message_id"] == item["message_id"]
        ),
        None,
    )
    if entry is None:
        return ""
    if entry["status"] == "held":
        return "Radio is waiting for the straight"
    aired = entry.get("air_time")
    if entry["status"] in ("on_time", "late") and is_num(aired) and is_num(now):
        lasts = max(MIN_AIR_S, len((entry["text"] or "").split()) * SECONDS_PER_WORD)
        if aired <= now < aired + lasts:
            return "On the radio now"
    return ""


def _view(tone: str, head: str, sub: str, line: str = "", facts: tuple | list = ()) -> dict:
    return {
        #: act (an instruction, on blue) | plain | old (no data is arriving)
        "tone": tone,
        "head": head,
        "sub": sub,
        "line": line,
        "facts": [f for f in facts if f][:3],
    }


def view(state: dict | None, calls: list[Call] | None = None, now: Any = None) -> dict:
    """The whole screen: ``{tone, head, sub, line, facts: [{label, value, problem}]}``."""
    state = _d(state)
    now = now if is_num(now) else state.get("session_time")
    player = _d(state.get("player"))
    if not _d(state.get("capabilities")).get("session"):
        return _view("plain", "No race yet", "Start a replay or live capture on the Race screen")

    if todo.finished(state):
        position = _position(state)
        times = _timed(state).values()
        incidents = player.get("incidents")
        return _view(
            "plain",
            f"Finished {position['value']}" if position else "Finished",
            "See where the time went in After the race",
            facts=[
                _fact("Best lap", short_time(min(times))) if times else None,
                _fact("Incident points", integer(incidents)) if is_num(incidents) else None,
            ],
        )

    usual = [_fuel(state), _stop_in(state) or _to_go(state), _position(state)]
    if state.get("stale"):
        return _view("old", "No signal", "These are the last numbers that came in", facts=usual)

    item = todo.instruction(state, calls, now)
    if item is not None:
        line = f"Also: {item['also']}" if item["also"] else ""
        return _view(
            "act",
            item["head"],
            item["sub"],
            line or radio_state(item, calls, now) or item["note"],
            [_fuel(state), _to_go(state), _position(state)],
        )

    others = cars(state)
    if others:
        fuel = _fuel(state)
        third = fuel if fuel and fuel["problem"] else _stop_in(state) or _to_go(state)
        usual = [*others, third]
    lap = player.get("lap")
    last = last_lap(state)
    if last is not None:
        return _view("plain", short_time(last[0]), last[1], facts=usual)
    if is_num(lap) and lap >= 1:
        return _view("plain", f"Lap {integer(lap)}", "No lap time yet", facts=usual)
    # Before the start the session clock counts something else down, so no "To go" yet.
    return _view(
        "plain",
        "Not started",
        "Your lap times will show here",
        facts=[_fuel(state), _stop_in(state), _position(state)],
    )
