"""The one thing to do now. Pure Python, no Qt.

Race and the Cockpit both show this, so they can never disagree. Whether there is
something to do comes from the race state alone (flags, race control, the engine, the race
plan), never from what an agent said, so it also works with the agents off. An agent's call
only lends its words to a stop that is already due.

Order: a car alongside, a red or yellow flag, a stopped engine, a penalty, then the stop.
When a second one is waiting behind the first, ``also`` names it.
"""

from __future__ import annotations

import re
from typing import Any

from .calls import Call, sentence
from .format import is_num, num

SAFETY = "safety"
STOP = "stop"

#: A car stays "alongside" this long after the last word from the sensor. The sensor can
#: switch off without ever saying "clear".
ALONGSIDE_S = 20.0
SIDES = {
    "car_left": "Car left",
    "car_right": "Car right",
    "car_left_right": "Cars both sides",
    "two_cars_left": "Two cars left",
    "two_cars_right": "Two cars right",
}
FLAGS = {
    "red": ("Red flag", "Slow down, the race is stopped"),
    "yellow": ("Yellow flag", "No overtaking until it clears"),
}
#: The driver flags of ``race_control.penalty``, the most serious first.
PENALTIES = {
    "disqualify": ("Disqualified", "Race control has ended your race"),
    "black": ("Black flag", "Come in and serve the penalty"),
    "repair": ("Repair flag", "Come in and have the car repaired"),
    "furled": ("Penalty warning", "Slow down and give the time back"),
}
STALLED = "engine_stalled"

#: Radio entries whose words may be shown: said, or passed the fact check and waiting.
_USABLE = ("on_time", "late", "held", "queued")
_BOX = re.compile(r"^(?:(?:box\W+)*box\s+(?:now|this\s+lap)\b[\s,.:;!-]*)+", re.IGNORECASE)
#: A call's own sentence is used as the line under the headline up to this many words.
_SUB_WORDS = 9


def _d(value: Any) -> dict:
    return value if isinstance(value, dict) else {}


def plan_value(state: dict | None, name: str) -> Any:
    """One number of the race plan, or ``None``."""
    return _d(_d(_d(state).get("plan")).get(name)).get("value")


def finished(state: dict | None) -> bool:
    """The player's race is over."""
    life = _d(_d(state).get("lifecycle"))
    return bool(life.get("player_finished")) or life.get("state") in ("cool_down", "ended")


def laps_to_stop(state: dict | None) -> int | None:
    """Laps until the planned stop (0: this lap, or overdue); ``None`` without one."""
    lap = _d(_d(state).get("player")).get("lap")
    stop_lap = plan_value(state, "next_stop_lap")
    stops = plan_value(state, "stop_count")
    if not is_num(lap) or not is_num(stop_lap) or (is_num(stops) and stops <= 0):
        return None
    return max(int(stop_lap) - int(lap), 0)


def _item(kind: str, head: str, sub: str = "", call: Call | None = None) -> dict:
    return {
        "kind": kind,
        "head": head,
        "sub": sub,
        "note": "",
        "also": "",
        "call_id": call.id if call else None,
        "message_id": call.radio[-1]["message_id"] if call and call.radio else None,
    }


def _latest(calls: list[Call], event_type: str, since: Any = None, **payload: Any) -> Call | None:
    """The newest call of one kind, at or after ``since`` (session time)."""
    for call in reversed(calls):
        t = call.session_time
        if is_num(since) and is_num(t) and t < since - 1:
            return None
        if call.event_type == event_type and all(
            call.payload.get(k) == v for k, v in payload.items()
        ):
            return call
    return None


def _alongside(calls: list[Call], now: Any) -> dict | None:
    if not is_num(now):
        return None
    call = _latest(calls, "car_alongside", now - ALONGSIDE_S)
    head = SIDES.get(str(call.payload.get("side"))) if call else None
    return _item(SAFETY, head, "Leave room", call) if head else None


def stop_words(text: str) -> tuple[str, str]:
    """What a "box this lap" call adds to it: ``("Fuel only, 17.4 litres", "Rejoin ...")``.

    The first is the line under the headline, the second the rest of the call: its warnings.
    ``("", "")`` when the words are not a call to stop this lap.
    """
    found = _BOX.match(text or "")
    if not found:
        return "", ""
    parts = [sentence(p.strip()) for p in re.split(r"(?<=[.!?])\s+", text[found.end() :])]
    parts = [p.rstrip(".") for p in parts if p.strip(".")]
    if parts and len(parts[0].split()) <= _SUB_WORDS:
        return parts[0], ". ".join(parts[1:])
    return "", ". ".join(parts)


def _stop_call(calls: list[Call], lap: int, first: int) -> tuple[Call, dict] | None:
    """The newest call to stop, made between laps ``first`` and ``lap``."""
    for call in reversed(calls):
        if is_num(call.lap) and call.lap < first:
            return None
        for entry in reversed(call.radio):
            if (
                entry["agent"] == "strategist"
                and entry["status"] in _USABLE
                and is_num(call.lap)
                and call.lap <= lap
                and _BOX.match(entry["text"] or "")
            ):
                return call, entry
    return None


def _stop(state: dict, calls: list[Call]) -> dict | None:
    player = _d(state.get("player"))
    fuel = _d(state.get("fuel"))
    lap = player.get("lap")
    if not is_num(lap) or lap < 1:
        return None
    lap = int(lap)
    to_stop = laps_to_stop(state)
    in_pits = bool(player.get("on_pit_road"))
    left = fuel.get("laps_remaining")
    # A stop that is still laps away is due now when the tank will not last this lap.
    due = to_stop is not None and (to_stop == 0 or (is_num(left) and left < 1))
    if not in_pits and not due:
        return None
    out = _item(STOP, "In the pit lane" if in_pits else "Box this lap")
    if to_stop is None:
        return out
    if in_pits and is_num(fuel.get("margin_laps")) and fuel["margin_laps"] >= 0:
        out["sub"] = "Enough fuel to finish"
        return out
    litres = plan_value(state, "fuel_to_add_l")
    out["sub"] = f"Take {num(litres, 1)} litres of fuel" if is_num(litres) else ""
    # The lap counter goes up in the pit lane, so the call is from the lap before.
    found = _stop_call(calls, lap, lap - 1 if in_pits else lap)
    if found is not None:
        call, entry = found
        sub, note = stop_words(entry["text"])
        out.update(
            sub=sub or out["sub"], note=note, call_id=call.id, message_id=entry["message_id"]
        )
    return out


def instruction(
    state: dict | None, calls: list[Call] | None = None, now: Any = None
) -> dict | None:
    """What to do now, or ``None`` for "Nothing to do".

    ``{kind, head, sub, note, also, call_id, message_id}``. ``kind`` is ``safety`` or
    ``stop``; ``head`` is two or three words; ``sub`` one short line; ``note`` the warnings of
    the call it came from ("Rejoin traffic unknown"); ``also`` the headline of the next thing
    to do. ``now`` is the session time, the state's own by default.
    """
    state = _d(state)
    calls = calls or []
    now = now if is_num(now) else state.get("session_time")
    player = _d(state.get("player"))
    if not player or state.get("stale") or finished(state):
        return None
    flags = _d(state.get("flags"))
    found = [_alongside(calls, now)]
    phase = flags.get("phase")
    if phase in FLAGS:
        since = flags.get("since_session_time")
        found.append(_item(SAFETY, *FLAGS[phase], _latest(calls, "flag_change", since, to=phase)))
    racing = is_num(player.get("lap")) and player["lap"] >= 1
    if racing and STALLED in (_d(state.get("car_health")).get("engine_warnings") or []):
        call = _latest(calls, "car_health_warning", now - 60 if is_num(now) else None)
        found.append(_item(SAFETY, "Engine stopped", "Restart it", call))
    control = _d(state.get("race_control"))
    shown = control.get("penalty") or []
    flag = next((f for f in PENALTIES if f in shown), None)
    if flag:
        call = _latest(calls, "penalty", control.get("penalty_since"), flag=flag)
        found.append(_item(SAFETY, *PENALTIES[flag], call))
    found.append(_stop(state, calls))
    found = [f for f in found if f]
    if not found:
        return None
    if len(found) > 1:
        found[0]["also"] = found[1]["head"]
    return found[0]
