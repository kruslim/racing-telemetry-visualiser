"""What to call a corner in front of a driver.

RTV's ``T`` labels count the corners Layer 1 detected on the lap, so they are not the circuit's
turn numbers: at Phillip Island an F4 shows five corners, and RTV's ``T4`` is officially Turn 9
while the real Turn 4 is Honda corner. A driver who hears "T4" looks at the wrong corner. So a
corner is called, in this order:

1. by its own name, where the venue reference maps one ("Honda corner");
2. by the nearest named corner next to it ("the corner after Honda corner"), kept as ``near``
   (``"after Honda corner"``);
3. by its label, when there is no named corner near enough (Fuji, Hungaroring, Okayama).

The label stays the key everything matches on. An event can also happen away from every
detected corner (an off 450 m before Spa's Chicane, past Blanchimont, which a GT3 takes too fast
to be detected as a corner): :func:`off_map_place` says where that is instead of pinning it on
the next corner along.

For a corner, ``near`` is only given when it can mean one detected
corner: the named corner must be within :data:`NEAR_MAX_M` along the lap, with no other
detected corner in between.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

#: Furthest (m along the lap) a named corner may be and still place its neighbour. Phillip
#: Island's Southern Loop apex is 320 m after Doohan Corner; much further, other corners the
#: detector did not see are likely to lie between.
NEAR_MAX_M = 400.0
#: How far (m) from its apex an event still belongs to a detected corner: the braking zone
#: before it, the exit after it. In the Spa GT3 and Phillip Island F4 races every lock-up,
#: wheelspin and off that belonged to a corner was within 190 m; the ones that did not were
#: 440 m or more away.
CORNER_REACH_M = 300.0
#: How far (m) past either end of a named corner an event still belongs to that corner.
STRETCH_SLACK_M = 100.0


def _ahead(a: float, b: float) -> float:
    """How far forward along the lap ``b`` is from ``a`` (lap fractions)."""
    return (b - a) % 1.0


def near_phrase(
    apex_pct: float,
    other_apexes: Sequence[float],
    mapped: Sequence[dict[str, Any]],
    lap_length_m: float,
) -> str | None:
    """``"after Doohan Corner"`` / ``"before MG Corner"`` for an unnamed apex, or ``None``.

    ``mapped`` is :func:`rtv.tracks.session.corner_map`: the venue's named stretches on this
    lap. The closer of the two neighbours wins.
    """
    if lap_length_m <= 0:
        return None
    best: tuple[float, str] | None = None
    for m in mapped:
        if m.get("kind") != "corner":
            continue
        middle = float(m["mid_pct"])
        for word, gap, reach in (
            ("after", _ahead(m["end_pct"], apex_pct), _ahead(middle, apex_pct)),
            ("before", _ahead(apex_pct, m["start_pct"]), _ahead(apex_pct, middle)),
        ):
            if gap * lap_length_m > NEAR_MAX_M or (best is not None and gap >= best[0]):
                continue
            if word == "after":
                between = any(0 < _ahead(o, apex_pct) < gap for o in other_apexes)
            else:
                between = any(0 < _ahead(apex_pct, o) < gap for o in other_apexes)
            if not between and reach < 0.5:
                best = (gap, f"{word} {m['name']}")
    return best[1] if best else None


def off_map_place(
    pct: float,
    apex_gap_m: float,
    mapped: Sequence[dict[str, Any]],
    detected_names: set[str],
    lap_length_m: float,
) -> dict[str, Any] | None:
    """Where ``pct`` is when it is not at a detected corner; ``None`` when it is at one.

    ``apex_gap_m`` is the distance to the nearest detected apex. ``{"name": "Blanchimont"}``
    inside (or just past) a named stretch no apex was detected in, ``{"near": "after MG
    Corner"}`` on the way between two, ``{}`` when the venue has no names to say it with.
    """
    if lap_length_m <= 0:
        return None
    outside: list[tuple[float, str, dict[str, Any]]] = []
    for m in mapped:
        start, end = float(m["start_pct"]), float(m["end_pct"])
        if _ahead(start, pct) <= _ahead(start, end):
            # Inside a named stretch: a detected corner's own, or one of its own.
            return None if m["name"] in detected_names else {"name": m["name"]}
        if m.get("kind") == "corner":
            outside.append((_ahead(end, pct) * lap_length_m, "after", m))
            outside.append((_ahead(pct, start) * lap_length_m, "before", m))
    if apex_gap_m <= CORNER_REACH_M:
        return None
    if not outside:
        return {}
    gap, side, m = min(outside, key=lambda o: o[0])
    if gap <= STRETCH_SLACK_M and m["name"] not in detected_names:
        return {"name": m["name"]}
    return {"near": f"{side} {m['name']}"}


def corner_title(label: str, name: str | None = None, near: str | None = None) -> str:
    """A heading: ``Honda corner``, ``After Honda corner``, ``T4``."""
    if name:
        return name
    return near[:1].upper() + near[1:] if near else label


def corner_words(label: str, name: str | None = None, near: str | None = None) -> str:
    """Inside a sentence: ``Honda corner``, ``the corner after Honda corner``, ``T4``."""
    if name:
        return name
    return f"the corner {near}" if near else label
