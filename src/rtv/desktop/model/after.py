"""After the race: the result in one line, where the time went, what to work on. Pure.

Everything is a template over the race sheet (:mod:`rtv.desktop.model.sheet`) and the run's
summary (``GET /sessions/{id}/summary``); nothing here is a model's opinion.

* :func:`headline` "P10 to P5, with 15 seconds left in the corners", and the line under it.
* :func:`where` the parts of the "Where N seconds went" bar, with their colours' tones.
* :func:`work_on` the most expensive parts of the track, and whether it was one mistake, a
  few, or a little on every lap: those need different practice.
* :func:`helped` the "Did the pit wall help?" lines, the parts nobody spoke about as one.
"""

from __future__ import annotations

from statistics import median
from typing import Any

from . import calls as cm
from . import sheet as race_sheet
from .format import is_num, lap_time, num
from .sheet import COST_S, LOSS_S, _list, _plural

#: Laps that cost ``LOSS_S`` or more hold at least this share of a part's loss: mistakes.
MISTAKE_SHARE = 0.8
#: At least this share of the laps lost something: it is a habit, not a mistake.
HABIT_SHARE = 0.7
#: A lap that lost at least this much counts towards the habit (s).
HABIT_S = 0.05
#: Parts of the track the time is shown for by name.
TOP = 3


def _place(value: Any) -> str | None:
    return f"P{int(value)}" if is_num(value) and value >= 1 else None


def _positions(data: dict, summary: dict) -> tuple[str | None, str | None]:
    """Start and finish; the sheet's first and last lap when there is no summary."""
    race = [r for r in data.get("race") or [] if _place(r.get("position"))]
    start = _place(summary.get("start_position"))
    end = _place(summary.get("finish_position"))
    if race:
        start = start or _place(race[0]["position"])
        end = end or _place(race[-1]["position"])
    return start, end


def finished(data: dict | None) -> bool:
    """Whether the run saw the flag; true for a session without a run (nothing to wait for)."""
    race = (data or {}).get("race") or []
    return not race or bool(race[-1].get("finished"))


def headline(data: dict | None, summary: dict | None = None) -> tuple[str, str]:
    """The result in one line, and the facts under it."""
    data, summary = data or {}, summary or {}
    book = race_sheet.ledger(data)
    start, end = _positions(data, summary)
    if start and end:
        result = f"{start} to {end}" if start != end else f"Started and finished {end}"
    else:
        result = end or ""
    if result and not finished(data):
        result += " so far"
    if book is None:
        return result or "No clean lap yet", "There is no clean lap to compare the others with."
    left = sum(p["seconds"] for p in book["parts"] if p["kind"] in ("corner", "run", "rest"))
    seconds = _plural(int(left + 0.5), "second") if left >= 1 else "less than a second"
    line = f"{result}, with {seconds} left in the corners" if result else (
        f"{seconds[0].upper()}{seconds[1:]} left in the corners"
    )
    facts = [f"Best lap {book['best']['time']} on lap {book['best']['lap']}"]
    clean = [r["time_s"] for r in data.get("laps") or [] if r["kind"] == "clean"]
    if len(clean) >= 3:
        facts.append(f"typical lap {lap_time(median(clean))}")
    points = summary.get("incidents")
    if is_num(points):
        facts.append(_plural(int(points), "incident point") if points else "no incident points")
    used = summary.get("fuel_used_l")
    if is_num(used) and used > 0:
        facts.append(f"{num(used, 0)} litres of fuel used")
    return line, ", ".join(facts) + "."


def where(data: dict | None) -> dict | None:
    """The bar: ``{title, text, parts: [{id, name, seconds, value, tone}]}``.

    ``tone`` is ``stop`` or ``start`` for time the driver could not win back by driving
    better, ``bad`` for time in the corners.
    """
    book = race_sheet.ledger(data, top=TOP)
    if book is None:
        return None
    tones = {"stop": "stop", "start": "start", "caution": "start"}
    parts = [
        {
            "id": p["id"],
            "name": p["name"],
            "seconds": p["seconds"],
            "value": num(p["seconds"], 1),
            "tone": tones.get(p["kind"], "bad"),
        }
        for p in book["parts"]
        if p["seconds"] >= 0.05  # "the rest" can come out at nothing, or on the good side
    ]
    return {
        "title": f"Where {_plural(int(book['total'] + 0.5), 'second')} went",
        "text": f"Compared with driving all {book['laps']} laps at your best, "
        f"{book['best']['time']}. Orange is time you can win back.",
        "parts": parts,
    }


def _pattern(lost: dict[int, float], cost: float) -> str:
    """One mistake, a few, or a little on every lap."""
    gains = [v for v in lost.values() if v > 0]
    big = {n: v for n, v in lost.items() if v >= LOSS_S}
    worst = sum(big.values())
    share = worst / sum(gains) if gains else 0
    laps = _list([str(n) for n in sorted(big)]) if big else ""
    others = sorted(v for n, v in lost.items() if n not in big)
    if big and share >= MISTAKE_SHARE:
        if len(big) == 1:
            return f"One lap cost nearly all of it: lap {laps}. The others were fine."
        return f"{_number(len(big))} laps cost nearly all of it: {laps}."
    habit = [v for v in others if v >= HABIT_S]
    middle = num(median(habit), 1) if habit else ""
    often = len(habit) >= HABIT_SHARE * len(others) if others else False
    if big:
        on = "laps" if len(big) > 1 else "lap"
        if worst > cost:  # quicker than the best lap there on some of the others
            return (
                f"{on.capitalize()} {laps} cost {num(worst, 1)} s. You won some of it back on "
                "other laps."
            )
        text = f"{num(worst, 1)} of it on {on} {laps}."
        if often and middle != "0.0":
            return f"{text} Most other laps lose about {middle}."
        return text
    if often and middle != "0.0":
        return (
            f"No big mistake, but about {middle} lost nearly every lap. This one is practice, "
            "not errors."
        )
    return "No big mistake. It went a little at a time."


def _number(n: int) -> str:
    words = ("No", "One", "Two", "Three", "Four", "Five", "Six")
    return words[n] if n < len(words) else str(n)


def _often(n: int) -> str:
    return {1: "once", 2: "twice"}.get(n, f"{n} times")


def work_on(data: dict | None, calls: list | None, limit: int = TOP) -> list[dict]:
    """The most expensive parts of the track: ``[{id, name, cost, text}]``."""
    data = data or {}
    if race_sheet.best_lap(data) is None:
        return []
    losses = race_sheet._losses(data, None)
    sheet = race_sheet.build(data, calls)
    rows = {r["id"]: r for r in sheet["rows"]}
    costs = [(r["id"], r["name"], r["cost"]) for r in (*sheet["rows"], *sheet["quiet"])
             if r.get("cost") is not None]
    out = []
    for ident, name, cost in sorted(costs, key=lambda c: -c[2])[:limit]:
        if cost < COST_S:
            continue
        text = _pattern(losses[ident], cost)
        row = rows.get(ident) or {}
        also = []
        if row.get("offs"):
            at = f" at {row['off_place']}" if row["off_place"] else ""
            also.append(f"ran wide {_often(row['offs'])}{at}")
        if row.get("points"):
            also.append(f"took {_plural(row['points'], 'incident point')}")
        if also:
            text += f" You also {' and '.join(also)}."
        out.append({"id": ident, "name": name, "cost": f"{num(cost, 1)} s", "text": text})
    return out


def lap_to_open(data: dict | None, calls: list | None, segment_id: str) -> int | None:
    """The lap that explains a part of the track best: the worst one, else the last off."""
    lost = race_sheet._losses(data or {}, None).get(segment_id) or {}
    worst = max(lost, key=lambda n: (lost[n], -n), default=None)
    if worst is not None and lost[worst] >= COST_S:
        return worst
    row = next((r for r in race_sheet.build(data, calls)["rows"] if r["id"] == segment_id), None)
    offs = [c["lap"] for c in (row or {}).get("cells") or [] if c["tone"] == "off"]
    return offs[-1] if offs else worst


def helped(data: dict | None, calls: list | None) -> dict:
    """``{rows: [verdict], note}``: per subject, then the ones nobody spoke about as one."""
    if not calls:
        return {"rows": [], "note": "The pit wall was not on for this race."}
    found = race_sheet.verdicts(data, calls)
    spoken = [v for v in found if v["told"]]
    silent = [v for v in found if not v["told"]]
    if len(silent) > 1:
        costs = {r["id"]: r["cost"] for r in race_sheet.build(data, calls)["rows"]}
        names = [f"{v['name']} ({num(costs[v['id']], 1)} s)" for v in silent]
        silent = [
            {
                "id": None,
                "name": _plural(len(silent), "more place"),
                "told": 0,
                "told_text": "Never",
                "what": f"Nobody said a word about {_list(names)}",
                "verdict": "Missed",
                "tone": "bad",
            }
        ]
    s = cm.summary(calls)
    note = f"{_plural(s['on_air'], 'call')} on the radio"
    if s["late"]:
        note += f", {s['late']} of them late"
    if s["fixed"]:
        note += f". The fact check stopped {_plural(s['fixed'], 'wrong draft')} from "
        note += "being said"
    return {"rows": spoken + silent, "note": f"{note}."}


def race_label(session: dict | None) -> str:
    """One session in the list of races: track, then when it was driven or imported."""
    s = session or {}
    when = str(s.get("started_at") or "")[:16].replace("T", " ")
    return ", ".join(p for p in (s.get("track_name") or "Unknown track", when) if p)
