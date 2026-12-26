"""What a coach's cue tells the driver to do, and whether the race so far allows it.

The fact check proves that each figure in a call is real. It judges every call alone, so
on the Spa re-test the coach could tell a driver who had just gone off at Speaker's Corner
three laps in a row to "carry more speed in and trust the grip", two laps after "brake
earlier" and six before "brake earlier" again: every number was right, the advice was not.

:func:`cue_policy` is the coach's deterministic decision check (the ``policy`` of its
:class:`~rtv.pitwall.framework.AgentSpec`: one repair turn, then the call is withheld):

* **Never faster where the car just went off.** "Brake later", "carry more speed" or
  "full throttle sooner" is refused at a corner with an off in the last few laps.
* **No unexplained change of mind.** A cue opposite to the last one given at that corner
  needs a reason newer than it: a brake-point finding from a later lap, an off there
  since (for "slower"), or a repeated lock-up as the trigger.
* **Count what happened here.** "Three offs" in a call about one corner means three offs
  at that corner, not three around the lap.
* **Not the coach's call.** Boxing and fuel are the strategist's.

The earlier cues and the offs come from the :class:`~rtv.pitwall.advice.AdviceLedger`,
which puts them in the event the coach is shown (``cues_given``, ``offs_by_corner``), so
the model sees what it is held to. Only the direction is read from the words, with the
same brake-clause reading as the prose check.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from typing import Any

from rtv.racestate.models import RaceEvent

FASTER, SLOWER = "faster", "slower"
#: An off this many laps ago or fewer still rules out "faster" at its corner.
RECENT_OFF_LAPS = 5

_CLAUSE_RE = re.compile(r"[,;.!?]|\s[-–—]\s|\b(?:and|but|then|while|so)\b", re.IGNORECASE)
_NEGATED_RE = re.compile(r"\b(?:don['’]?t|do not|never|not|no|without)\b", re.IGNORECASE)
_LESS_SPEED_RE = re.compile(
    r"\b(?:carry(?:ing)?\s+(?:\w+\s+){0,2}(?:less|too much)\s+(?:\w+\s+){0,2}speed"
    r"|less\s+(?:entry\s+)?speed|slow(?:er)?\s+(?:it\s+)?(?:down|in|into|on entry))\b",
    re.IGNORECASE,
)
_MORE_SPEED_RE = re.compile(
    r"\b(?:carry(?:ing)?\s+(?:\w+['’]?\w*\s+){0,4}speed|more\s+(?:\w+\s+){0,2}speed"
    r"|trust\s+(?:the|your)\s+(?:grip|car|front|fronts|tyres)|faster\s+(?:in|into|entry))\b",
    re.IGNORECASE,
)
_SOONER = r"(?:sooner|earlier|quicker)"
_THROTTLE = r"(?:throttle|power|gas)"
_THROTTLE_SOONER_RE = re.compile(
    rf"\b{_THROTTLE}\b.*\b{_SOONER}\b|\b{_SOONER}\b.*\b{_THROTTLE}\b", re.IGNORECASE
)
#: "Settle it earlier before the throttle", "ease off the throttle sooner": not a push.
_THROTTLE_WAIT_RE = re.compile(r"\b(?:before|until|off|lift|ease)\b", re.IGNORECASE)
_STOP_CALL_RE = re.compile(
    r"\b(?:box|pitting|pit\s+(?:this|next|now|in|for|stop)"
    r"|fuel(?:['’]s|\s+is)?\s+(?:critical|short|low))\b",
    re.IGNORECASE,
)
_COUNTS = {
    "two": 2, "second": 2, "three": 3, "third": 3, "four": 4, "fourth": 4, "five": 5,
    "fifth": 5, "six": 6, "sixth": 6, "seven": 7, "seventh": 7, "eight": 8, "eighth": 8,
}  # fmt: skip
_OFF_COUNT_RE = re.compile(
    rf"\b(?P<n>\d+|{'|'.join(_COUNTS)})(?:st|nd|rd|th)?\s+"
    r"(?:straight\s+|separate\s+)?(?:offs?|off-tracks?|excursions?)\b",
    re.IGNORECASE,
)
_LABEL_RE = re.compile(r"^T\d+$", re.IGNORECASE)


def direction(text: str | None) -> tuple[str, str] | None:
    """``(side, words)`` of an entry cue: ``("slower", "brake earlier")``, or ``None``.

    The first clause that says something about how fast to arrive decides. A negated clause
    ("don't carry it so deep") and anything about the throttle say nothing here.
    """
    from rtv.coaching.agent.prose import brake_instruction  # pulls in the store

    for clause in _CLAUSE_RE.split(text or ""):
        if not clause.strip() or _NEGATED_RE.search(clause):
            continue
        brake = brake_instruction(clause)
        if brake is not None:
            return (SLOWER if brake == "earlier" else FASTER), f"brake {brake}"
        if _LESS_SPEED_RE.search(clause):
            return SLOWER, "carry less speed in"
        if _MORE_SPEED_RE.search(clause):
            return FASTER, "carry more speed in"
    return None


def throttle_sooner(text: str | None) -> bool:
    """Whether a cue asks for the throttle sooner ("get back to full throttle earlier")."""
    return any(
        _THROTTLE_SOONER_RE.search(clause)
        and not (_NEGATED_RE.search(clause) or _THROTTLE_WAIT_RE.search(clause))
        for clause in _CLAUSE_RE.split(text or "")
    )


def cue_direction(spoken: str | None, cue: str | None) -> tuple[str, str] | None:
    """The direction of a coach's call: what the driver hears, else its ``cue`` field."""
    return direction(spoken) or direction(cue)


def corner_keys(corner: Any = None, place: Mapping[str, Any] | None = None) -> frozenset[str]:
    """Every way ``corner`` ("T7 Campus") and ``place`` name one corner, for comparing two.

    A provisional place is a distance bucket, not a corner, so it adds nothing.
    """
    keys: set[str] = set()
    words = str(corner or "").replace("—", " ").split()
    if words:
        head = words[0].strip(":-,")
        if _LABEL_RE.match(head):
            keys.add(head.casefold())
            words = words[1:]
        if words:
            keys.add(" ".join(words).strip(" :-,").casefold())
    if place and not place.get("provisional"):
        keys |= {str(place[k]).casefold() for k in ("label", "name") if place.get(k)}
    keys.discard("")
    return frozenset(keys)


def _rows_at(rows: Any, keys: frozenset[str]) -> Iterable[Mapping[str, Any]]:
    for row in rows or ():
        if keys & corner_keys(row.get("corner"), {"label": row.get("label")}):
            yield row


def _event_place(event: RaceEvent) -> Mapping[str, Any] | None:
    place = (event.payload or {}).get("place")
    return place if isinstance(place, Mapping) else None


def cue_policy(output: Any, state: Any, event: RaceEvent, *, facts: Any = None) -> str | None:
    """Why the coach may not say this, or ``None`` (see the module docstring)."""
    spoken = getattr(output, "spoken_text", "") or ""
    cue = getattr(output, "cue", "") or ""
    if _STOP_CALL_RE.search(f"{spoken}. {cue}"):
        return "boxing and fuel are the strategist's calls, not the coach's: leave them out"
    payload = event.payload or {}
    cited = getattr(output, "corner", None)
    keys = corner_keys(cited)
    if not keys:
        keys = corner_keys(None, _event_place(event))
    if not keys:
        return None
    where = cited or (_event_place(event) or {}).get("name") or "this corner"
    offs = [lap for row in _rows_at(payload.get("offs_by_corner"), keys) for lap in row["laps"]]

    if "offs_by_corner" in payload:
        for text in (spoken, cue):
            for m in _OFF_COUNT_RE.finditer(text):
                raw = m.group("n").lower()
                said = _COUNTS.get(raw) or int(raw)
                if said > len(offs):
                    return (
                        f"it says {m.group(0)!r} about {where}, but the car has gone off "
                        f"there {len(offs)} time(s); the others were at other corners"
                    )

    way = cue_direction(spoken, cue)
    side, words = way or (None, "")
    lap = event.lap
    recent = [n for n in offs if lap is None or lap - n < RECENT_OFF_LAPS]
    if side != FASTER and (throttle_sooner(spoken) or throttle_sooner(cue)):
        pushes, words_pushed = True, "get on the throttle sooner"
    else:
        pushes, words_pushed = side == FASTER, words
    if pushes and recent:
        laps = ", ".join(str(n) for n in dict.fromkeys(recent))
        return (
            f"it tells the driver to {words_pushed} at {where}, where the car went off on lap "
            f"{laps}: say how to keep it on the track there, not how to go faster"
        )
    if side is None:
        return None
    earlier = next(reversed(list(_rows_at(payload.get("cues_given"), keys))), None)
    if earlier is None or earlier.get("way") == side:
        return None
    since = earlier.get("lap")
    if side == SLOWER and (
        any(since is None or n >= since for n in offs) or payload.get("issue") == "lockup"
    ):
        return None
    if _finding_backs(side, keys, since, facts):
        return None
    return (
        f"the driver was told to {earlier.get('cue')} at {where} on lap {since}, and nothing "
        f"measured since says to {words} instead: keep to the earlier advice or give a cue "
        "that does not reverse it"
    )


def _finding_backs(side: str, keys: frozenset[str], since: int | None, facts: Any) -> bool:
    """A brake-point finding at this corner, from a lap after ``since``, asks for ``side``."""
    from rtv.coaching.agent.prose import corner_facts

    for label, corner in (getattr(facts, "corners", None) or {}).items():
        names = corner_keys(None, {"label": label, "name": facts.places.get(label)})
        lap = corner.get("lap")
        if not keys & names or lap is None or (since is not None and lap <= since):
            continue
        gap = corner_facts(corner).brake_gap  # + = braked later than the reference
        if gap is not None and (gap > 0) == (side == SLOWER):
            return True
    return False

