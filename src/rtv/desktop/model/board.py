"""The top of the Race screen: one instruction, its radio status, and the facts beside it.

Pure Python, no Qt. :func:`board` shows exactly one thing, in this order: a safety or stop
instruction (:mod:`rtv.desktop.model.now`, the rule the Cockpit shares), then a driving call
for the next time through a corner, then "Nothing to do", which is a normal state and says
what the plan is. The words of a driving headline are taken from the call itself, so the
screen never gives advice nobody gave.

:func:`radio_line` is the line under it: waiting for the straight, on the radio now, said
at, said late. :func:`facts` and :func:`cars` are the numbers on the right; what is not
known is said, never shown as zero.
"""

from __future__ import annotations

import math
import re
from typing import Any

from . import sheet as sm
from .calls import BLOCK_REASONS, Call, sentence
from .format import integer, is_num, num
from .now import finished, instruction, laps_to_stop, plan_value

#: The radio speaks about this many words a second (``pitwall/radio.py``).
WORDS_PER_S = 2.5
#: An answer to the driver's question stays on the board this long (s).
ANSWER_S = 60.0
#: A car behind this close can attack (s).
ATTACK_S = 1.0
#: Fuel samples below this: the plan is "still settling".
SETTLED_SAMPLES = 3
#: "The stop is in 3 laps" from this many laps before it.
STOP_SOON_LAPS = 4

HELD_WORDS = {
    "braking": "You are braking.",
    "cornering": "You are in a corner.",
    "straight": "This one is too short.",
}
#: Voices whose calls about a corner are instructions for the driver.
DRIVING_VOICES = ("coach", "vehicle_engineer", "race_control")
WENT_WRONG = {"offtrack": "ran wide", "lockup": "locked up", "wheelspin": "spun the wheels"}
ORDINALS = ("", "First", "Second", "Third", "Fourth", "Fifth", "Sixth", "Seventh", "Eighth")
HEARD = ("on_time", "late")
QUIET_RADIO = "Radio quiet, nothing waiting to be said"

_NOT = re.compile(r"\b(?:don.?t|do not|not|never|no need to|stop)\s+(?:\w+\s+)?$", re.IGNORECASE)
#: What a driving call asks for -> how the headline says it.
_CUES = (
    (re.compile(r"\bbrak(?:e|ing) (?:(?:a )?(?:touch|bit|little|fraction|tad|much|lot) )?"
                r"(?:earlier|sooner)\b", re.IGNORECASE), "brake earlier"),
    (re.compile(r"\bbrak(?:e|ing) (?:(?:a )?(?:touch|bit|little|fraction|tad|much|lot) )?later\b",
                re.IGNORECASE), "brake later"),
    (re.compile(r"\b(?:full )?throttle (?:\w+ )?(?:sooner|earlier)\b", re.IGNORECASE),
     "throttle sooner"),
    (re.compile(r"\bcarry (?:more |the |that )*speed\b", re.IGNORECASE), "carry more speed"),
    (re.compile(r"\bkeep it (?:on the (?:road|track)|clean)\b", re.IGNORECASE),
     "keep it on the track"),
)


def _d(value: Any) -> dict:
    return value if isinstance(value, dict) else {}


def _laps(n: Any) -> str:
    return f"{integer(n)} lap{'' if integer(n) == '1' else 's'}"


# --- the radio status -----------------------------------------------------------------


def lap_start(state: dict | None) -> tuple[int, float] | None:
    """``(lap, session time)`` at which the lap being driven started."""
    laps = _d(state).get("laps") or []
    last = _d(laps[-1]) if laps else {}
    if is_num(last.get("lap")) and is_num(last.get("session_time")):
        return int(last["lap"]) + 1, last["session_time"]
    return None


def into_lap(t: Any, start: tuple[int, float] | None) -> str:
    """``21 seconds into the lap``, ``1:22 into the lap``, ``on the lap before``."""
    if not is_num(t) or start is None:
        return ""
    s = int(t - start[1] + 0.5)
    if s < 0:
        return "on the lap before"
    if s < 60:
        return f"{s} second{'' if s == 1 else 's'} into the lap"
    return f"{s // 60}:{s % 60:02d} into the lap"


def is_speaking(entry: dict, now: Any, speaking_id: str | None = None) -> bool:
    """On the air at this moment: the app is saying it, or its words are not over yet."""
    if speaking_id is not None and entry["message_id"] == speaking_id:
        return True
    if entry["status"] not in HEARD or not is_num(now) or not is_num(entry["air_time"]):
        return False
    return 0 <= now - entry["air_time"] < len(entry["text"].split()) / WORDS_PER_S


def radio_line(
    call: Call | None,
    entry: dict | None,
    start: tuple[int, float] | None = None,
    now: Any = None,
    speaking_id: str | None = None,
) -> str:
    """Where the words of one call are: the line under an instruction."""
    if call is None or entry is None:
        return ""
    who = sm.voice(entry["agent"])
    status = entry["status"]
    if status == "held":
        doing = HELD_WORDS.get(entry["held_reason"], "")
        return f"{who}, waiting for the straight. {doing}".rstrip()
    if is_speaking(entry, now, speaking_id):
        return "On the radio now"
    if status == "queued":
        return f"{who}, next on the radio"
    if status == "withheld":
        return f"{who}: the words failed the fact check, so they were not said"
    if status not in HEARD:
        return f"{who}: the words were out of date before they could be said"
    if (
        entry["instant"]
        and is_num(entry["air_time"])
        and is_num(call.session_time)
        and entry["air_time"] - call.session_time < 2
    ):
        return "Said at once"
    late = "said late" if status == "late" else "said"
    into = into_lap(entry["air_time"], start)
    return f"{who}, {late}{',' if into and status == 'late' else ''} {into}".rstrip()


def about(call: Call) -> str:
    """What a call in the making is about: ``Speaker's Corner``, ``your question``."""
    place = _d(call.payload.get("place"))
    if call.event_type == "driver_question":
        return "your question"
    if place.get("name"):
        return str(place["name"])
    if call.event_type in sm.FUEL_EVENTS or call.event_type == "plan_revised":
        return "fuel and the stop"
    if call.event_type in sm.CAR_EVENTS:
        return "the car"
    if call.event_type in ("flag_change", "session_green"):
        return "the flag"
    return "the last lap" if call.event_type == "lap_completed" else "what just happened"


def working_line(calls: list[Call] | None, now: Any = None) -> str:
    """Who is busy on a call nobody has heard yet, newest first; ``""`` when nobody is."""
    for call in reversed(calls or []):
        if call.status != "working":
            continue
        for entry in call.radio:
            if entry["status"] in ("held", "queued") and entry["agent"]:
                return radio_line(call, entry, None, now)
        busy = [r for r in call.runs if r["status"] == "working"]
        waiting = [a for a in call.agents if a["status"] == "took"]
        if not busy and not waiting:
            continue
        who = sm.voice((busy or waiting)[0]["agent"])
        checked = busy and busy[0]["checks"] and not busy[0]["checks"][-1]["ok"]
        what = "rewriting a call" if checked else "working on a call"
        return f"{who} is {what} about {about(call)}. Not said yet."
    return ""


def _stop_calls(calls: list[Call]) -> list[Call]:
    """The calls that can still be the words for a stop: the strategist's own."""
    return [
        c
        for c in calls
        if c.event_type != "driver_question"
        and any(a["agent"] == "strategist" and a["status"] == "took" for a in c.agents)
    ]


def _find(calls: list[Call], call_id: str | None, message_id: str | None):
    for call in reversed(calls):
        if call.id == call_id:
            return call, next((r for r in call.radio if r["message_id"] == message_id), None)
    return None, None


def _said_before(calls: list[Call], entry: dict, start: tuple[int, float] | None) -> str:
    """``. First said at 0:41``: the same voice asked for the same stop earlier this lap."""
    if start is None or entry["agent"] != "strategist":
        return ""
    times = sorted(
        r["air_time"]
        for c in calls
        for r in c.radio
        if r["agent"] == entry["agent"]
        and r["status"] in HEARD
        and is_num(r["air_time"])
        and r["air_time"] >= start[1]
        and re.match(r"\W*box\b", r["text"] or "", re.IGNORECASE)
    )
    if len(times) < 2:
        return ""
    s = int(times[0] - start[1] + 0.5)
    return f". First said at {s // 60}:{s % 60:02d}"


# --- a driving call -------------------------------------------------------------------


def cue(text: str) -> str:
    """The first thing a call asks the driver to do, in three words; ``""`` if unclear."""
    found = []
    for pattern, words in _CUES:
        for m in pattern.finditer(text or ""):
            if not _NOT.search(text[: m.start()]):
                found.append((m.start(), words))
                break
    return min(found)[1] if found else ""


def _passed(state: dict, segment: dict | None, call: Call, heard_lap: int | None) -> bool:
    """The driver has been through that corner again since the call was about it."""
    player = _d(state.get("player"))
    lap, pct = player.get("lap"), player.get("lap_dist_pct")
    if not is_num(lap) or not is_num(call.lap):
        return True
    again = call.lap + 1
    if lap < again:
        return False
    # Heard only after that next pass (a very late call): it stands for the lap it came on.
    if heard_lap is not None and heard_lap > again:
        return lap > heard_lap
    if lap > again:
        return True
    if segment is None or not is_num(pct):
        return False
    return pct >= segment["to"]


def driving(
    data: dict | None, state: dict | None, calls: list[Call] | None, sheet: dict | None = None
) -> dict | None:
    """The driving call to act on: ``{head, sub, call_id, message_id}`` or ``None``.

    It stands from the moment its words are ready until the driver has been through that
    corner again.
    """
    data, state = data or {}, _d(state)
    lap = _d(state.get("player")).get("lap")
    if not is_num(lap) or lap < 1 or finished(state):
        return None
    segments = {s["id"]: s for s in data.get("segments") or []}
    rows = {r["id"]: r for r in _d(sheet).get("rows") or []}
    best: tuple[bool, dict] | None = None
    for topic in reversed(sm.topics(data, calls)):
        call = topic["call"]
        if is_num(call.lap) and call.lap < lap - 2:
            break
        if call.event_type not in sm.PLACED:
            continue
        for entry in reversed(call.radio):
            if entry["agent"] not in DRIVING_VOICES or not entry["text"]:
                continue
            if entry["status"] not in (*HEARD, "held", "queued"):
                continue
            segment = segments.get(topic["subject"])
            if _passed(state, segment, call, sm.lap_at(data, entry["air_time"])):
                continue
            item = _driving_item(call, entry, segment, rows.get(topic["subject"]), int(lap))
            asks = bool(cue(entry["text"]))
            if best is None or (asks and not best[0]):
                best = (asks, item)
    return best[1] if best else None


def _driving_item(
    call: Call, entry: dict, segment: dict | None, row: dict | None, lap: int
) -> dict:
    place = _d(call.payload.get("place"))
    name = sm.off_map_name(call) or (
        sm.segment_name(segment) if segment else place.get("name") or place.get("label")
    )
    asks = cue(entry["text"])
    if call.event_type == "track_limits":
        head, sub = asks or "keep it on the track", f"{sm.happened(call)}."
        head = f"{name}: {head}" if name and asks else sentence(head)
    else:
        head = f"{name}: {asks}" if name and asks else sentence(asks) or name or "On the radio"
        sub = _why(call, row, lap)
        if not asks:  # nothing to shorten it to, so the words themselves
            sub = entry["text"]
    return {"head": head, "sub": sub, "call_id": call.id, "message_id": entry["message_id"]}


def _why(call: Call, row: dict | None, lap: int) -> str:
    kind = call.payload.get("issue") if call.event_type == "recurring_issue" else call.event_type
    when = "this lap" if call.lap == lap else "last lap" if call.lap == lap - 1 else ""
    what = WENT_WRONG.get(str(kind))
    text = f"You {what} there{f' {when}' if when else ''}." if what else f"{sm.happened(call)}."
    offs = row["offs"] if row else 0
    if kind == "offtrack" and offs >= 2:
        nth = ORDINALS[offs] if offs < len(ORDINALS) else f"{offs}th"
        text += f" {nth} time off there."
    return text


# --- nothing to do --------------------------------------------------------------------


def _litres(state: dict) -> str:
    litres = plan_value(state, "fuel_to_add_l")
    return f"about {integer(litres)} litres" if is_num(litres) else ""


def _changed_stop(state: dict, lap: int) -> dict | None:
    """The change of the planned stop lap made on this lap: ``{from, to}``."""
    for revision in reversed(_d(state.get("plan")).get("revisions") or []):
        if not is_num(revision.get("lap")) or revision["lap"] < lap:
            return None
        change = _d(revision.get("changes")).get("next_stop_lap")
        if revision.get("accepted", True) and change and is_num(change.get("to")):
            return change
    return None


def quiet(state: dict | None) -> tuple[str, str]:
    """The headline and line when there is nothing to do: what the plan is."""
    state = _d(state)
    player, fuel = _d(state.get("player")), _d(state.get("fuel"))
    life = _d(state.get("lifecycle"))
    lap = player.get("lap")
    if finished(state):
        pos = player.get("position")
        place = f"You finished P{integer(pos)}. " if is_num(pos) and pos > 0 else ""
        return "Race over", f"{place}After the race shows where the time went."
    if not is_num(lap) or lap < 1:
        return "Nothing to do", "Waiting for the first lap."
    lap = int(lap)
    if life.get("session_type") not in (None, "race"):
        return "Nothing to do", "There is no race plan outside a race."
    left, finish = fuel.get("laps_remaining"), fuel.get("laps_to_finish")
    to_go = math.ceil(finish) if is_num(finish) else None
    if to_go is not None and to_go <= 1 or _d(state.get("flags")).get("phase") == "white":
        fuel_text = f"Fuel for {num(left, 1)} laps. " if is_num(left) else ""
        return "Last lap", f"{fuel_text}Bring it home."
    to_stop = laps_to_stop(state)
    if to_stop is not None:
        stop_lap = lap + to_stop
        litres = _litres(state)
        change = _changed_stop(state, lap)
        if change is not None:
            short = fuel.get("margin_laps")
            why = (
                f"You are {num(-short, 1)} laps of fuel short of the flag."
                if is_num(short) and short < 0 else ""
            )
            samples = fuel.get("samples")
            settling = is_num(samples) and samples < SETTLED_SAMPLES
            add = f"Take {litres}{', still settling' if settling else ''}." if litres else ""
            head = (
                f"Stop moved to lap {stop_lap}" if is_num(change.get("from"))
                else f"Stop on lap {stop_lap}"
            )
            return head, " ".join(p for p in (why, add) if p)
        with_litres = f", {litres}" if litres else ""
        if to_stop <= STOP_SOON_LAPS:
            when = "next lap" if to_stop == 1 else f"in {to_stop} laps"
            return "Nothing to do", f"The stop is {when}{with_litres}."
        return "Nothing to do", f"The plan stands: stop on lap {stop_lap}{with_litres}."
    if is_num(left) and to_go is not None:
        if left >= finish:
            text = f"{_laps(to_go)} to go and fuel for {num(left, 1)}."
            done = plan_value(state, "stops_done") or _d(state.get("plan")).get("stops_done")
            if player.get("stint_start_lap") == lap and done:
                level = fuel.get("level")
                aboard = f"{integer(level)} litres on board, enough" if is_num(level) else "Enough"
                return "No more stops", f"{aboard} to finish."
            return "Nothing to do", text
        return "Nothing to do", (
            f"Fuel for {num(left, 1)} laps, {to_go} to go. No stop lap worked out yet."
        )
    if not _d(state.get("capabilities")).get("fuel"):
        return "Nothing to do", "There is no fuel data in this session."
    return "Nothing to do", "The pit wall is learning your fuel use."


def off_note(status: dict | None) -> str:
    """One line for when no AI voice can speak, else ``""``."""
    if status is None:
        return ""
    if status.get("available"):
        if status.get("enabled") is False:
            return "The AI voices are turned off. Fixed calls still come."
        if status.get("budget_exhausted"):
            return f"{sentence(BLOCK_REASONS['budget_exhausted'])}. Fixed calls still come."
        return ""
    return "The AI voices are not running. Fixed calls and the race plan still work."


def _answer(calls: list[Call], now: Any) -> tuple[Call, dict] | None:
    """The answer to a question the driver asked in the last minute."""
    for call in reversed(calls):
        if call.event_type != "driver_question":
            continue
        for entry in call.radio:
            t = entry["air_time"]
            if entry["status"] in HEARD and entry["text"] and is_num(t) and is_num(now):
                if 0 <= now - t < ANSWER_S:
                    return call, entry
        return None
    return None


# --- the board ------------------------------------------------------------------------


def board(
    data: dict | None,
    state: dict | None,
    calls: list[Call] | None = None,
    sheet: dict | None = None,
    *,
    now: Any = None,
    speaking_id: str | None = None,
) -> dict:
    """``{kind, head, sub, air, act, call_id}``. ``act``: the blue block, act now.

    ``kind`` is safety | stop | driving | quiet | empty (no session: offer to start one).
    """
    state, calls = _d(state), calls or []
    now = now if is_num(now) else state.get("session_time")
    out = {"kind": "quiet", "head": "", "sub": "", "air": "", "act": False, "call_id": None}
    if not _d(state.get("capabilities")).get("session"):
        out.update(
            kind="empty",
            head="No race yet",
            sub="Replay a race you have recorded, or go live from iRacing.",
        )
        return out
    start = lap_start(state)
    item = instruction(state, calls, now)
    if item is not None:
        call, entry = _find(calls, item["call_id"], item["message_id"])
        out["air"] = radio_line(call, entry, start, now, speaking_id)
        if entry is not None and entry["status"] in HEARD and item["kind"] == "stop":
            out["air"] += _said_before(calls, entry, start)
        in_pits = item["head"] == "In the pit lane"
        if not out["air"] and in_pits:
            out["air"] = QUIET_RADIO
        elif not out["air"]:
            fixed = "From the race plan. " if item["kind"] == "stop" else ""
            # Only a call about this instruction: another one is no news under "Box this lap".
            mine = _stop_calls(calls) if item["kind"] == "stop" else [call] if call else []
            out["air"] = working_line(mine, now) or f"{fixed}Not said on the radio."
        note = item["note"]
        if item["kind"] == "stop" and not note and not in_pits:
            if not _d(state.get("capabilities")).get("standings"):
                note = "Where you rejoin is unknown"
        lines = [item["sub"], _fuel_line(state) if item["head"] == "Box this lap" else "", note]
        if item["also"]:
            lines.append(f"Then: {item['also'][:1].lower()}{item['also'][1:]}")
        out.update(
            kind=item["kind"],
            head=item["head"],
            sub=" ".join(f"{line.rstrip('.')}." for line in lines if line),
            act=True,
            call_id=item["call_id"],
        )
        return out
    found = driving(data, state, calls, sheet)
    if found is not None:
        call, entry = _find(calls, found["call_id"], found["message_id"])
        out.update(kind="driving", head=found["head"], sub=found["sub"], call_id=found["call_id"],
                   air=radio_line(call, entry, start, now, speaking_id))
        return out
    out["head"], out["sub"] = quiet(state)
    answer = _answer(calls, now)
    if answer is not None and not finished(state):
        call, entry = answer
        out["sub"] = f"You asked. {sm.voice(entry['agent'])}: \u201c{entry['text']}\u201d"
        out["call_id"] = call.id
        out["air"] = radio_line(call, entry, start, now, speaking_id)
    out["air"] = working_line(calls, now) or out["air"] or _last_said(calls, start, now,
                                                                     speaking_id)
    return out


def _to_go(finish: float) -> str:
    """``4 to go``, counting the lap you are on; ``last lap`` until the flag."""
    laps = math.ceil(finish)
    return f"{laps} to go" if laps > 1 else "last lap"


def _fuel_line(state: dict) -> str:
    fuel = _d(state.get("fuel"))
    left, finish = fuel.get("laps_remaining"), fuel.get("laps_to_finish")
    if not is_num(left):
        return ""
    to_go = f", {_to_go(finish)}" if is_num(finish) else ""
    return f"Fuel for {num(left, 1)} laps{to_go}"


def _last_said(
    calls: list[Call], start: tuple[int, float] | None, now: Any, speaking_id: str | None
) -> str:
    """The newest call of this lap, or that the radio is quiet."""
    newest = None
    for call in calls:
        for entry in call.radio:
            t = entry["air_time"]
            if entry["status"] in HEARD and entry["agent"] and is_num(t):
                if newest is None or t >= newest[1]["air_time"]:
                    newest = (call, entry)
    if newest is not None and start is not None and newest[1]["air_time"] >= start[1]:
        line = radio_line(*newest, start, now, speaking_id)
        return line if line != "Said at once" else QUIET_RADIO
    return QUIET_RADIO


# --- the facts ------------------------------------------------------------------------


def short_time(seconds: Any) -> str:
    """``2:21.0``: a lap time to the tenth."""
    if not is_num(seconds) or seconds <= 0:
        return ""
    tenths = int(seconds * 10 + 0.5)
    return f"{tenths // 600}:{tenths % 600 / 10:04.1f}"


def facts(data: dict | None, state: dict | None) -> list[dict]:
    """Position, fuel left and last lap: ``[{key, title, value, note}]``."""
    state = _d(state)
    player, fuel = _d(state.get("player")), _d(state.get("fuel"))
    race = _d(data).get("race") or []
    pos, lap = player.get("position"), player.get("lap")
    known = is_num(pos) and pos > 0
    first = race[0] if race and race[0]["lap"] <= 1 and is_num(race[0].get("position")) else None
    out = [
        {
            "key": "position",
            "title": "Position",
            "value": f"P{integer(pos)}" if known else "Unknown",
            "note": f"P{integer(first['position'])} on lap 1" if first and known else "",
        }
    ]
    left, finish = fuel.get("laps_remaining"), fuel.get("laps_to_finish")
    level = fuel.get("level")
    if is_num(left):
        value = f"{num(left, 1)} laps"
    else:
        value = f"{num(level, 1)} L" if is_num(level) else "Unknown"
    if is_num(finish) and not finished(state):
        note = _to_go(finish)
    elif not is_num(left) and is_num(level):
        note = "learning your use per lap"
    else:
        note = ""
    out.append({"key": "fuel", "title": "Fuel left", "value": value, "note": note})
    last, best = player.get("last_lap_time"), player.get("best_lap_time")
    text = short_time(last)
    gap = last - best if text and is_num(best) and best > 0 else None
    if not text:
        note = "first lap" if is_num(lap) and lap <= 1 else ""
    elif gap is None:
        note = ""
    else:
        note = "your best so far" if gap < 0.001 else f"{num(gap, 1)} s off your best"
    out.append({"key": "last", "title": "Last lap", "value": text or "None yet", "note": note})
    return out


def _car(car: dict | None, gap: Any, trend: str | None, player: dict) -> dict:
    if car is None or not is_num(gap):
        return {"value": "Nobody" if car is None else "Unknown", "note": "", "bad": False}
    words = {"closing": "getting closer", "opening": "dropping back", "steady": "steady"}
    note = [f"P{integer(car['position'])}"] if is_num(car.get("position")) else []
    mine, theirs = player.get("last_lap_time"), car.get("last_lap_time")
    if car.get("on_pit_road"):
        note.append("in the pits")
    elif trend in words:
        note.append(words[trend])
    elif is_num(mine) and is_num(theirs) and mine > 0 and theirs > 0 and abs(mine - theirs) >= 0.1:
        way = "quicker" if theirs < mine else "slower"
        note.append(f"{num(abs(mine - theirs), 1)} s {way} last lap")
    return {"value": f"{num(abs(gap), 1)} s", "note": ", ".join(note), "bad": False}


def cars(state: dict | None, trend=None, rejoin: Any = None) -> dict:
    """The cars ahead and behind: ``{known, ahead, behind, text}``.

    ``trend(idx)`` is ``view_model.GapTrendTracker.trend``; ``rejoin`` the position the
    strategist's stop simulation gave for a stop now, when there is one.
    """
    state = _d(state)
    if not _d(state.get("capabilities")).get("standings"):
        replay = _d(state.get("session")).get("source") == "replay"
        where = "recording" if replay else "session"
        return {
            "known": False,
            "ahead": None,
            "behind": None,
            "text": f"No gaps in this {where}, so where you rejoin is unknown.",
        }
    standings, player = _d(state.get("standings")), _d(state.get("player"))
    field = [c for c in standings.get("cars") or [] if is_num(c.get("position"))]
    field.sort(key=lambda c: c["position"])
    at = next((i for i, c in enumerate(field) if c.get("is_player")), None)
    if at is None or not standings.get("gap_basis"):
        return {"known": False, "ahead": None, "behind": None, "text": "The gaps come once the "
                "cars are up to speed."}
    me = field[at]
    front = field[at - 1] if at else None
    back = field[at + 1] if at + 1 < len(field) else None
    look = trend or (lambda _idx: None)
    ahead = _car(front, me.get("gap_ahead"), look(front["idx"]) if front else None, player)
    behind = _car(back, me.get("gap_behind"), look(back["idx"]) if back else None, player)
    gap = me.get("gap_behind")
    close = back is not None and is_num(gap) and abs(gap) < ATTACK_S and not back.get("on_pit_road")
    behind["bad"] = close
    if is_num(rejoin):
        text = f"Stop now and you rejoin about P{integer(rejoin)}."
    elif close:
        text = "The car behind is close enough to attack."
    else:
        text = "Nobody is close enough to attack."
    return {"known": True, "ahead": ahead, "behind": behind, "text": text}
