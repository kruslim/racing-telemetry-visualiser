"""The race sheet: what every lap lost in every part of the track, over a whole race.

``lap_findings`` compares two laps in depth. The race sheet needs the opposite: one
plain figure per stretch of track for *every* lap, so a screen can show problems as rows
and laps as columns. This module cuts the lap into segments and times them:

* :func:`segments` derives the cut from the session's own corner map and the speed trace
  of the lap that map was built on. A corner owns the track from where the car starts
  slowing for it to where it starts slowing for the next one. When the next corner is
  far away, a corner keeps the first :data:`EXIT_M` metres after its apex and the rest is
  a stretch of its own ("Run to Les Combes"), so time lost up a long hill or in a
  flat-out bend is not blamed on the corner behind it.
* The segments cover the lap exactly once, so a lap's segment times add up to its lap
  time and the losses add up to the lap's gap to the best lap. Nothing is hidden and
  nothing is counted twice.
* Only laps that can be compared are timed. Lap 1 (the start), in-laps, out-laps, laps
  under a caution and partial laps are listed with their ``kind`` and no split.

:meth:`RaceSheetService.sheet` adds one row per lap from the race journal (position, fuel,
pit window, the planned stop) when the session has one. It sends times, not losses: what a
lap lost depends on the best lap *so far*, which the view model works out for the lap it
shows (``rtv.desktop.model.sheet`` and ``frontend/js/shared/sheet-model.js``).

Deterministic: no model call and nothing invented.
"""

from __future__ import annotations

from collections.abc import Iterable
from pathlib import Path
from typing import Any

import numpy as np

from rtv.coaching.features import PACE_LIMIT, CoachingService, comparable_laps
from rtv.store import journal
from rtv.store.repository import Repository
from rtv.tracks.service import session_reference

#: Bumped when the payload changes shape.
SHEET_SCHEMA = 1
#: Resample buckets per lap; the corner map uses the same grid.
GRID = 1500
#: A run to the next corner longer than this (apex to braking point, m) is split.
LONG_RUN_M = 1000.0
#: How much track after its apex a corner keeps when the run behind it is split (m).
EXIT_M = 600.0
#: The car counts as slowing once it is this far below its top speed on the run (m/s).
SLOWING_MS = 1.0
#: A lap with more of its distance missing than this is not timed.
MAX_MISSING = 0.02


def _slowing_from(speed: np.ndarray, start: int, apex: int) -> int:
    """The last bucket before ``apex`` where the car was still at its top speed of the run."""
    if apex <= start:
        return apex
    run = speed[start:apex]
    fast = np.nonzero(run >= run.max() - SLOWING_MS)[0]
    return start + int(fast[-1])


def segments(
    corners: list[dict[str, Any]], speed: np.ndarray, lap_length_m: float
) -> list[dict[str, Any]]:
    """The lap cut into corners and long runs: ``[{id, kind, label, name, near, from, to}]``.

    ``corners`` is the session corner map (``label``, ``name``, ``near``, ``lap_dist_pct``),
    ``speed`` one lap resampled on lap distance (m/s). ``kind`` is ``corner`` or ``run``; a
    run carries the names of the corner it leads to, or none for the run to the line. ``from``
    and ``to`` are lap fractions; the segments are in lap order and leave no gap.
    """
    grid = speed.size
    ordered = sorted(corners, key=lambda c: c["lap_dist_pct"])
    if not ordered or grid == 0 or lap_length_m <= 0:
        return []
    apexes = [min(grid - 1, int(c["lap_dist_pct"] * grid)) for c in ordered]
    slowing = [
        _slowing_from(speed, apexes[i - 1] if i else 0, apex) for i, apex in enumerate(apexes)
    ]
    out: list[dict[str, Any]] = []

    def add(kind: str, corner: dict[str, Any] | None, end: float) -> None:
        start = out[-1]["to"] if out else 0.0
        if end <= start:
            return
        label = corner["label"] if corner else None
        out.append(
            {
                "id": label if kind == "corner" else f"to-{label or 'line'}",
                "kind": kind,
                "label": label,
                "name": corner.get("name") if corner else None,
                "near": corner.get("near") if corner else None,
                "from": round(start, 5),
                "to": round(end, 5),
            }
        )

    if slowing[0] / grid * lap_length_m > LONG_RUN_M:
        add("run", ordered[0], slowing[0] / grid)
    for i, corner in enumerate(ordered):
        last = i + 1 == len(ordered)
        end = 1.0 if last else slowing[i + 1] / grid
        apex = apexes[i] / grid
        if (end - apex) * lap_length_m > LONG_RUN_M:
            add("corner", corner, apex + EXIT_M / lap_length_m)
            add("run", None if last else ordered[i + 1], end)
        else:
            add("corner", corner, end)
    return out


def split_times(
    times: list[float | None], cuts: list[float], start_s: float, lap_time: float
) -> list[float] | None:
    """Seconds spent between each pair of ``cuts`` (lap fractions from 0 to 1).

    ``times`` is the session clock resampled on lap distance. The first and last cut use the
    lap's own start and lap time, so the split adds up to the lap time exactly. ``None`` when
    too much of the lap has no samples.
    """
    n = len(times)
    have = [i for i, t in enumerate(times) if t is not None]
    if len(have) < 2 or 1 - len(have) / n > MAX_MISSING:
        return None
    x = (np.array(have) + 0.5) / n
    y = np.array([times[i] for i in have], dtype=float) - start_s
    at = np.interp(cuts, np.r_[0.0, x, 1.0], np.r_[0.0, y, lap_time])
    return [round(float(v), 3) for v in np.diff(at)]


def _laps_total(lap: int, pct: Any, to_go: Any) -> int | None:
    """How many laps the race will have, from where the car is and the laps still to run."""
    if not isinstance(pct, int | float) or not isinstance(to_go, int | float) or to_go <= 0:
        return None
    return max(lap, round(lap - 1 + pct + to_go))


def race_rows(records: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    """The race as it stood at the end of each lap, from the journal's state snapshots.

    ``window`` is the ``[earliest, latest]`` lap for a stop and ``stop_lap`` the planned one;
    both are ``None`` when no stop is needed. ``finished`` marks a snapshot taken after the
    car crossed the line at the flag; the finishing lap's own row is the one before it.
    ``laps_total`` is the projected length of the race.
    """
    rows: dict[int, dict[str, Any]] = {}
    for rec in records:
        if rec.get("kind") != "state":
            continue
        state = rec.get("data") or {}
        player = state.get("player") or {}
        lap = player.get("lap")
        if not isinstance(lap, int) or lap < 1:
            continue
        fuel = state.get("fuel") or {}
        plan = state.get("plan") or {}

        def planned(name: str, plan: dict = plan) -> Any:
            return (plan.get(name) or {}).get("value")

        stops = planned("stop_count")
        stop_lap = planned("next_stop_lap") if stops != 0 else None
        window = [fuel.get("pit_window_earliest_lap"), fuel.get("pit_window_latest_lap")]
        rows[lap] = {
            "lap": lap,
            "position": player.get("class_position") or player.get("position"),
            "incidents": player.get("incidents"),
            "fuel_laps": fuel.get("laps_remaining"),
            "window": window if stop_lap is not None and None not in window else None,
            "stop_lap": stop_lap,
            "stops_left": stops,
            "fuel_to_add_l": planned("fuel_to_add_l") if stop_lap is not None else None,
            "laps_total": _laps_total(lap, player.get("lap_dist_pct"), fuel.get("laps_to_finish")),
            "finished": bool((state.get("lifecycle") or {}).get("player_finished")),
        }
    return [rows[lap] for lap in sorted(rows)]


def lap_kinds(laps: list[dict[str, Any]], yellow: set[int]) -> dict[int, str]:
    """``start | in | out | partial | caution | clean`` per lap; only ``clean`` is compared.

    A yellow alone is not a caution (one corner's marshals can wave it): the lap must also
    be slower than :data:`~rtv.coaching.features.PACE_LIMIT` times the best one.
    """
    clean = {r["lap"] for r in comparable_laps(laps)}
    best = min((r["lap_time"] for r in laps if r["lap"] in clean), default=0.0)
    out: dict[int, str] = {}
    for r in laps:
        lap = r["lap"]
        if r.get("is_in_lap"):
            out[lap] = "in"
        elif r.get("is_out_lap"):
            out[lap] = "out"
        elif not r.get("is_valid") or not r.get("lap_time"):
            out[lap] = "partial"
        elif lap not in clean:
            out[lap] = "start"
        elif lap in yellow and r["lap_time"] > best * PACE_LIMIT:
            out[lap] = "caution"
        else:
            out[lap] = "clean"
    return out


def yellow_laps(records: Iterable[dict[str, Any]]) -> set[int]:
    """Laps with a yellow or red flag shown at any time."""
    out: set[int] = set()
    for rec in records:
        if rec.get("kind") != "state":
            continue
        state = rec.get("data") or {}
        if (state.get("flags") or {}).get("phase") in ("yellow", "red"):
            lap = (state.get("player") or {}).get("lap")
            if isinstance(lap, int):
                out.add(lap)
    return out


def car_name(info: dict[str, Any] | None) -> str | None:
    """The driver's car as iRacing prints it ("Audi R8 LMS EVO II GT3")."""
    drivers = (info or {}).get("DriverInfo") or {}
    index = drivers.get("DriverCarIdx")
    for d in drivers.get("Drivers") or []:
        if isinstance(d, dict) and d.get("CarIdx") == index:
            return d.get("CarScreenName") or None
    return None


class RaceSheetService:
    """Builds and caches race sheets. Finished laps never change, so their splits are kept."""

    def __init__(self, repo: Repository, coaching: CoachingService) -> None:
        self._repo = repo
        self._coaching = coaching
        #: session -> (corner map lap, segments)
        self._segments: dict[str, tuple[int, list[dict[str, Any]]]] = {}
        #: (session, corner map lap, lap) -> split
        self._splits: dict[tuple[str, int, int], list[float] | None] = {}
        #: journal path -> ((mtime, size), race rows, yellow laps, the laps of the run)
        self._runs: dict[str, tuple[tuple, list, set[int], list[dict]]] = {}

    def sheet(
        self, session_id: str, run_path: Path | None = None, run_id: str | None = None
    ) -> dict[str, Any]:
        """The race sheet of one session, or of one journal run of it.

        Raises ``KeyError`` for an unknown session.
        """
        session = self._repo.get_session(session_id)
        if session is None:
            raise KeyError(f"Unknown session {session_id}")
        laps = [r for r in self._repo.get_laps(session_id) if (r.get("lap") or 0) >= 1]
        race: list[dict[str, Any]] = []
        yellow: set[int] = set()
        if run_path is not None:
            race, yellow, laps = self._run(run_path, laps)
        kinds = lap_kinds(laps, yellow)
        notes: list[str] = []
        segs, map_lap = self._session_segments(session_id)
        if not segs:
            notes.append("No clean lap yet to find the corners on, so time lost per corner is "
                         "not known.")
        self._time_laps(session_id, laps, kinds, segs, map_lap)
        ref = session_reference(self._repo, session_id)
        return {
            "schema": SHEET_SCHEMA,
            "session_id": session_id,
            "run_id": run_id,
            "track": ref.name if ref else session.get("track_name"),
            "car": car_name(self._repo.get_session_info(session_id)),
            "segments": segs,
            "laps": [
                {
                    "lap": r["lap"],
                    "kind": kinds[r["lap"]],
                    "time_s": r.get("lap_time") if kinds[r["lap"]] != "partial" else None,
                    "start_s": r.get("start_session_time"),
                    "split": self._splits.get((session_id, map_lap, r["lap"]))
                    if kinds[r["lap"]] == "clean"
                    else None,
                }
                for r in laps
            ],
            "race": race,
            "notes": notes,
        }

    # ---------------------------------------------------------------- pieces
    def _run(self, path: Path, laps: list[dict]) -> tuple[list, set[int], list[dict]]:
        stat = path.stat()
        stamp = (stat.st_mtime, stat.st_size, len(laps))
        hit = self._runs.get(str(path))
        if hit is None or hit[0] != stamp:
            records = list(journal.iter_records(path))
            hit = (
                stamp,
                race_rows(records),
                yellow_laps(records),
                journal.laps_for_run(laps, records),
            )
            self._runs[str(path)] = hit
        return hit[1], hit[2], hit[3]

    def _session_segments(self, session_id: str) -> tuple[list[dict[str, Any]], int]:
        built = self._coaching.corner_map(session_id)
        lap = built["lap"]
        if lap is None or not built["corners"]:
            return [], -1
        hit = self._segments.get(session_id)
        if hit is not None and hit[0] == lap:
            return hit[1], lap
        speed = self._trace(session_id, "Speed", lap)
        dist = self._trace(session_id, "LapDist", lap)
        if speed is None or dist is None:
            return [], -1
        out = segments(built["corners"], speed, float(dist.max()))
        self._segments[session_id] = (lap, out)
        return out, lap

    def _trace(self, session_id: str, channel: str, lap: int) -> np.ndarray | None:
        found = self._repo.compare(session_id, channel, [lap], grid=GRID)["laps"].get(str(lap))
        have = [i for i, v in enumerate(found or []) if v is not None]
        if len(have) < 2:
            return None
        return np.interp(np.arange(GRID), have, [found[i] for i in have])

    def _time_laps(
        self, session_id: str, laps: list[dict], kinds: dict[int, str], segs: list[dict],
        map_lap: int,
    ) -> None:
        todo = [
            r for r in laps
            if kinds[r["lap"]] == "clean" and (session_id, map_lap, r["lap"]) not in self._splits
        ]
        if not todo or not segs or "SessionTime" not in self._repo.valid_columns(session_id):
            return
        cuts = [s["from"] for s in segs] + [1.0]
        clock = self._repo.compare(
            session_id, "SessionTime", [r["lap"] for r in todo], grid=GRID
        )["laps"]
        for r in todo:
            times = clock.get(str(r["lap"]))
            if not times:
                continue  # its rows may still be on their way to disk: try again next time
            self._splits[(session_id, map_lap, r["lap"])] = split_times(
                times, cuts, float(r["start_session_time"]), float(r["lap_time"])
            )
