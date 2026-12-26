"""What the driver has already been told: one tip per repeated mistake, not a refrain.

The recurrence detector says a mistake keeps happening; it cannot know whether anyone
has told the driver. Routing on the detector's own count got that wrong both ways in the
Phillip Island F4 test: the coach's cooldown swallowed the first call on two of three
patterns, so nobody ever gave a first cue, while the engineer repeated the coach's
"brake earlier" for the same corner twice more, with no stop left to change the car at.

:class:`AdviceLedger` keeps the missing half, from the radio itself. A *pattern* is one
issue at one corner (``recurring_issue``). For each it holds the calls that were made
about it, as the :class:`~rtv.pitwall.framework.RadioMessage` objects, whose ``expired``
and ``superseded`` flags the radio sets: a tip that never aired was never told. The
orchestrator uses it four ways:

* :meth:`stamp` adds ``told_by`` and ``car_fix_at_stop`` to a ``recurring_issue`` or an
  ``offtrack``, which the agents' trigger predicates read. Untold: the coach's cue. Told,
  and still happening: the engineer, once, and only when there is a stop to change the car
  at. Otherwise nobody; the Watch card carries it.
* :meth:`context` shows the coach and the engineer what was told and what was not.
* :meth:`withhold` stops a call that repeats a told tip, or that says there is nothing
  new, before it reaches the channel. The prompts ask for this; this makes sure.
* :meth:`record` notes a call that did go on the channel.

It also remembers, for the whole session and per corner, where the car went off and which
way each of the coach's cues pointed ("brake earlier"). :meth:`context` shows both to the
coach (``offs_by_corner``, ``cues_given``) and its policy (:mod:`rtv.pitwall.cues`) holds
the next cue to them, so new tyres do not make it contradict itself.

A single off is a pattern of its own (issue ``off``): the first at a corner gets a tip,
three get the ``recurring_issue`` call, and the ones between and after are not called.

Tips are remembered for the stint: new tyres are a new start. A pattern that stops for
longer than the detector's window and then comes back is untold again.

Deterministic. Who was told what is read from structured fields only (theme, finding,
corner); the one thing read from the spoken words is a cue's direction.
"""

from __future__ import annotations

import re
import threading
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any

from rtv.pitwall.cues import cue_direction
from rtv.pitwall.framework import RadioMessage
from rtv.racestate.detectors import DEFAULT_CONFIG, corner_label
from rtv.racestate.models import EventType, RaceEvent, RaceState

#: The voices that give advice about a repeated mistake.
ADVISERS = ("coach", "vehicle_engineer")
#: The repeated mistake each structured answer is about.
_THEME_ISSUE = {"braking": "lockup", "throttle": "wheelspin"}
_FINDING_ISSUE = {"brake_lockup": "lockup", "traction": "wheelspin"}
#: The issue name of one trip off the track, as opposed to a repeated ``offtrack``.
OFF = "off"
#: The events the ledger keeps a pattern for.
TRACKED = frozenset({EventType.RECURRING_ISSUE, EventType.OFFTRACK})
#: Runs whose answer may be kept off the air. Never an answer to the driver, and never
#: a call about something that just happened (an off, a warning, a tyre out of band).
_WITHHOLDABLE = frozenset({EventType.RECURRING_ISSUE, EventType.STINT_LAP_MILESTONE})
#: Laps without the mistake after which its return is a new pattern, when the event
#: does not carry the detector's window.
DEFAULT_WINDOW_LAPS = 5
NOTHING_NEW = "nothing new to tell the driver"
NO_CAR_CHANGE = "no car change to offer beyond the coach's tip"


@dataclass
class _Pattern:
    issue: str
    bucket: str
    place: dict[str, Any]
    payload: dict[str, Any]
    last_lap: int | None
    #: ``(message, stint)`` of each call made about it.
    calls: list[tuple[RadioMessage, int]] = field(default_factory=list)
    #: The laps of single offs here, one entry per off (issue :data:`OFF` only).
    offs: list[int] = field(default_factory=list)

    def told(self, stint: int) -> list[RadioMessage]:
        return [
            m for m, when in self.calls if when == stint and not (m.expired or m.superseded)
        ]


def told_by(event: RaceEvent) -> list[str]:
    """Who has already told the driver about this mistake here (empty = nobody)."""
    return list(event.payload.get("told_by") or [])


def _label(place: Mapping[str, Any]) -> str | None:
    """The corner's own label, once the corner map (not a distance bucket) names it."""
    return None if place.get("provisional") else place.get("label")


class AdviceLedger:
    """Which repeated mistakes the driver has been told about, by whom and when."""

    def __init__(self, buckets: int = DEFAULT_CONFIG.corner_buckets) -> None:
        self._buckets = buckets
        self._patterns: list[_Pattern] = []
        #: ``(message, label, corner)`` of each coach's cue with a direction, oldest first.
        self._cues: list[tuple[RadioMessage, str | None, str]] = []
        self._lock = threading.Lock()

    def reset(self) -> None:
        with self._lock:
            self._patterns.clear()
            self._cues.clear()

    # ---- routing -----------------------------------------------------------
    def stamp(self, event: RaceEvent, state: RaceState, setup: Mapping[str, Any]) -> RaceEvent:
        """``event`` with what the ledger knows about its pattern (a copy)."""
        with self._lock:
            pattern = self._note(event)
            if pattern is not None and pattern.issue == OFF and event.lap is not None:
                pattern.offs.append(event.lap)
            told = pattern.told(state.player.stint) if pattern is not None else []
            if pattern is not None and pattern.issue == OFF:
                # Once the repeated offs here have been called, a further one is not news.
                repeated = self._find("offtrack", pattern.bucket, _label(pattern.place))
                told += repeated.told(state.player.stint) if repeated is not None else []
        return event.model_copy(
            update={
                "payload": {
                    **event.payload,
                    "told_by": list(dict.fromkeys(m.agent for m in told)),
                    "car_fix_at_stop": bool(setup.get("setup")) and _stop_to_come(state),
                }
            }
        )

    def _key(self, event: RaceEvent) -> tuple[str, str] | None:
        """``(issue, bucket)`` of a tracked event, or ``None`` when it has no place."""
        payload = event.payload
        if event.event_type is EventType.RECURRING_ISSUE:
            return str(payload.get("issue")), str(payload.get("corner"))
        if event.event_type is EventType.OFFTRACK:
            bucket = corner_label(payload.get("lap_dist_pct"), self._buckets)
            return (OFF, bucket) if bucket is not None else None
        return None

    def _note(self, event: RaceEvent) -> _Pattern | None:
        payload, key = event.payload, self._key(event)
        if key is None:
            return None
        issue, bucket = key
        place = dict(payload.get("place") or {})
        last_lap = payload.get("last_lap", event.lap)
        found = self._find(issue, bucket, _label(place))
        if found is None:
            found = _Pattern(issue, bucket, place, payload, last_lap)
            self._patterns.append(found)
            return found
        first_lap = payload.get("first_lap", event.lap)
        window = payload.get("window_laps") or DEFAULT_WINDOW_LAPS
        if None not in (first_lap, found.last_lap) and first_lap - found.last_lap > window:
            found.calls.clear()  # it had stopped: its return is a new pattern
        found.bucket, found.payload, found.last_lap = bucket, payload, last_lap
        found.place = place or found.place
        return found

    def _find(self, issue: str, bucket: str, label: str | None) -> _Pattern | None:
        """The same issue in the same bucket, or at the same corner across a bucket edge."""
        same = [p for p in self._patterns if p.issue == issue]
        for p in same:
            if label is not None and _label(p.place) == label:
                return p
        return next((p for p in same if p.bucket == bucket), None)

    # ---- what the agents are shown -------------------------------------------
    def context(self, agent: str, event: RaceEvent, state: RaceState) -> RaceEvent:
        """``event`` with the told and untold patterns, for an adviser's run (a copy).

        Only corners the map has named are listed: a distance bucket is not a place an
        agent may say.
        """
        if agent not in ADVISERS:
            return event
        told: list[dict[str, Any]] = []
        untold: list[dict[str, Any]] = []
        with self._lock:
            own = self._pattern_of(event)
            for p in self._patterns:
                corner = p.place.get("name") or _label(p.place)
                if not corner:
                    continue
                calls = p.told(state.player.stint)
                if calls:
                    told.extend(
                        {
                            "corner": corner,
                            "issue": p.issue,
                            "by": m.agent,
                            "lap": m.event_ref.lap,
                        }
                        for m in calls
                    )
                elif p is not own and p.issue != OFF:
                    row = {"corner": corner, "issue": p.issue, "laps": p.payload.get("laps")}
                    untold.append({k: v for k, v in row.items() if v})
            offs, cues = self._history() if agent == "coach" else ([], [])
        rows = {
            "already_told": told,
            "not_told_yet": untold,
            "offs_by_corner": offs,
            "cues_given": cues,
        }
        extra = {k: v for k, v in rows.items() if v}
        if not extra:
            return event
        return event.model_copy(update={"payload": {**event.payload, **extra}})

    def _history(self) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        """Where the car went off and which way each aired cue pointed, by corner."""
        offs = []
        for p in self._patterns:
            corner = p.place.get("name") or _label(p.place)
            if p.offs and corner:
                offs.append({"corner": corner, "label": _label(p.place), "laps": list(p.offs)})
        cues = []
        for m, label, corner in self._cues:
            way = cue_direction(m.spoken_text, (m.data or {}).get("cue"))
            if way is None or m.expired or m.superseded:
                continue
            row = {"corner": corner, "label": label, "lap": m.event_ref.lap}
            cues.append({**row, "cue": way[1], "way": way[0]})
        return offs, cues

    # ---- the channel ---------------------------------------------------------
    def withhold(self, message: RadioMessage, event: RaceEvent, state: RaceState) -> str | None:
        """Why ``message`` must not air, or ``None``."""
        if message.agent not in ADVISERS or message.refused:
            return None
        data = message.data or {}
        if event.event_type is EventType.PIT_ENTRY:
            # A clean bill of health is not worth talking over the stop for.
            quiet = data.get("finding") == "none" and not data.get("setup_note")
            return NOTHING_NEW if quiet else None
        if event.event_type not in _WITHHOLDABLE:
            return None
        if "none" in (data.get("theme"), data.get("finding")):
            return NOTHING_NEW
        recurring = event.event_type is EventType.RECURRING_ISSUE
        if recurring and message.agent == "vehicle_engineer" and not data.get("setup_note"):
            return NO_CAR_CHANGE
        with self._lock:
            for pattern in self._about(message, event):
                for earlier in pattern.told(state.player.stint):
                    # On a recurring_issue the engineer follows the coach's tip with a
                    # change to the car, so only its own earlier call is a repeat.
                    if recurring and message.agent != "coach" and earlier.agent != message.agent:
                        continue
                    who = earlier.agent.replace("_", " ")
                    lap = earlier.event_ref.lap
                    when = f" on lap {lap}" if lap is not None else ""
                    return f"the {who} already gave this tip{when}"
        return None

    def record(self, message: RadioMessage, event: RaceEvent, state: RaceState) -> None:
        """Note a call that went on the channel, against each pattern it is about."""
        if message.agent not in ADVISERS or message.refused:
            return
        if "none" in ((message.data or {}).get("theme"), (message.data or {}).get("finding")):
            return
        with self._lock:
            for pattern in self._about(message, event):
                pattern.calls.append((message, state.player.stint))
            if message.agent == "coach":
                self._note_cue(message, event)

    def _note_cue(self, message: RadioMessage, event: RaceEvent) -> None:
        data = message.data or {}
        if cue_direction(message.spoken_text, data.get("cue")) is None:
            return
        from rtv.coaching.agent.validation import split_corner  # pulls in the store

        label, name = split_corner(data.get("corner") or None)
        if label is not None and not re.fullmatch(r"T\d+", label):
            label, name = None, label  # a name on its own
        if label is None and name is None:
            place = event.payload.get("place") or {}
            label, name = _label(place), place.get("name")
        if label is not None or name is not None:
            self._cues.append((message, label, name or str(label)))

    def _pattern_of(self, event: RaceEvent) -> _Pattern | None:
        key = self._key(event)
        return self._find(*key, _label(event.payload.get("place") or {})) if key else None

    def _about(self, message: RadioMessage, event: RaceEvent) -> Iterable[_Pattern]:
        """The patterns a call is about: its trigger's, else the one its answer names."""
        own = self._pattern_of(event)
        if own is not None:
            return [own]
        data = message.data or {}
        issue = _THEME_ISSUE.get(str(data.get("theme"))) or _FINDING_ISSUE.get(
            str(data.get("finding"))
        )
        corner = str(data.get("corner") or "").casefold()
        if issue is None or not corner:
            return []
        return [p for p in self._patterns if p.issue == issue and _names(corner, p.place)]


def _names(corner: str, place: Mapping[str, Any]) -> bool:
    """Whether an answer's ``corner`` ('Honda corner', 'T2', 'T2 Honda corner') is ``place``."""
    name, label = place.get("name"), _label(place)
    if name and str(name).casefold() in corner:
        return True
    return bool(label) and corner.split()[0].strip(":-,") == str(label).casefold()


def _stop_to_come(state: RaceState) -> bool:
    """The race plan still has a stop in it, so the car can be changed."""
    stops = getattr(state.plan, "stop_count", None) if state.plan is not None else None
    return stops is not None and bool(stops.value)

