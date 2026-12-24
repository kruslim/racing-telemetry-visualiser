"""One corner: the server's study of it (``GET /sessions/{id}/corner-study``) as shown. Pure.

The sentences and the traces are the server's (:mod:`rtv.coaching.corner_study`). This module
joins them to the race sheet's row, which knows where the car ran wide, and lays out the axis
and the strip of laps.
"""

from __future__ import annotations

from typing import Any

from .format import is_num, num
from .sheet import LOSS_S

#: Distances between the marks on the axis tried in turn until few enough fit (m).
STEPS_M = (100, 200, 250, 500, 1000, 2000)
MAX_TICKS = 6


def words(study: dict, row: dict | None = None) -> tuple[str, str]:
    """The headline and the sentence under it.

    A lap that ran wide without losing time is a mistake that the clock does not show, so it
    is said first.
    """
    cell = _cell(row, study.get("lap"))
    cause = study.get("cause")
    if cell and cell["offs"] and cause in ("none", "best", "not_compared"):
        rest = "It cost no time." if cause == "none" else study["what"]
        return (
            f"{study['name']}: you ran wide",
            f"You left the track here on lap {study['lap']}. {rest}",
        )
    return study["headline"], study["what"]


def _cell(row: dict | None, lap: Any) -> dict | None:
    found = next((c for c in (row or {}).get("cells") or [] if c["lap"] == lap), None)
    return None if found is None else {**found, "offs": found["tone"] == "off"}


def lap_bars(study: dict, row: dict | None = None) -> list[dict]:
    """The slowest speed on each lap: ``[{lap, value, size, bad, off, chosen, best, tip}]``."""
    laps = study.get("laps") or []
    top = max((r["slowest_kmh"] for r in laps), default=0) or 1
    out = []
    for r in laps:
        cell = _cell(row, r["lap"])
        off = bool(cell and cell["offs"])
        lost = r.get("lost_s")
        bad = is_num(lost) and lost >= LOSS_S
        tip = f"Lap {r['lap']}: slowest {r['slowest_kmh']} km/h"
        if bad:
            tip += f", {num(lost, 1)} s lost"
        if off:
            tip += ", ran wide"
        out.append(
            {
                "lap": r["lap"],
                "value": str(r["slowest_kmh"]),
                "size": r["slowest_kmh"] / top,
                "bad": bad,
                "off": off,
                "chosen": r["lap"] == study.get("lap"),
                "best": r["lap"] == study.get("best_lap"),
                "tip": tip,
            }
        )
    return out


def ticks(study: dict) -> list[dict]:
    """Marks on the distance axis: ``[{x, text}]``, one of them at zero."""
    xs = study.get("x_m") or []
    if len(xs) < 2:
        return []
    low, high = xs[0], xs[-1]
    step = next((s for s in STEPS_M if (high - low) / s <= MAX_TICKS), STEPS_M[-1])
    corner = (study.get("segment") or {}).get("kind") == "corner"
    out = []
    for i in range(int(low // step), int(high // step) + 1):
        x = i * step
        if not low <= x <= high:
            continue
        if x == 0:
            text = study.get("zero") or "0"
        elif corner:
            text = f"{abs(x)} m {'before' if x < 0 else 'after'}"
        else:
            text = f"{abs(x)} m{' before' if x < 0 else ''}"
        out.append({"x": x, "text": text})
    return out


def speed_ticks(study: dict) -> list[int]:
    """Round speeds inside the range driven, four to seven of them."""
    values = [v for t in (study.get("traces") or {}).values() for v in t.get("speed") or []]
    if not values:
        return []
    low, high = min(values), max(values)
    step = next((s for s in (10, 25, 50) if (high - low) / s <= 6), 50)
    first = int(-(-low // step))
    return [i * step for i in range(first, int(high // step) + 1)]


def reading(study: dict, index: int) -> str:
    """Both laps at one point of the axis, in words: what the cursor shows."""
    x = study["x_m"][index]
    corner = (study.get("segment") or {}).get("kind") == "corner"
    if corner:
        at = f"{num(abs(x), 0)} m {'before' if x < 0 else 'after'} the slowest point"
    else:
        at = f"{num(abs(x), 0)} m {'before the run' if x < 0 else 'into the run'}"
    parts = [at]
    same = study["lap"] == study["best_lap"]
    for key, lap in (("lap", study["lap"]), ("best", study["best_lap"])):
        if key == "best" and same:
            continue
        t = study["traces"][key]
        text = f"lap {lap}: {num(t['speed'][index], 0)} km/h"
        if t.get("brake"):
            text += f", brake {num(t['brake'][index], 0)}%"
        if t.get("throttle"):
            text += f", throttle {num(t['throttle'][index], 0)}%"
        parts.append(text)
    return "   ".join(p[0].upper() + p[1:] for p in parts)


def index_at(study: dict, session_time: float) -> int | None:
    """The point of the axis the car had reached at a session time; ``None`` past the end."""
    clock = study.get("clock") or []
    if not clock or session_time > clock[-1]:
        return None
    return next((i for i, t in enumerate(clock) if t >= session_time), None)


def video_state(video: dict | None, study: dict | None) -> tuple[str, str]:
    """``(state, text)`` of the video card: none | unsynced | outside | ready."""
    from . import vision

    if not video:
        return "none", "None for this race. Add one and it plays in step with these lines."
    if not vision.is_synced(video):
        return "unsynced", "The video is not lined up with the race yet."
    clock = (study or {}).get("clock") or []
    if not clock:
        return "outside", "This recording has no clock to play the video by."
    if None in (vision.to_video(video, clock[0]), vision.to_video(video, clock[-1])):
        return "outside", f"The video does not cover lap {(study or {}).get('lap')}."
    return "ready", ""
