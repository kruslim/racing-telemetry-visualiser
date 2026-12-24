"""The Debrief board: what to work on after a race, from the debrief inputs alone.

The December 2026 redesign's Debrief screen answers one question: "what do I work on?".
:func:`board` reads the inputs the debrief already builds (:func:`build_inputs`: the
summary, the laps, the journal's events and the Layer-1 findings of every clean lap
against the best one) and picks, by fixed rules, the three things the screen leads with:

1. **Most repeated**: the corner of the session map where the driver went off most
   (offs plus incidents), with what the lap comparison says about it.
2. **Biggest time loss**: the corner that lost the most time over the race in the
   Layer-1 lap comparison (``findings.recurring``), skipping the corner already named.
3. **Keep doing**: a later stint that was steadier or quicker than the first; else how
   many laps sat close to the best one.

Every sentence is a template filled with figures of the inputs; there is no model, no
network and nothing invented. It also returns the header figures, one bar per lap and the
offs per corner, so a client draws the board without recomputing a rule.
"""

from __future__ import annotations

from collections import defaultdict
from typing import Any

from rtv.tracks.naming import corner_title

#: Bumped when the board changes shape.
BOARD_SCHEMA = 1
#: Journal events that put the car off the track.
OFF_TYPES = ("offtrack",)
INCIDENT_TYPES = ("incident",)
#: A later stint counts as steadier when its spread is at least this much lower.
STEADIER_BY = 0.8
#: A later stint counts as quicker when its typical lap is this much lower (s).
QUICKER_BY_S = 0.2
#: "Close to your best": within this many seconds.
CLOSE_S = 0.5


def _r(value: Any, nd: int = 3) -> Any:
    return round(float(value), nd) if isinstance(value, int | float) else None


def lap_clock(seconds: Any) -> str:
    """``140.618`` -> ``2:20.618`` (the way the desktop prints a lap time)."""
    if not isinstance(seconds, int | float):
        return "n/a"
    minutes, rest = divmod(float(seconds), 60)
    return f"{int(minutes)}:{rest:06.3f}"


def _seconds(value: float, nd: int = 1) -> str:
    return f"{value:.{nd}f} s"


def _join(items: list[str]) -> str:
    if len(items) <= 1:
        return "".join(items)
    return ", ".join(items[:-1]) + " and " + items[-1]


def _times(n: int) -> str:
    return {1: "once", 2: "twice"}.get(n, f"{n} times")


def _plural(n: int, word: str) -> str:
    return f"{n} {word}{'' if n == 1 else 's'}"


def driver_reason(text: str | None) -> str | None:
    """A Layer-1 diagnostic in the driver's words ("ref" is your best lap)."""
    if not text:
        return None
    out = text.replace(" than ref", " than on your best lap")
    out = out.replace(" vs reference", " vs your best lap")
    return out[:1].lower() + out[1:]


def _on_map(event: dict[str, Any]) -> bool:
    """An event at a known place: a corner of the settled map, or a stretch between two."""
    return bool(event.get("corner")) and not event.get("provisional")


def offs_by_corner(events: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Offs and incidents per corner of the session map, most first."""
    rows: dict[str, dict[str, Any]] = {}
    for e in events:
        etype = e.get("type")
        if etype not in OFF_TYPES + INCIDENT_TYPES or not _on_map(e):
            continue
        row = rows.setdefault(
            e["corner"],
            {
                "corner": e["corner"],
                "name": e.get("name"),
                "near": e.get("near"),
                "offs": 0,
                "incidents": 0,
                "off_laps": [],
                "incident_laps": [],
            },
        )
        row["name"] = row["name"] or e.get("name")
        key = "offs" if etype in OFF_TYPES else "incidents"
        row[key] += 1
        if isinstance(e.get("lap"), int):
            row["off_laps" if key == "offs" else "incident_laps"].append(e["lap"])
    return sorted(
        rows.values(), key=lambda r: (-(r["offs"] + r["incidents"]), -r["incidents"], r["corner"])
    )


def _lap_list(laps: list[int]) -> str:
    unique = sorted(set(laps))
    return ("lap " if len(unique) == 1 else "laps ") + _join([str(n) for n in unique])


def _most_repeated(
    offs: list[dict[str, Any]], recurring: dict[str, dict[str, Any]]
) -> dict[str, Any] | None:
    if not offs:
        return None
    top = offs[0]
    corner, name = top["corner"], top.get("name")
    parts = []
    if top["offs"]:
        parts.append(f"You went off here {_times(top['offs'])} ({_lap_list(top['off_laps'])}).")
    if top["incidents"]:
        parts.append(
            f"{_plural(top['incidents'], 'incident').capitalize()} came from here "
            f"({_lap_list(top['incident_laps'])})."
        )
    rec = recurring.get(corner)
    if rec and rec.get("top_reason"):
        parts.append(
            f"The lap comparison finds you lost time here on {_plural(rec['laps_losing'], 'lap')}, "
            f"most often with {driver_reason(rec['top_reason'])}."
        )
    parts.append("Staying on the track here is the first thing to fix.")
    meta = [_plural(top["offs"], "off")] if top["offs"] else []
    if top["incidents"]:
        meta.append(_plural(top["incidents"], "incident"))
    return {
        "kind": "most_repeated",
        "label": "Most repeated",
        "corner": corner,
        "name": name,
        "title": corner_title(corner, name, top.get("near")),
        "meta": " · ".join(meta),
        "body": " ".join(parts),
        "source": "From the race events (offs and incidents the race engine saw).",
        # The lap to open: the comparison's worst lap here, else the last lap with an off.
        "lap": (rec or {}).get("worst_lap")
        or max(top["off_laps"] + top["incident_laps"], default=None),
        "offs": top["offs"],
        "incidents": top["incidents"],
    }


def _time_loss(
    recurring: list[dict[str, Any]],
    offs: list[dict[str, Any]],
    compared: int,
    skip: str | None,
) -> dict[str, Any] | None:
    rows = [r for r in recurring if r.get("corner") != skip and r.get("total_loss_s")]
    if not rows:
        return None
    top = max(rows, key=lambda r: r["total_loss_s"])
    corner, name = top["corner"], top.get("name")
    parts = [
        f"You lost time here on {top['laps_losing']} of {compared} laps, "
        f"{_seconds(top['mean_loss_s'], 2)} each on average and "
        f"{_seconds(top['total_loss_s'])} over the race."
    ]
    if top.get("top_reason"):
        parts.append(f"Most often: {driver_reason(top['top_reason'])}.")
    parts.append(f"The worst was lap {top['worst_lap']}, {_seconds(top['worst_loss_s'], 2)} down.")
    off = next((o for o in offs if o["corner"] == corner), None)
    if off and off["offs"]:
        tail = ""
        if off["incidents"]:
            incidents = _plural(off["incidents"], "incident")
            tail = f", with {incidents} ({_lap_list(off['incident_laps'])})"
        parts.append(f"You also went off here {_times(off['offs'])}{tail}.")
    return {
        "kind": "time_loss",
        "label": "Biggest time loss",
        "corner": corner,
        "name": name,
        "title": corner_title(corner, name, top.get("near")),
        "meta": f"{_seconds(top['total_loss_s'])} over the race",
        "body": " ".join(parts),
        "source": "From the lap comparison against your best lap (rule-based, no AI).",
        "lap": top.get("worst_lap"),
        "total_loss_s": top["total_loss_s"],
    }


def _keep_doing(
    result: dict[str, Any], stints: list[dict[str, Any]], laps: list[dict[str, Any]]
) -> dict[str, Any] | None:
    usable = [
        s
        for s in stints
        if (s.get("clean_laps") or 0) >= 2
        and isinstance(s.get("stdev_time"), int | float)
        and isinstance(s.get("median_time"), int | float)
    ]
    if len(usable) >= 2:
        first, last = usable[0], usable[-1]
        steadier = last["stdev_time"] <= first["stdev_time"] * STEADIER_BY
        quicker = first["median_time"] - last["median_time"] >= QUICKER_BY_S
        if steadier or quicker:
            ratio = first["stdev_time"] / last["stdev_time"] if last["stdev_time"] else None
            if steadier and ratio and ratio >= 1.8:
                how = "twice as steady" if ratio < 2.5 else f"{ratio:.0f} times as steady"
            elif steadier:
                how = "steadier"
            else:
                how = "quicker"
            parts = []
            if steadier:
                parts.append(
                    f"Lap-to-lap spread fell from {_seconds(first['stdev_time'])} in stint "
                    f"{first['stint']} to {_seconds(last['stdev_time'])} in stint {last['stint']}"
                )
            gap = first["median_time"] - last["median_time"]
            typical = (
                f"a typical lap {_seconds(abs(gap))} {'quicker' if gap > 0 else 'slower'} "
                f"({lap_clock(last['median_time'])} vs {lap_clock(first['median_time'])})"
            )
            if parts:
                parts[0] += f", with {typical}." if gap > 0 else f"; {typical}."
            else:
                parts.append(f"Stint {last['stint']} had {typical}.")
            spans = " · ".join(
                f"stint {s['stint']}: laps {s['from_lap']}–{s['to_lap']}" for s in usable
            )
            return {
                "kind": "keep_doing",
                "label": "Keep doing",
                "corner": None,
                "name": None,
                "title": f"Stint {last['stint']} was {how}",
                "meta": "after the stop" if result.get("pit_stops") else "",
                "body": " ".join(parts),
                "source": spans[:1].upper() + spans[1:] + ".",
                "lap": None,
            }
    best = result.get("best_time")
    clean = [
        lap for lap in laps if lap.get("clean") and isinstance(lap.get("to_best_s"), int | float)
    ]
    if not isinstance(best, int | float) or len(clean) < 2:
        return None
    close = [lap for lap in clean if lap["to_best_s"] <= CLOSE_S]
    return {
        "kind": "keep_doing",
        "label": "Keep doing",
        "corner": None,
        "name": None,
        "title": f"Your best lap: {lap_clock(best)}",
        "meta": f"lap {result.get('best_lap')}",
        "body": (
            f"{len(close)} of your {len(clean)} clean laps were within {_seconds(CLOSE_S)} of it."
        ),
        "source": "From your lap times.",
        "lap": result.get("best_lap"),
    }


def _stop(laps: list[dict[str, Any]], fuel: dict[str, Any], pit_stops: Any) -> dict | None:
    in_laps = [lap["lap"] for lap in laps if lap.get("in_lap")]
    if not in_laps and not pit_stops:
        return None
    return {
        "count": pit_stops if isinstance(pit_stops, int) else len(in_laps),
        "laps": in_laps,
        "fuel_added_l": _r(fuel.get("added_l"), 1),
    }


def board(inputs: dict[str, Any], deterministic: dict[str, Any]) -> dict[str, Any]:
    """The Debrief board of one run: header, three things to work on, lap bars, offs.

    ``inputs`` is :func:`rtv.debrief.inputs.build_inputs`; ``deterministic`` is
    :func:`rtv.debrief.service.deterministic_half` of it.
    """
    result = dict(deterministic.get("result") or {})
    laps = deterministic.get("laps") or []
    events = inputs.get("events") or []
    findings = inputs.get("findings") or {}
    recurring = [r for r in findings.get("recurring") or [] if r.get("laps_losing", 0) >= 2]
    by_corner = {r["corner"]: r for r in recurring}
    offs = offs_by_corner(events)
    # Runs recorded before events carried ``near``: the lap findings know the corner's.
    nears = {c["label"]: c.get("near") for c in findings.get("corners") or [] if c.get("label")}
    for row in offs:
        row["near"] = row["near"] or nears.get(row["corner"])
    reference = findings.get("reference_lap")
    compared = len(findings.get("laps") or [])

    per_lap: dict[int, dict[str, int]] = defaultdict(lambda: {"offs": 0, "incidents": 0})
    for e in events:
        if isinstance(e.get("lap"), int):
            if e.get("type") in OFF_TYPES:
                per_lap[e["lap"]]["offs"] += 1
            elif e.get("type") in INCIDENT_TYPES:
                per_lap[e["lap"]]["incidents"] += 1
    best = result.get("best_lap")
    best_time = result.get("best_time")
    bars = []
    # A lap with no time (the unfinished last segment) is not a bar.
    timed = [lap for lap in laps if isinstance(lap.get("lap_time_s"), int | float)]
    for i, lap in enumerate(timed):
        tag = None
        if lap.get("in_lap"):
            tag = "in"
        elif lap.get("out_lap"):
            tag = "out"
        elif i == 0 and lap.get("lap") == 1:
            tag = "start"
        elif lap.get("lap") == best:
            tag = "best"
        bars.append(
            {
                "lap": lap.get("lap"),
                "lap_time_s": lap.get("lap_time_s"),
                "to_best_s": lap.get("to_best_s"),
                # Every timed lap against the best, in and out laps too (the bar height).
                "delta_s": (
                    _r(lap["lap_time_s"] - best_time)
                    if isinstance(best_time, int | float)
                    else None
                ),
                "clean": bool(lap.get("clean")),
                "tag": tag,
                "offs": per_lap[lap.get("lap")]["offs"] if isinstance(lap.get("lap"), int) else 0,
                "incidents": (
                    per_lap[lap.get("lap")]["incidents"] if isinstance(lap.get("lap"), int) else 0
                ),
                "compared": any(t.get("lap") == lap.get("lap") for t in findings.get("laps") or []),
            }
        )

    first = _most_repeated(offs, by_corner)
    second = _time_loss(recurring, offs, compared, first["corner"] if first else None)
    if first is None and second is not None:
        # No offs on the map: the second biggest time loss takes the first slot.
        first, second = second, _time_loss(recurring, offs, compared, second["corner"])
    third = _keep_doing(result, deterministic.get("stints") or [], laps)
    focus = [item for item in (first, second, third) if item]

    # The lap the corner table opens on: where the biggest time loss was worst.
    loss = next((f for f in focus if f["kind"] == "time_loss"), None)
    compare_lap = loss["lap"] if loss else None
    if compare_lap is None:
        worst = max(
            (t for t in findings.get("laps") or [] if isinstance(t.get("net_lap_s"), int | float)),
            key=lambda t: t["net_lap_s"],
            default=None,
        )
        compare_lap = worst["lap"] if worst else None

    offs_total = sum(per_lap[n]["offs"] for n in list(per_lap))
    return {
        "schema": BOARD_SCHEMA,
        "session_type": (inputs.get("run") or {}).get("session_type"),
        "result": {
            **result,
            "offs": offs_total,
            "stop": _stop(laps, deterministic.get("fuel") or {}, result.get("pit_stops")),
        },
        "focus": focus,
        "laps": bars,
        "offs_by_corner": offs,
        "reference_lap": reference,
        "compare_lap": compare_lap,
        "corner_names": inputs.get("corner_names") or {},
        "notes": deterministic.get("notes") or [],
    }
