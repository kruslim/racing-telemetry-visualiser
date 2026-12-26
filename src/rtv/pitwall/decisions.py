"""Decision groups: the subjects of different agents that are one decision.

Supersede in :class:`~rtv.pitwall.radio.RadioFeed` used to be per agent and
subject, so the vehicle engineer could say "box for damage" while the strategist
said "stay out", and the driver heard both. Some calls from different agents are
answers to the same question; this module says which, in a fixed table, so the
radio can keep one standing answer per decision.

* :data:`DECISION_GROUPS` maps a group to the ``(agent, subject)`` pairs in it.
  Today that is one decision, ``pit_stop``: when the car stops. The strategist's
  every call is about it (subject ``pit_stop``), and the engineer joins it only
  when it asks for a stop now (``damage_stop`` or ``tyre_stop``, set from its
  structured ``pit_request``, never from its words), and race control (stage 09)
  only when a penalty has to be served in the pit lane (``penalty_stop``).
* :func:`action_of` reads what a call *does* about the decision from its
  structured answer: ``box_now``, ``stop_later`` or ``stay_out`` (``None`` for
  ``hold``, refusals and anything that does not take a side).
* :func:`opposed` says whether two actions contradict each other.

Considered and left out: the coach's ``coaching`` and the engineer's ``grip``
both answer a recurring lockup, but from different sides (the driver's technique,
the car's balance). They complement each other rather than decide the same thing,
and dropping one for the other would lose information, so they stay separate.

* :func:`repeats` says whether a strategist's call only repeats the stop plan the driver
  has already heard. On the Spa re-test "stop lap 13, fuel only" was said three times in
  laps 2 to 4, and "box this lap" twice on one lap.

Deterministic and model-free, like the rest of the radio's rules. The radio
applies them (see :meth:`RadioFeed.publish`).
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

#: group -> the (agent, subject) pairs that answer it.
DECISION_GROUPS: dict[str, frozenset[tuple[str, str]]] = {
    "pit_stop": frozenset(
        {
            ("strategist", "pit_stop"),
            ("vehicle_engineer", "damage_stop"),
            ("vehicle_engineer", "tyre_stop"),
            # Stage 09: a penalty served in the pit lane is a stop too.
            ("race_control", "penalty_stop"),
        }
    ),
}

#: Two opposite calls in one group at most this many session seconds apart are a
#: contradiction: the lower-priority one is dropped. Further apart, the newer one
#: is a revision and airs.
CONFLICT_WINDOW_S = 60.0

#: The strategist's recommendation -> what it does about the stop.
_STRATEGIST_ACTIONS: dict[str, str] = {
    "box_now": "box_now",
    "box_next_lap": "box_now",
    "pit_under_yellow": "box_now",
    "plan_stop": "stop_later",
    "extend": "stay_out",
    "stay_out": "stay_out",
}

#: Pairs of actions that cannot both stand.
_OPPOSED: frozenset[frozenset[str]] = frozenset(
    {
        frozenset({"box_now", "stay_out"}),
        frozenset({"box_now", "stop_later"}),
    }
)

_BY_PAIR: dict[tuple[str, str], str] = {
    pair: group for group, pairs in DECISION_GROUPS.items() for pair in pairs
}


def group_of(message: Any) -> str | None:
    """The decision group of a radio message, or ``None`` for a stand-alone call."""
    return _BY_PAIR.get((getattr(message, "agent", ""), getattr(message, "subject", "")))


def action_of(message: Any) -> str | None:
    """What a call in a group does about its decision, from its structured answer.

    ``None`` for a call outside any group, a refusal, and a call that takes no side
    (the strategist's ``hold``).
    """
    if group_of(message) is None or getattr(message, "refused", False):
        return None
    if message.agent == "strategist":
        return _STRATEGIST_ACTIONS.get(str((message.data or {}).get("recommendation")))
    if message.agent in ("vehicle_engineer", "race_control"):
        # The engineer and race control are in the group only when they asked for
        # a stop now (damage, a failing tyre, a penalty to serve).
        return "box_now"
    return None


#: A box call with this much more or less fuel (litres) than the last one is news.
FUEL_CHANGE_L = 1.0


def stop_stance(message: Any) -> tuple[str, int | None] | None:
    """``(recommendation, stop lap)`` of a strategist's call, or ``None`` without a side.

    Read from the structured answer. An answer to the driver has one too: it told them.
    """
    if getattr(message, "agent", "") != "strategist" or getattr(message, "refused", False):
        return None
    data = message.data or {}
    rec = str(data.get("recommendation"))
    if rec not in _STRATEGIST_ACTIONS:
        return None
    lap = message.valid_until_lap
    if rec in ("plan_stop", "extend") and data.get("target_lap") is not None:
        lap = data["target_lap"]
    return rec, int(lap) if isinstance(lap, int | float) else None


def repeats(message: Any, aired: Iterable[Any]) -> str | None:
    """Why ``message`` tells the driver nothing new about the stop, or ``None``.

    ``aired`` is what has been on the radio, oldest first: only the newest call that took
    a side counts, so a plan that changed and changed back is said again. An answer to
    the driver is never a repeat (they asked), and neither is a call with no stop lap to
    compare where one is expected.
    """
    stance = stop_stance(message)
    if stance is None or message.in_reply_to is not None:
        return None
    for earlier in reversed(list(aired)):
        standing = stop_stance(earlier)
        if standing is None:
            continue
        if standing != stance or earlier.session_time > message.session_time + 60.0:
            return None  # another plan, or another session's clock
        if action_of(message) == "box_now":
            now, then = ((m.data or {}).get("fuel_to_add_l") for m in (message, earlier))
            if None not in (now, then) and abs(now - then) > FUEL_CHANGE_L:
                return None
        lap = earlier.event_ref.lap
        return "the driver already has this call" + (f", from lap {lap}" if lap else "")
    return None


def opposed(a: str | None, b: str | None) -> bool:
    """True when two actions on one decision contradict each other."""
    return a is not None and b is not None and frozenset({a, b}) in _OPPOSED
