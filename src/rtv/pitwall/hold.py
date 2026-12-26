"""Hold rule: a radio call that can wait is said on a straight, not over the brakes.

A real engineer talks on the straights. On the Spa recording more than a third of
the pitwall's calls were spoken while the driver was braking, "Box this lap" among
them. This module decides, for a call at the front of the channel, whether it airs now
or stays held; :class:`~rtv.pitwall.radio.RadioFeed` applies the answer.

**What never waits** (:func:`can_wait`): a critical call (a yellow, a failing engine, a
penalty), a call about a particular car, a call that expires within seconds ("Car
left"), and anything that is only shown. The one critical call that can wait is the
strategist's stop call: it is about the end of the lap, so it has time for the next
straight, and its hold ends well before the pit entry.

**When a held call airs** (:func:`decide`), whichever comes first:

* ``straight``: the driver is flat out in a straight line and the whole call fits
  before the next braking point. A call longer than the lap's longest clear stretch
  takes a stretch about that long. Until a lap has shown where the driver brakes, any
  straight will do.
* ``idle``: the car is in the pit lane or barely moving.
* ``deadline``: waiting longer would make the call useless (the pit entry of its stop
  lap is coming up, or it is about to expire).
* ``max_wait``: it has waited long enough; it airs as soon as the brakes are off.

An agent's ``info`` call that no straight had room for in that time is dropped instead
(``not_needed``): nobody has to act on it, so it is not worth a corner. On the Spa
re-test one waited 70 s to say "Nothing to do".

Without pedal channels, or with a stopped feed, nothing is held. Deterministic: session
clock and measured data only, so a replay holds and releases the same calls.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from rtv.pitwall import decisions
from rtv.pitwall.framework import RadioMessage, RadioPriority
from rtv.racestate.driving import DriverLoad

#: Longest a call is held for a straight (``RTV_PITWALL_HOLD_MAX_S``; 0 = never hold).
DEFAULT_MAX_HOLD_S = 30.0
#: The driver asked and is listening, and a stop call is the race: both wait less.
ANSWER_MAX_HOLD_S = 25.0
STOP_MAX_HOLD_S = 30.0
#: Past the longest hold the call still waits for the brakes to come off, this long.
BRAKES_OFF_GRACE_S = 10.0
#: A call that expires this soon after it was made is about this very moment.
MOMENT_S = 15.0
#: Quiet left between the end of a call and the next braking point.
FIT_MARGIN_S = 0.5
#: A call too long for any straight takes a stretch this close to the longest one.
LONGEST_SHARE = 0.85
#: The end of a stop call to the pit entry: time to act on it.
STOP_LEAD_S = 10.0
#: A reading of the driver further than this from the radio's clock says nothing about now.
MAX_LOAD_AGE_S = 2.0
#: Allowed for the pit entry lying before the line while nobody has been seen using it.
UNKNOWN_ENTRY_S = 10.0

STRAIGHT, IDLE, DEADLINE, MAX_WAIT = "straight", "idle", "deadline", "max_wait"
#: The one reason that is not a release: drop the call.
NOT_NEEDED = "not_needed"

#: ``(start_pct, end_pct) -> seconds`` at the driver's own pace, or ``None``.
SecondsBetween = Callable[[float, float], "float | None"]


@dataclass(frozen=True)
class Decision:
    """Air it (``hold`` false, ``reason`` one of the release reasons, or
    :data:`NOT_NEEDED` = drop it) or hold it
    (``reason`` = what the driver is doing: ``braking``, ``cornering``, ``straight``
    when the straight is too short for the call)."""

    hold: bool
    reason: str | None = None


AIR = Decision(False)


def is_stop_call(message: RadioMessage) -> bool:
    """The strategist's "box now" / "box next lap", read from its structured answer."""
    return message.agent == "strategist" and decisions.action_of(message) == "box_now"


def can_wait(message: RadioMessage) -> bool:
    """Whether the call is worth as much on the next straight as it is now."""
    if not message.speak or message.subject_car_idx is not None:
        return False
    if message.priority is RadioPriority.CRITICAL and not is_stop_call(message):
        return False
    expires = message.expires_at_session_time
    made = message.computed_at_session_time
    if expires is not None:
        return expires - (made if made is not None else message.session_time) > MOMENT_S
    return True


def max_hold_s(message: RadioMessage, limit: float = DEFAULT_MAX_HOLD_S) -> float:
    if is_stop_call(message):
        return min(limit, STOP_MAX_HOLD_S)
    if message.in_reply_to is not None:
        return min(limit, ANSWER_MAX_HOLD_S)
    return limit


def decide(
    message: RadioMessage,
    load: DriverLoad | None,
    now: float,
    *,
    airtime_s: float,
    held_s: float = 0.0,
    limit: float = DEFAULT_MAX_HOLD_S,
    seconds_between: SecondsBetween | None = None,
) -> Decision:
    """Air ``message`` at session time ``now``, or keep holding it?"""
    if load is None or limit <= 0 or not can_wait(message):
        return AIR
    if abs(now - load.session_time) > MAX_LOAD_AGE_S:
        return AIR
    if load.idle:
        return Decision(False, IDLE)
    if load.on_straight and _fits(load, airtime_s):
        return Decision(False, STRAIGHT)
    left = _seconds_to_deadline(message, load, now, seconds_between)
    if left is not None and left <= airtime_s:
        return Decision(False, DEADLINE)
    longest = max_hold_s(message, limit)
    if held_s >= longest and _nice_to_know(message):
        return Decision(False, NOT_NEEDED)
    if held_s >= longest and (not load.braking or held_s >= longest + BRAKES_OFF_GRACE_S):
        return Decision(False, MAX_WAIT)
    return Decision(True, load.doing)


def _nice_to_know(message: RadioMessage) -> bool:
    """An agent's own remark: not an answer, not a read-out of something that happened."""
    return (
        message.priority is RadioPriority.INFO
        and message.source == "model"
        and message.in_reply_to is None
    )


def _fits(load: DriverLoad, airtime_s: float) -> bool:
    if load.clear_s is None:
        return True
    need = airtime_s + FIT_MARGIN_S
    if load.longest_clear_s is not None:
        need = min(need, load.longest_clear_s * LONGEST_SHARE)
    return load.clear_s >= need


def _seconds_to_deadline(
    message: RadioMessage,
    load: DriverLoad,
    now: float,
    seconds_between: SecondsBetween | None,
) -> float | None:
    """Seconds until the call must have been said, or ``None`` with no deadline."""
    limits = []
    if message.expires_at_session_time is not None:
        limits.append(message.expires_at_session_time - now)
    until = message.valid_until_lap
    if until is not None and load.lap is not None and load.lap >= until:
        lead = 0.0
        left = load.lap_left_s
        if message.invalid_if_on_pit_road:  # a stop call: the driver has to act on it
            lead = STOP_LEAD_S
            entry, here = message.invalid_if_lap_dist_past, load.lap_dist_pct
            if entry is not None and here is not None and seconds_between is not None:
                left = seconds_between(here, entry)
            elif left is not None:
                left -= UNKNOWN_ENTRY_S
        # No idea how far away the end of the lap is: don't gamble with it.
        limits.append(left - lead if left is not None else 0.0)
    return min(limits) if limits else None
