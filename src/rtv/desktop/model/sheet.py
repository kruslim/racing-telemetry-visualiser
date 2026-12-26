"""The race sheet: problems as rows, laps as columns, sorted by what each one cost.

The Python half of a pair with ``frontend/js/shared/sheet-model.js``; both pass the golden
file ``tests/fixtures/view_golden/sheet.json``. The same sheet is drawn live and after the
race, so every rule about it lives here and a widget only draws what it is given.

Input is the payload of ``GET /sessions/{id}/race-sheet`` (what every lap took in every
part of the track, :mod:`rtv.coaching.race_sheet`) and the calls of the same run
(:func:`rtv.desktop.model.calls.build`). ``lap`` is the lap the car is on; laps before it
are known, laps after it are not looked at even when the recording has them. ``None``
means the race is over.

* :func:`build` the whole sheet: lap header, pace line, rows with one cell per lap.
* :func:`rounds` what happened on one row, lap by lap: what was seen, who said what, or why
  nobody spoke.
* :func:`ledger` where the time went, compared with every lap at your best.
* :func:`verdicts` whether the pit wall helped, per subject, by fixed rules.
* :func:`happened` one call's trigger as a sentence a driver can read.

A row's id is its subject: ``fuel``, a segment id (``T7``, ``to-T8``) or ``car``. Losses are
against the best clean lap *so far*. Pure: no Qt, no clock, no network.
"""

from __future__ import annotations

import re
from typing import Any

from .calls import BLOCK_REASONS, Call, sentence
from .format import corner_title, corner_words, humanise, integer, is_num, lap_time, num

FUEL = "fuel"
CAR = "car"
#: Time lost on one lap that counts as a problem (s); printed to a tenth it reads 0.5.
LOSS_S = 0.45
#: A bigger loss fills more of the cell, up to this much above ``LOSS_S`` (s).
FULL_AT_S = 1.65
#: A total below this is "no time lost" (s).
COST_S = 0.25
#: A row with nothing marked on it is still shown when it cost this much in total (s).
BIG_COST_S = 1.0
#: "Told" this often about something that cost under ``BIG_COST_S`` is too much talk.
TALK_CALLS = 4
#: Laps after the last call needed before saying whether it helped.
JUDGE_LAPS = 2
#: Dots drawn in one cell at most.
MAX_DOTS = 3

#: Events that say where on the track they happened.
PLACED = ("offtrack", "incident", "lockup", "recurring_issue", "track_limits")
FUEL_EVENTS = (
    "fuel_margin_low",
    "fuel_critical",
    "pit_window_open",
    "pit_window_closing",
    "pit_entry",
    "pit_exit",
)
CAR_EVENTS = ("tyre_out_of_band", "car_health_warning")
#: Who talks about what when the event itself names no place.
VOICE_SUBJECT = {"strategist": FUEL, "vehicle_engineer": CAR}
WHEELS = {"LF": "Front left", "RF": "Front right", "LR": "Rear left", "RR": "Rear right"}
ISSUES = {"offtrack": "Ran wide", "lockup": "Locked up", "wheelspin": "Spun the wheels"}
#: Words of a call that say which mistake it is about, when its event does not.
MISTAKE_WORDS = {
    "lockup": re.compile(r"\block(?:s|ed|ing|ups?)?\b", re.IGNORECASE),
    "wheelspin": re.compile(r"\b(?:wheel ?)?spin(?:s|ning)?\b", re.IGNORECASE),
}
#: Whose silence is worth explaining: the agent a subject belongs to; corners are the coach's.
OWNERS = {FUEL: "strategist", CAR: "vehicle_engineer"}


# --- small helpers --------------------------------------------------------------------


def _plural(n: int, word: str) -> str:
    return f"{n} {word}{'' if n == 1 else 's'}"


def _times(n: int) -> str:
    return _plural(n, "time")


def _list(items: list[str]) -> str:
    return items[0] if len(items) == 1 else ", ".join(items[:-1]) + " and " + items[-1]


def voice(agent: str | None) -> str:
    """The name a driver knows an agent by: ``vehicle_engineer`` -> ``Engineer``."""
    if agent == "vehicle_engineer":
        return "Engineer"
    return sentence(humanise(agent)) if agent else "Pit wall"


def segment_name(segment: dict) -> str:
    """``Campus``, ``After Honda corner``, ``Run to Chicane``, ``Run to the line``."""
    if segment.get("kind") == "corner":
        return corner_title(segment)
    return f"Run to {corner_words(segment) if segment.get('label') else 'the line'}"


def off_map_name(call: Call) -> str | None:
    """``Blanchimont``: a named place the corner map has no corner for.

    The radio says that name, but its row is the run it lies on ("Run to Chicane").
    """
    place = call.payload.get("place")
    if isinstance(place, dict) and place.get("off_map") and place.get("name"):
        return str(place["name"])
    return None


def segment_at(data: dict, pct: Any) -> str | None:
    """The id of the part of the track a lap fraction lies in."""
    if not is_num(pct):
        return None
    at = pct % 1
    for s in data.get("segments") or []:
        if s["from"] <= at < s["to"]:
            return s["id"]
    return None


def _words(text: Any) -> str:
    """Lower-case words between single spaces, so a name is found whatever its quotes."""
    out = "".join(ch if ch.isalnum() else " " for ch in str(text or "").lower())
    return f" {' '.join(out.split())} "


def segment_in_text(data: dict, text: Any) -> str | None:
    """The first corner a radio call names, by name, by its named neighbour or by label."""
    said = _words(text)
    best: tuple[int, str] | None = None
    for s in data.get("segments") or []:
        if s["kind"] != "corner":
            continue
        for name in (s.get("name"), s.get("near"), s.get("label")):
            at = said.find(_words(name)) if name else -1
            if at >= 0 and (best is None or at < best[0]):
                best = (at, s["id"])
    return best[1] if best else None


def lap_at(data: dict, t: Any) -> int | None:
    """The lap that was being driven at a session time."""
    if not is_num(t):
        return None
    out = None
    for r in data.get("laps") or []:
        if not is_num(r.get("start_s")) or r["start_s"] > t:
            continue
        over = is_num(r.get("time_s")) and t >= r["start_s"] + r["time_s"]
        out = r["lap"] + 1 if over else r["lap"]
    return out


# --- what a call is about -------------------------------------------------------------


def _event_pct(call: Call) -> Any:
    place = call.payload.get("place")
    at = place.get("lap_dist_pct") if isinstance(place, dict) else None
    return at if is_num(at) else call.payload.get("lap_dist_pct")


def _event_subject(data: dict, call: Call, last_off: str | None) -> str | None:
    if call.event_type == "track_limits":
        return last_off  # the count was reached by the off just before it
    if call.event_type in PLACED:
        return segment_at(data, _event_pct(call))
    if call.event_type in FUEL_EVENTS:
        return FUEL
    if call.event_type in CAR_EVENTS:
        return CAR
    return None


def mistake(call: Call) -> str | None:
    """The driving mistake an event is: ``offtrack``, ``lockup``, ``wheelspin`` or ``None``."""
    kind = call.event_type
    if kind == "recurring_issue":
        kind = call.payload.get("issue")
    elif kind == "track_limits":
        kind = "offtrack"
    return kind if kind in ISSUES else None


def _mistakes(call: Call, text: str) -> list[str]:
    """The mistakes a radio call is about: its event's, and the ones its words name."""
    own = mistake(call)
    return [
        k for k in ISSUES if k == own or (k in MISTAKE_WORDS and MISTAKE_WORDS[k].search(text))
    ]


def topics(data: dict, calls: list[Call] | None) -> list[dict]:
    """Every call with the subject of its event and of each thing said about it.

    ``[{call, subject, lap, said: [{message_id, subject, lap, aired, agent, text, status,
    late_by_s, advice, mistakes}]}]``, oldest first. ``advice`` is false for a fixed read-out
    ("Incident, 1 of 17"), which asks for nothing; ``mistakes`` are the ones it is about. An
    event with a place belongs to that part of the track. Otherwise the strategist talks
    about fuel, the engineer about the car, and anyone else about the first corner they
    name; the spotter's calls (flags, traffic, the incident count) are on no row. ``said``
    keeps only what went on air; its ``lap`` is the lap it was heard on.
    """
    out = []
    last_off = None
    for call in calls or []:
        subject = _event_subject(data, call, last_off)
        if call.event_type == "offtrack":
            last_off = subject
        said = []
        for r in call.radio:
            if r["status"] not in ("on_time", "late") or r["agent"] == "spotter":
                continue
            about = subject if call.event_type in PLACED else None
            about = about or VOICE_SUBJECT.get(r["agent"]) or segment_in_text(data, r["text"])
            heard = lap_at(data, r["air_time"])
            said.append(
                {
                    "message_id": r["message_id"],
                    "subject": about,
                    "lap": call.lap if heard is None else heard,
                    "aired": r["air_time"],
                    "agent": r["agent"],
                    "text": r["text"],
                    "status": r["status"],
                    "late_by_s": r["late_by_s"],
                    "advice": not r["instant"],
                    "mistakes": _mistakes(call, r["text"]),
                }
            )
        out.append({"call": call, "subject": subject, "lap": call.lap, "said": said})
    return out


# --- the laps -------------------------------------------------------------------------


def _known(data: dict, lap: int | None) -> list[dict]:
    """The finished laps with a time, as far as the lap shown."""
    return [
        r
        for r in data.get("laps") or []
        if is_num(r.get("time_s")) and (lap is None or r["lap"] < lap)
    ]


def best_lap(data: dict, lap: int | None = None) -> dict | None:
    """The fastest clean lap so far: ``{lap, time_s, split}``."""
    clean = [r for r in _known(data, lap) if r["kind"] == "clean"]
    best = None
    for r in clean:
        if best is None or r["time_s"] < best["time_s"]:
            best = r
    return best


def _losses(data: dict, lap: int | None) -> dict[str, dict[int, float]]:
    """Seconds lost to the best lap so far: ``{segment id: {lap: seconds}}``."""
    segments = data.get("segments") or []
    out: dict[str, dict[int, float]] = {s["id"]: {} for s in segments}
    best = best_lap(data, lap)
    if best is None or not best.get("split"):
        return out
    for r in _known(data, lap):
        if r["kind"] != "clean" or not r.get("split"):
            continue
        for i, s in enumerate(segments):
            out[s["id"]][r["lap"]] = r["split"][i] - best["split"][i]
    return out


def _race_row(data: dict, lap: int | None) -> dict | None:
    """The race as it stood on the lap shown, or at the end."""
    rows = [r for r in data.get("race") or [] if lap is None or r["lap"] <= lap]
    return rows[-1] if rows else None


def _kinds(data: dict) -> dict[int, str]:
    return {r["lap"]: r["kind"] for r in data.get("laps") or []}


def _stops(data: dict, lap: int | None) -> list[int]:
    """The laps that ended in the pits."""
    return [r["lap"] for r in _known(data, lap) if r["kind"] == "in"]


def _windows(data: dict, lap: int | None) -> list[dict]:
    """Laps you could stop on, one ``{from, to, stop_lap}`` per stop."""
    kinds = _kinds(data)
    out: list[dict] = []
    joined = False
    for r in data.get("race") or []:
        if lap is not None and r["lap"] > lap:
            break
        if r.get("stop_lap") is None or not r.get("window"):
            joined = False
            continue
        if joined and kinds.get(r["lap"]) != "out":
            out[-1]["to"] = r["window"][1]
            out[-1]["stop_lap"] = r["stop_lap"]
        else:
            out.append({"from": r["window"][0], "to": r["window"][1], "stop_lap": r["stop_lap"]})
        joined = True
    return out


def _planned_stop(data: dict, lap: int | None) -> int | None:
    """The lap of the stop still to make; a stop that is overdue is due now."""
    row = _race_row(data, lap)
    if lap is None or row is None or row.get("stop_lap") is None or lap - 1 in _stops(data, lap):
        return None
    return max(row["stop_lap"], lap)


def _columns(data: dict, lap: int | None, windows: list[dict]) -> list[int]:
    """Lap 1 to the last lap known or expected."""
    last = max([r["lap"] for r in data.get("laps") or [] if is_num(r.get("time_s"))], default=0)
    if lap is not None:
        row = _race_row(data, lap)
        expected = row.get("laps_total") if row else None
        last = max(last, lap, expected or 0, windows[-1]["to"] if windows else 0)
    return list(range(1, last + 1))


def _behind(seconds: float) -> str:
    """A lap's gap in a narrow cell: ``+0.4``, ``+23``, ``best``."""
    if seconds < 0.001:
        return "best"
    return f"+{num(seconds, 0 if seconds >= 10 else 1)}"


# --- the sheet ------------------------------------------------------------------------


def _told(topic_list: list[dict], subject: str, lap: int | None) -> dict[int, int]:
    """How often the pit wall spoke about a subject, per lap."""
    out: dict[int, int] = {}
    for t in topic_list:
        for s in t["said"]:
            if s["subject"] != subject or s["lap"] is None or s["lap"] < 1:
                continue
            if lap is None or s["lap"] <= lap:
                out[s["lap"]] = out.get(s["lap"], 0) + 1
    return out


def _count(topic_list: list[dict], subject: str, lap: int | None, event: str) -> dict[int, int]:
    """Offs (one each) or incident points (their size) of a subject, per lap."""
    out: dict[int, int] = {}
    for t in topic_list:
        if t["subject"] != subject or t["call"].event_type != event or not t["lap"]:
            continue
        if lap is not None and t["lap"] > lap:
            continue
        size = t["call"].payload.get("delta") if event == "incident" else 1
        out[t["lap"]] = out.get(t["lap"], 0) + (int(size) if is_num(size) else 1)
    return out


def repeats(
    data: dict, topic_list: list[dict], subject: str, kinds: list[str]
) -> dict[int, list[str]]:
    """The laps a mistake of these kinds was made on one part of the track: ``{lap: [kind]}``.

    Every single lock-up and wheelspin counts, also the ones that cost no time.
    """
    out: dict[int, list[str]] = {}
    for t in topic_list:
        call = t["call"]
        kind = call.event_type
        if kind not in kinds or not t["lap"] or segment_at(data, _event_pct(call)) != subject:
            continue
        found = out.setdefault(t["lap"], [])
        if kind not in found:
            found.append(kind)
    return out


def _off_place(topic_list: list[dict], subject: str, lap: int | None) -> str | None:
    """Where every off of a run was, when that place has a name of its own."""
    names = {
        off_map_name(t["call"])
        for t in topic_list
        if t["subject"] == subject
        and t["call"].event_type == "offtrack"
        and t["lap"]
        and (lap is None or t["lap"] <= lap)
    }
    return names.pop() if len(names) == 1 else None


def _told_text(told: int, nothing: str) -> str:
    return f"told {_times(told)}" if told else nothing


def _fuel_words(data: dict, lap: int | None, windows: list[dict], told: int) -> tuple[str, str]:
    said = _told_text(told, "nothing said yet")
    row = _race_row(data, lap)
    if lap is None:
        stops = _stops(data, lap)
        if stops:
            return f"Stopped on lap {_list([str(n) for n in stops])}", said
        return ("No stop made" if row else "No fuel data"), said
    planned = _planned_stop(data, lap)
    if planned is not None:
        sub = f"latest lap {windows[-1]['to']}, {said}" if windows else said
        return ("Box now" if planned == lap else f"Stop on lap {planned}"), sub
    if row is None or not is_num(row.get("fuel_laps")):
        return "Learning", said
    total = row.get("laps_total")
    to_go = total - row["lap"] if is_num(total) else None
    if to_go is not None and row["fuel_laps"] >= to_go:
        return "Enough to finish", said
    return f"Fuel for {num(row['fuel_laps'], 1)} laps", said


def _car_words(topic_list: list[dict], lap: int | None, told: int) -> tuple[str, str]:
    warnings = sum(
        1
        for t in topic_list
        if t["subject"] == CAR
        and t["call"].event_type in CAR_EVENTS
        and (lap is None or t["lap"] is None or t["lap"] <= lap)
    )
    head = _plural(warnings, "warning") if warnings else "No warnings"
    return head, _told_text(told, "nothing said yet")


def _band(windows: list[dict], lap: int) -> str:
    for w in windows:
        if w["from"] <= lap <= w["to"]:
            if w["from"] == w["to"]:
                return "only"
            return "start" if lap == w["from"] else "end" if lap == w["to"] else "mid"
    return ""


def _cell(lap: int, shown: int | None, told: dict[int, int]) -> dict:
    return {
        "lap": lap,
        "current": lap == shown,
        "mark": "",
        #: loss | off | stop | planned | "" (nothing to draw)
        "tone": "",
        #: How much of a loss cell is filled, 0 to 1.
        "size": 0,
        #: start | mid | end | only | "" (a lap you can stop on)
        "band": "",
        "dots": min(told.get(lap, 0), MAX_DOTS),
        "told": told.get(lap, 0),
    }


def build(data: dict | None, calls: list[Call] | None = None, lap: int | None = None) -> dict:
    """The race sheet as it stands on ``lap`` (``None``: after the race).

    ``rows`` has fuel first, then the parts of the track by time lost, then the car. A part
    of the track with nothing to report is not a row: ``quiet`` lists those with their total,
    so a reader can tell "checked and fine" from "not checked".
    """
    data = data or {}
    topic_list = topics(data, calls)
    windows = _windows(data, lap)
    columns = _columns(data, lap, windows)
    known = {r["lap"]: r for r in _known(data, lap)}
    best = best_lap(data, lap)
    stops = _stops(data, lap)
    planned = _planned_stop(data, lap)
    losses = _losses(data, lap)

    laps = []
    points = []
    total = 0.0
    for n in columns:
        r = known.get(n)
        behind = r["time_s"] - best["time_s"] if r and best else None
        if behind is not None:
            total += behind
            points.append({"lap": n, "lost": total})
        laps.append(
            {
                "lap": n,
                "current": n == lap,
                "known": r is not None,
                "kind": r["kind"] if r else None,
                "time_s": r["time_s"] if r else None,
                "behind": "" if behind is None else _behind(behind),
            }
        )

    def row(subject: str, kind: str, name: str, told: dict[int, int]) -> dict:
        return {
            "id": subject,
            "kind": kind,
            "name": name,
            "cost": None,
            "offs": 0,
            #: "Blanchimont": the named place of those offs, when it is not the row's own.
            "off_place": None,
            "points": 0,
            "told": sum(told.values()),
            "head": "",
            "sub": "",
            "cells": [_cell(n, lap, told) for n in columns],
        }

    told = _told(topic_list, FUEL, lap)
    fuel = row(FUEL, FUEL, "Fuel and stop", told)
    fuel["head"], fuel["sub"] = _fuel_words(data, lap, windows, fuel["told"])
    for c in fuel["cells"]:
        c["band"] = _band(windows, c["lap"])
        if c["lap"] in stops or c["lap"] == planned:
            c["mark"] = "stop"
            c["tone"] = "planned" if c["lap"] not in stops and c["lap"] != lap else "stop"

    shown = []
    quiet = []
    for s in data.get("segments") or []:
        lost = losses[s["id"]]
        offs = _count(topic_list, s["id"], lap, "offtrack")
        hits = _count(topic_list, s["id"], lap, "incident")
        r = row(s["id"], s["kind"], segment_name(s), _told(topic_list, s["id"], lap))
        r["cost"] = sum(lost.values())
        r["offs"] = sum(offs.values())
        r["off_place"] = _off_place(topic_list, s["id"], lap)
        r["points"] = sum(hits.values())
        slow = sum(v for v in lost.values() if v >= LOSS_S)
        for c in r["cells"]:
            v = lost.get(c["lap"])
            if v is not None and v >= LOSS_S:
                c["mark"] = f"+{num(v, 1)}"
                c["tone"] = "loss"
                c["size"] = min(1, (v - LOSS_S) / FULL_AT_S)
            elif offs.get(c["lap"]):
                c["mark"] = "off"
                c["tone"] = "off"
        if best is None:
            r["head"] = "Not timed yet"
        elif r["cost"] >= COST_S:
            r["head"] = f"{num(r['cost'], 1)} s lost"
        else:  # quicker than the best lap there on some of the others
            r["head"] = f"{num(slow, 1)} s lost, won back" if slow else "No time lost"
        parts = []
        if r["offs"]:
            at = f" at {r['off_place']}" if r["off_place"] else ""
            parts.append(f"{_plural(r['offs'], 'off')}{at}")
        if r["points"]:
            parts.append(_plural(r["points"], "point"))
        parts.append(_told_text(r["told"], "never told"))
        r["sub"] = ", ".join(parts)
        marked = any(c["tone"] or c["dots"] for c in r["cells"])
        if marked or r["points"] or r["cost"] >= BIG_COST_S:
            shown.append(r)
        else:
            quiet.append({"id": r["id"], "name": r["name"], "cost": r["cost"]})
    shown.sort(key=lambda r: -r["cost"])

    told = _told(topic_list, CAR, lap)
    car = row(CAR, CAR, "Tyres and car", told)
    car["head"], car["sub"] = _car_words(topic_list, lap, car["told"])

    return {
        "lap": lap,
        "lap_count": len(columns),
        "best": {"lap": best["lap"], "time": lap_time(best["time_s"])} if best else None,
        "laps": laps,
        "pace": {
            "points": points,
            "total": total if points else None,
            "label": f"{num(total, 1)} s" if points else "None yet",
        },
        "rows": [fuel, *shown, car],
        "quiet": quiet,
        "quiet_text": _quiet_text(quiet) if best else "",
        "notes": list(data.get("notes") or []),
    }


def _quiet_text(quiet: list[dict]) -> str:
    if not quiet:
        return ""
    names = [
        f"{q['name']} {num(q['cost'], 1)} s" if q["cost"] >= COST_S else q["name"] for q in quiet
    ]
    return f"No problems at {_list(names)}"


# --- sentences ------------------------------------------------------------------------


def _measure(call: Call) -> str:
    p = call.payload
    wheel = WHEELS.get(p.get("corner") or "")
    measure = str(p.get("measure") or "")
    if call.event_type == "tyre_out_of_band":
        what = "pressure" if "pressure" in measure else "temperature"
        who = f"{wheel} tyre {what}" if wheel else f"Tyre {what}"
        if "trend" in measure and is_num(p.get("value")):
            way = "rising" if p["value"] >= 0 else "falling"
            unit = "kPa" if what == "pressure" else "degrees"
            return f"{who} {way} {num(abs(p['value']), 1)} {unit} a lap"
        return f"{who} out of range"
    if measure == "engine_warning":
        return "Engine warning light on"
    return f"{sentence(humanise(measure))} out of range" if measure else "Car warning"


def happened(call: Call) -> str:  # noqa: C901 - one sentence per event type
    """What set a call off, as one readable sentence without its full stop."""
    p = call.payload
    kind = call.event_type
    if kind == "driver_question":
        text = p.get("text")
        return f"You asked: {text}" if text else "You asked a question"
    if kind == "offtrack":
        return "Ran wide"
    if kind == "incident":
        size = p.get("delta")
        return _plural(int(size) if is_num(size) else 1, "incident point")
    if kind == "lockup":
        return "Locked up"
    if kind == "wheelspin":
        return "Spun the wheels"
    if kind == "recurring_issue":
        what = ISSUES.get(p.get("issue") or "") or sentence(humanise(p.get("issue") or "problem"))
        if is_num(p.get("occurrences")) and is_num(p.get("window_laps")):
            return f"{what} {_times(p['occurrences'])} in {_plural(p['window_laps'], 'lap')}"
        return f"{what} again"
    if kind == "track_limits":
        if is_num(p.get("offs")) and is_num(p.get("window_laps")):
            return f"{_plural(p['offs'], 'off')} in {_plural(p['window_laps'], 'lap')}"
        return "Track limits"
    if kind == "fuel_margin_low" and is_num(p.get("margin_laps")):
        short = p["margin_laps"]
        if short < 0:
            return f"{num(-short, 1)} laps of fuel short of the flag"
        return f"Only {num(short, 1)} laps of fuel to spare"
    if kind in ("fuel_critical", "pit_window_closing") and is_num(p.get("laps_remaining")):
        return f"Fuel for {num(p['laps_remaining'], 1)} laps left"
    if kind == "pit_window_open":
        return "You can stop from this lap on"
    if kind == "pit_entry":
        return "Came in to the pits"
    if kind == "pit_exit":
        if is_num(p.get("fuel")):
            return f"Left the pits with {integer(p['fuel'])} litres"
        return "Left the pits"
    if kind == "stint_start":
        return "Started a new stint"
    if kind == "stint_lap_milestone" and is_num(p.get("laps_on_tyres")):
        return f"{_plural(p['laps_on_tyres'], 'lap')} on these tyres"
    if kind == "plan_revised":
        return "The race plan changed"
    if kind == "flag_change":
        to = p.get("to")
        if to == "green":
            return "Yellow flag cleared" if p.get("from") == "yellow" else "Green flag"
        if to == "white":
            return "Last lap"
        return f"{sentence(humanise(to))} flag" if to else "Flag changed"
    if kind == "lap_completed" and is_num(p.get("lap")):
        return f"Finished lap {p['lap']}"
    if kind == "personal_best":
        return "Your best lap so far"
    if kind in CAR_EVENTS:
        return _measure(call)
    return call.title


def held_back(topic: dict, topic_list: list[dict]) -> str:
    """Why nobody spoke about an event."""
    call = topic["call"]
    if call.status == "working":
        return "The pit wall is working on it"
    told = next((a for a in call.agents if a["reason"] == "already_told"), None)
    if told:
        return f"The {voice(told['agent']).lower()} had already told you about this"
    owner = OWNERS.get(topic["subject"] or "", "coach")
    for a in call.agents:
        who = voice(a["agent"]).lower()
        if a["status"] == "skipped" and a["reason"] == "cooldown":
            spoke = None
            for t in topic_list:
                for s in t["said"]:
                    if s["agent"] == a["agent"] and is_num(s["aired"]) and is_num(
                        call.session_time
                    ) and s["aired"] <= call.session_time:
                        spoke = s["aired"]
            if spoke is None:
                return f"Held back. The {who} was busy with another call"
            ago = int(call.session_time - spoke + 0.5)
            return f"Held back. The {who} had spoken {_plural(ago, 'second')} earlier"
        if a["status"] == "skipped" and a["agent"] == owner:
            if a["reason"] == "disabled":
                return f"The {who} is turned off"
            if a["reason"] == "roster":
                return f"The {who} is not on for this session"
        if a["status"] == "dropped":
            return f"Held back. The {who} answered something newer instead"
    if call.blocked:
        return sentence(BLOCK_REASONS.get(call.blocked) or humanise(call.blocked))
    if any(r["status"] == "withheld" for r in call.radio):
        return "An answer was written but failed the fact check, so it was not said"
    if any(r["status"] in ("dropped", "superseded") for r in call.radio):
        return "An answer was written but was out of date before it could be said"
    if call.runs:
        return "The pit wall looked at it and had nothing to add"
    if call.event_type in FUEL_EVENTS:
        return "Nothing needed saying"
    return "No engineer was asked"


#: Time was lost without any event: no detector looks for it.
NO_RULE = "No rule was watching for this, so no engineer was asked"


def rounds(
    data: dict | None, calls: list[Call] | None, subject: str, lap: int | None = None
) -> list[dict]:
    """One row's story, one entry per lap: ``[{lap, saw, said, silent, call_id}]``.

    ``saw`` is what happened there. ``said`` lists what the pit wall answered (``agent``,
    ``who``, ``text``, ``status``, ``late_by_s``, ``call_id``), under the lap of the event
    it answers. With nothing said, ``silent`` gives the reason. ``call_id`` is the call to
    open for "how was this made".
    """
    data = data or {}
    topic_list = topics(data, calls)
    lost = _losses(data, lap).get(subject) or {}
    by_lap: dict[int, dict] = {}

    def entry(n: int) -> dict:
        if n not in by_lap:
            by_lap[n] = {"offs": 0, "at": set(), "points": 0, "saw": [], "said": [], "silent": [],
                         "call": None}
        return by_lap[n]

    for t in topic_list:
        call = t["call"]
        n = t["lap"]
        if not is_num(n) or n < 1 or (lap is not None and n > lap):
            continue
        said = [
            s
            for s in t["said"]
            if s["subject"] == subject and (lap is None or s["lap"] is None or s["lap"] <= lap)
        ]
        if t["subject"] != subject and not said:
            continue
        e = entry(n)
        if call.event_type == "offtrack":
            e["offs"] += 1
            e["at"].add(off_map_name(call))
        elif call.event_type == "incident":
            size = call.payload.get("delta")
            e["points"] += int(size) if is_num(size) else 1
        elif call.event_type not in ("recurring_issue", "track_limits") or not e["offs"]:
            text = happened(call)
            if text not in e["saw"]:
                e["saw"].append(text)
        for s in said:
            e["said"].append({**s, "who": voice(s["agent"]), "call_id": call.id})
        if not said and call.event_type not in ("incident", "track_limits", "recurring_issue"):
            e["silent"].append(held_back(t, topic_list))
        if e["call"] is None or (said and not e["call"][1]):
            e["call"] = (call.id, bool(said))
    for n, v in lost.items():
        if v >= LOSS_S:
            entry(n)["lost"] = v

    out = []
    for n in sorted(by_lap):
        e = by_lap[n]
        saw = []
        if e["offs"]:
            wide = "ran wide" if e["offs"] == 1 else f"ran wide {_times(e['offs'])}"
            at = next(iter(e["at"])) if len(e["at"]) == 1 else None
            saw.append(f"{wide} at {at}" if at else wide)
        if e.get("lost") is not None:
            saw.append(f"lost {num(e['lost'], 1)} s")
        if e["points"]:
            saw.append(_plural(e["points"], "incident point"))
        first = [sentence(", ".join(saw))] if saw else []
        silent = "" if e["said"] else (e["silent"] or [NO_RULE])[0]
        out.append(
            {
                "lap": n,
                "saw": ". ".join(first + e["saw"]),
                "said": e["said"],
                "silent": silent,
                "call_id": e["call"][0] if e["call"] else None,
            }
        )
    return out


# --- after the race -------------------------------------------------------------------


def ledger(data: dict | None, lap: int | None = None, top: int = 3) -> dict | None:
    """Where the time went, against driving every lap at your best.

    ``{total, laps, best, parts: [{id, kind, name, seconds}]}``: the stop(s), lap 1, laps
    under caution, the ``top`` most expensive parts of the track, then the rest. The parts
    add up to the total. ``None`` without a clean lap.
    """
    data = data or {}
    best = best_lap(data, lap)
    if best is None:
        return None
    laps = _known(data, lap)
    total = sum(r["time_s"] - best["time_s"] for r in laps)
    parts = []

    def add(ident: str, kind: str, name: str, kinds: tuple[str, ...]) -> None:
        rows = [r for r in laps if r["kind"] in kinds]
        if rows:
            seconds = sum(r["time_s"] - best["time_s"] for r in rows)
            parts.append({"id": ident, "kind": kind, "name": name, "seconds": seconds})

    stops = len(_stops(data, lap))
    add("stop", "stop", "Pit stop" if stops <= 1 else "Pit stops", ("in", "out"))
    add("start", "start", "Lap 1", ("start",))
    add("caution", "caution", "Caution laps", ("caution",))
    costs = [
        {"id": s["id"], "kind": s["kind"], "name": segment_name(s), "seconds": sum(v.values())}
        for s, v in zip(data.get("segments") or [], _losses(data, lap).values(), strict=True)
    ]
    costs.sort(key=lambda c: -c["seconds"])
    parts += [c for c in costs[:top] if c["seconds"] >= COST_S]
    rest = total - sum(p["seconds"] for p in parts)
    parts.append({"id": "rest", "kind": "rest", "name": "The rest", "seconds": rest})
    return {
        "total": total,
        "laps": len(laps),
        "best": {"lap": best["lap"], "time": lap_time(best["time_s"])},
        "parts": parts,
    }


def _verdict(row: dict, what: str, verdict: str, tone: str) -> dict:
    return {
        "id": row["id"],
        "name": row["name"],
        "told": row["told"],
        "told_text": {0: "Never", 1: "Once", 2: "Twice"}.get(row["told"], _times(row["told"])),
        "what": what,
        "verdict": verdict,
        #: good | bad | muted
        "tone": tone,
    }


def _fuel_verdict(data: dict, row: dict) -> dict | None:
    end = _race_row(data, None)
    if not row["told"] or end is None:
        return None
    stops = _stops(data, None)
    did = f"You stopped on lap {_list([str(n) for n in stops])}" if stops else "You made no stop"
    if not end.get("finished") or not is_num(end.get("fuel_laps")):
        return _verdict(row, did, "Too early to tell", "muted")
    spare = end["fuel_laps"]
    return _verdict(row, f"{did} and finished with fuel for {num(spare, 1)} more laps", "Worked",
                    "good")


def _corner_verdict(
    data: dict, row: dict, lost: dict[int, float], topic_list: list[dict]
) -> dict | None:
    """One part of the track, by these rules in order. Only advice is judged: a fixed
    read-out ("Incident, 1 of 17") asked for nothing, so it cannot have worked.

    * Missed: ``BIG_COST_S`` or more was lost before anyone gave advice.
    * Too much talk: told ``TALK_CALLS`` times or more about something that cost less.
    * Too early to tell: fewer than ``JUDGE_LAPS`` compared laps since the last advice.
    * Worked: since the last advice no loss, no off and none of the mistakes the advice was
      about, whether or not they cost time. No change: anything else.
    """
    columns = {c["lap"] for c in row["cells"]}
    advice = [
        s
        for t in topic_list
        for s in t["said"]
        if s["subject"] == row["id"] and s["advice"] and s["lap"] in columns
    ]
    told_laps = sorted(s["lap"] for s in advice)
    if not told_laps:
        if row["cost"] < BIG_COST_S:
            return None
        quiet = "gave advice" if row["told"] else "said a word"
        return _verdict(row, f"Cost {num(row['cost'], 1)} s and nobody {quiet}", "Missed", "bad")
    first, last = told_laps[0], told_laps[-1]
    before = sum(v for n, v in lost.items() if n < first and v > 0)
    if before >= BIG_COST_S:
        return _verdict(
            row, f"{num(before, 1)} s was gone before the first advice, on lap {first}", "Missed",
            "bad",
        )
    kinds = [k for k in ISSUES if any(k in s["mistakes"] for s in advice)]
    made = repeats(data, topic_list, row["id"], kinds)
    trouble = [c["lap"] for c in row["cells"] if c["tone"] or c["lap"] in made]
    if row["told"] >= TALK_CALLS and row["cost"] < BIG_COST_S:
        again = len([n for n in trouble if n > first])
        dear = row["cost"] >= COST_S
        cost = f"It cost {num(row['cost'], 1)} s" if dear else "It cost no time in all"
        points = _plural(row["points"], "incident point")
        also = f"{' and' if dear else ', only'} {points}" if row["points"] else ""
        did = f"Went wrong on {_plural(again, 'more lap')}" if again else "Did not happen again"
        return _verdict(row, f"{did}. {cost}{also}", "Too much talk", "bad")
    after = [n for n in lost if n > last]
    if len(after) < JUDGE_LAPS:
        return _verdict(row, "Not enough laps after the last advice", "Too early to tell", "muted")
    again = [n for n in trouble if n > last]
    if not again:
        # Another mistake there does not undo the advice, but it is not "no problem" either.
        rest = repeats(data, topic_list, row["id"], [k for k in ISSUES if k not in kinds])
        fine = "No problem"
        if any(n > last and n in columns for n in rest):
            fine = "It did not happen again" if kinds else "No time lost"
        return _verdict(
            row, f"{fine} on the {_plural(len(after), 'lap')} after the last advice", "Worked",
            "good",
        )
    same = next((k for k in kinds if all(k in made.get(n, ()) for n in again)), None)
    what = ISSUES[same] if same else "Went wrong"
    return _verdict(row, f"{what} again on {_plural(len(again), 'lap')} after the last advice",
                    "No change", "bad")


def verdicts(data: dict | None, calls: list[Call] | None) -> list[dict]:
    """Did the pit wall help? One line per subject, for a finished race.

    ``[{id, name, told, told_text, what, verdict, tone}]``. ``verdict`` is Worked, No change,
    Too much talk, Missed or Too early to tell. It compares before and after; it does not
    claim that the call was the cause.
    """
    data = data or {}
    if best_lap(data) is None:
        return []
    losses = _losses(data, None)
    topic_list = topics(data, calls)
    out = []
    for row in build(data, calls)["rows"]:
        if row["kind"] == FUEL:
            found = _fuel_verdict(data, row)
        elif row["kind"] == CAR:
            found = None  # nothing measured says whether tyre advice changed anything
        else:
            found = _corner_verdict(data, row, losses[row["id"]], topic_list)
        if found:
            out.append(found)
    return out
