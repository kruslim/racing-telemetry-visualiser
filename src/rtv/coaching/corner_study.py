"""One part of the track on one lap: what happened there, against the best lap.

The race sheet (:mod:`rtv.coaching.race_sheet`) says *how much* a lap lost in a corner; this
says *what the driver did*. :meth:`CornerStudyService.study` returns, for one segment of the
sheet and one lap:

* the speed, brake and throttle of that lap and of the best clean lap, on one distance axis
  whose zero is the best lap's slowest point (the start of the segment on a run);
* the session clock at each of those points, so an onboard video can play in step;
* the slowest speed there on every lap of the race;
* the cause in one sentence, and what to do next time, taken from what the best lap did.

Which cause mattered most is Layer 1's answer (:meth:`CoachingService.lap_findings`), read
with Layer 1's own brake and throttle points. Three things Layer 1 does not look at are
added here: a second brake after the first was released, a lift on a run between corners,
and on which side of the slowest point the time went.

Deterministic: templates over measured figures, no model call. Every client shows these
sentences as they are, so none of them has its own rules.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import numpy as np

from rtv.coaching.features import CoachingService
from rtv.coaching.race_sheet import GRID, RaceSheetService
from rtv.store.repository import Repository
from rtv.tracks.naming import corner_title, corner_words

#: Bumped when the payload changes shape.
STUDY_SCHEMA = 1
#: How much track is shown before the segment, and at most after the slowest point (m).
LEAD_M = 100.0
TAIL_M = 500.0
#: The slowest point is looked for this far either side of the corner's apex (m).
APEX_M = 90.0
#: Less lost than this is "no time lost" for the headline (s).
LOST_S = 0.15
#: Pedal fractions: the brake counts as pressed, as let go, and as a real second application.
BRAKE_ON = 0.09
BRAKE_OFF = 0.03
SECOND_BRAKE = 0.25
#: A second brake only explains a lap that got this much slower than the best one (km/h).
SECOND_SLOWER_KMH = 8.0
#: Two slowest speeds this close are "the same" (km/h).
SAME_KMH = 3.0
#: On a run: under this throttle for this long (m) more than on the best lap is a lift.
LIFT = 0.9
LIFT_M = 40.0
#: How far before the slowest point Layer 1 looks for the brake point (m).
BRAKE_SEARCH_M = 270.0
#: This share of the loss on one side of the slowest point is "most of it".
MOST = 0.65
MAP_POINTS = 400

_CHANNELS = (("speed", "Speed", 3.6), ("brake", "Brake", 100.0), ("throttle", "Throttle", 100.0))
_NOT_COMPARED = {
    "start": "This is the start of the race, so its time is not compared.",
    "in": "The lap ended in the pits, so its time is not compared.",
    "out": "The lap started in the pits, so its time is not compared.",
    "partial": "The lap was not driven to the end, so its time is not compared.",
    "caution": "The lap was under a caution, so its time is not compared.",
}


def title(segment: dict[str, Any]) -> str:
    """What a driver calls the segment; the same words as the race sheet's row."""
    called = (segment.get("label"), segment.get("name"), segment.get("near"))
    if segment["kind"] == "corner":
        return corner_title(*called)
    return f"Run to {corner_words(*called) if segment.get('label') else 'the line'}"


def _round(metres: float, to: int = 5) -> int:
    return int(to * round(metres / to))


def brake_zones(brake: np.ndarray, dist: np.ndarray) -> list[dict[str, float]]:
    """Every time the brake was pressed and let go: ``[{from, to, peak}]`` (m, 0 to 1)."""
    out: list[dict[str, float]] = []
    pressed = False
    for d, b in zip(dist, brake, strict=True):
        if not pressed and b > BRAKE_ON:
            pressed = True
            out.append({"from": float(d), "to": float(d), "peak": float(b)})
        elif pressed and b < BRAKE_OFF:
            pressed = False
        if pressed:
            out[-1]["to"] = float(d)
            out[-1]["peak"] = max(out[-1]["peak"], float(b))
    return out


def second_brake(zones: list[dict[str, float]]) -> dict[str, float] | None:
    """The first brake zone after the main one that is strong enough to matter."""
    return next((z for z in zones[1:] if z["peak"] >= SECOND_BRAKE), None)


class _Lap:
    """One lap's traces on the shared grid, with Layer 1's points around one apex."""

    def __init__(self, traces: dict[str, np.ndarray], dist: np.ndarray, apex: float | None):
        self.t = traces
        self.dist = dist
        self.slow_at = self.slow = self.brake_at = self.full_at = None
        if apex is None or "speed" not in traces:
            return

        def di(d_m: float) -> int:
            return int(min(max(np.searchsorted(dist, d_m), 0), dist.size - 1))

        low = CoachingService._local_min(traces["speed"], apex, APEX_M, dist, di)
        self.slow, self.slow_at = low["v"], low["d"]
        if "brake" in traces:
            found = CoachingService._brake_point(traces["brake"] / 100, self.slow_at, dist, di)
            # At the very start of Layer 1's search the brake was on before it: for the corner
            # before this one, or from further back. Either way the point itself is not known.
            if found is not None and di(found) > di(self.slow_at - BRAKE_SEARCH_M):
                self.brake_at = found
        if "throttle" in traces:
            self.full_at = CoachingService._throttle_on(
                traces["throttle"] / 100, self.slow_at, dist, di
            )

    def zones(self, start: float, end: float) -> list[dict[str, float]]:
        if "brake" not in self.t:
            return []
        inside = (self.dist >= start) & (self.dist <= end)
        return brake_zones(self.t["brake"][inside] / 100, self.dist[inside])


class CornerStudyService:
    def __init__(
        self, repo: Repository, coaching: CoachingService, sheets: RaceSheetService
    ) -> None:
        self._repo = repo
        self._coaching = coaching
        self._sheets = sheets
        #: (session, channel, lap) -> trace. A finished lap never changes.
        self._traces: dict[tuple[str, str, int], np.ndarray] = {}

    def study(
        self,
        session_id: str,
        segment_id: str,
        lap: int | None = None,
        run_path: Path | None = None,
        run_id: str | None = None,
    ) -> dict[str, Any]:
        """One segment on one lap; without a lap, the one that lost most there.

        Raises ``KeyError`` for an unknown session, segment or lap.
        """
        sheet = self._sheets.sheet(session_id, run_path, run_id)
        at = next((i for i, s in enumerate(sheet["segments"]) if s["id"] == segment_id), None)
        if at is None:
            raise KeyError(f"Session {session_id} has no part of the track {segment_id!r}")
        segment = sheet["segments"][at]
        laps = {r["lap"]: r for r in sheet["laps"]}
        timed = [r for r in sheet["laps"] if r["kind"] == "clean" and r["split"]]
        if not timed:
            raise KeyError(f"Session {session_id} has no clean lap to compare with yet")
        best = min(timed, key=lambda r: r["time_s"])
        lost = {r["lap"]: r["split"][at] - best["split"][at] for r in timed}
        if lap is None:
            lap = max(lost, key=lambda n: (lost[n], -n))
        if lap not in laps:
            raise KeyError(f"Session {session_id} has no lap {lap}")

        dist = self._trace(session_id, "LapDist", best["lap"])
        if dist is None:
            raise KeyError(f"Session {session_id} has no telemetry for lap {best['lap']}")
        dist = np.maximum.accumulate(dist)
        length = float(dist.max())
        start, end = segment["from"] * length, segment["to"] * length
        corner = segment["kind"] == "corner"
        apex = self._apex(session_id, segment) * length if corner else None
        mine = _Lap(self._lap_traces(session_id, lap), dist, apex)
        theirs = _Lap(self._lap_traces(session_id, best["lap"]), dist, apex)
        if "speed" not in mine.t or "speed" not in theirs.t:
            raise KeyError(f"Session {session_id} has no speed trace for lap {lap}")
        zero = theirs.slow_at if corner else start
        shown = (max(0.0, start - LEAD_M), min(end, zero + TAIL_M) if corner else end)
        window = (dist >= shown[0]) & (dist <= shown[1])

        name = title(segment)
        cost = lost.get(lap)
        words = self._words(session_id, segment, name, laps[lap], best["lap"], cost, mine, theirs,
                            start, end, zero)
        return {
            "schema": STUDY_SCHEMA,
            "session_id": session_id,
            "run_id": run_id,
            "segment": segment,
            "name": name,
            "lap": lap,
            "best_lap": best["lap"],
            "lost_s": None if cost is None else round(cost, 3),
            **words,
            "x_m": [round(float(d - zero), 1) for d in dist[window]],
            "lap_pct": [round(float(d / length), 5) for d in dist[window]],
            "zero": "slowest point" if corner else "start of the run",
            "traces": {
                "lap": self._shown(mine, window),
                "best": self._shown(theirs, window),
            },
            "clock": self._clock(session_id, lap, window),
            "laps": self._slowest(session_id, sheet["laps"], lost, dist, apex, (start, end)),
            "map": self._map(session_id, best["lap"]),
        }

    # ---------------------------------------------------------------- data
    def _trace(self, session_id: str, channel: str, lap: int) -> np.ndarray | None:
        key = (session_id, channel, lap)
        if key not in self._traces:
            if channel not in self._repo.valid_columns(session_id):
                return None
            found = self._repo.compare(session_id, channel, [lap], grid=GRID)["laps"]
            values = found.get(str(lap)) or []
            have = [i for i, v in enumerate(values) if v is not None]
            if len(have) < 2:
                return None  # its rows may still be on their way to disk
            self._traces[key] = np.interp(np.arange(GRID), have, [values[i] for i in have])
        return self._traces[key]

    def _lap_traces(self, session_id: str, lap: int) -> dict[str, np.ndarray]:
        out = {}
        for key, channel, scale in _CHANNELS:
            found = self._trace(session_id, channel, lap)
            if found is not None:
                out[key] = found * scale
        return out

    def _apex(self, session_id: str, segment: dict[str, Any]) -> float:
        """The corner's place on the session corner map (lap fraction)."""
        for c in self._coaching.corner_map(session_id)["corners"]:
            if c["label"] == segment["label"]:
                return float(c["lap_dist_pct"])
        return (segment["from"] + segment["to"]) / 2  # pragma: no cover - same map as the sheet

    @staticmethod
    def _shown(lap: _Lap, window: np.ndarray) -> dict[str, list[float]]:
        return {k: [round(float(v), 1) for v in t[window]] for k, t in lap.t.items()}

    def _clock(self, session_id: str, lap: int, window: np.ndarray) -> list[float]:
        """The session time at each point shown, for a video in step; empty when unknown."""
        times = self._trace(session_id, "SessionTime", lap)
        return [] if times is None else [round(float(t), 2) for t in times[window]]

    def _slowest(
        self, session_id: str, laps: list[dict], lost: dict[int, float], dist: np.ndarray,
        apex: float | None, span: tuple[float, float],
    ) -> list[dict[str, Any]]:
        """The slowest speed on every lap: at the apex, or anywhere on a run."""
        near = (apex - APEX_M, apex + APEX_M) if apex is not None else span
        inside = (dist >= near[0]) & (dist <= near[1])
        out = []
        for r in laps:
            speed = None if r["kind"] == "partial" else self._trace(session_id, "Speed", r["lap"])
            if speed is None or not inside.any():
                continue
            cost = lost.get(r["lap"])
            out.append(
                {
                    "lap": r["lap"],
                    "kind": r["kind"],
                    "slowest_kmh": round(float(speed[inside].min()) * 3.6),
                    "lost_s": None if cost is None else round(cost, 3),
                }
            )
        return out

    def _map(self, session_id: str, lap: int) -> list[list[float]]:
        """The lap's outline as ``[x, y, lap fraction]``, north up, in one unit both ways."""
        try:
            points = self._repo.get_trackmap(session_id, lap=lap, max_points=MAP_POINTS)["points"]
        except (KeyError, FileNotFoundError):
            return []
        rows = [(p.get("lon"), p.get("lat"), p.get("lap_dist_pct")) for p in points]
        rows = [r for r in rows if None not in r]
        if len(rows) < 2:
            return []
        lon, lat, pct = (np.array(c, dtype=float) for c in zip(*rows, strict=True))
        x = (lon - lon.min()) * np.cos(np.radians(lat.mean()))
        y = lat.max() - lat
        size = max(float(x.max()), float(y.max())) or 1.0
        return [
            [round(float(a / size), 4), round(float(b / size), 4), round(float(c), 4)]
            for a, b, c in zip(x, y, pct, strict=True)
        ]

    # ---------------------------------------------------------------- words
    def _words(
        self, session_id: str, segment: dict, name: str, row: dict, best: int,
        cost: float | None, mine: _Lap, theirs: _Lap, start: float, end: float, zero: float,
    ) -> dict[str, Any]:
        """``headline``, ``what``, ``next``, ``cause`` and the ``marks`` on the chart."""
        lap = row["lap"]
        corner = segment["kind"] == "corner"
        marks = self._marks(mine, theirs, lap, best, zero) if corner else []
        like_best = (
            self._like_best(theirs, best, zero) if corner
            else f"Do it like lap {best}, your best."
        )

        def out(cause: str, headline: str, what: str, following: str) -> dict[str, Any]:
            if cost is None:
                why = _NOT_COMPARED.get(row["kind"], "Its time is not compared.")
                what = f"{what} {why}".strip()
            elif cost >= LOST_S:
                what = f"{what} It cost {cost:.1f} seconds."
            return {"cause": cause, "headline": f"{name}: {headline}", "what": what,
                    "next": following, "marks": marks}

        if cost is None:
            had = (
                f"You had {mine.slow:.0f} km/h at the slowest point, against {theirs.slow:.0f} on "
                f"lap {best}, your best." if corner else ""
            )
            return out("not_compared", f"lap {lap}", had, like_best)
        if lap == best:
            return out("best", "your best lap",
                       f"Lap {lap} is the lap the others are compared with.", like_best)
        if cost < LOST_S:
            way = "quicker here than" if cost <= -LOST_S else "as quick here as"
            return out("none", "no time lost", f"Lap {lap} was {way} lap {best}, your best.",
                       like_best)
        if not corner:
            return out(*self._run_words(mine, theirs, lap, best, start, end))

        second = second_brake(mine.zones(start, mine.slow_at + APEX_M))
        first_low = mine.slow
        if second is not None:
            before = (mine.dist >= start) & (mine.dist <= second["from"])
            first_low = float(mine.t["speed"][before].min())
        if (
            second is not None
            and first_low - mine.slow >= SECOND_SLOWER_KMH
            and theirs.slow - mine.slow >= SECOND_SLOWER_KMH
            and second_brake(theirs.zones(start, theirs.slow_at + APEX_M)) is None
        ):
            did = (
                "you were on pace" if abs(first_low - theirs.slow) <= 2 * SAME_KMH
                else f"you were down to {first_low:.0f} km/h"
            )
            marks[-1]["text"] = f"{mine.slow:.0f} km/h after braking again"
            marks.append({"trace": "brake", "of": "lap", "x_m": round(second["from"] - zero, 1),
                          "text": "Second brake"})
            once = "Brake once"
            if theirs.brake_at is not None:
                once += f", about {_round(zero - theirs.brake_at)} metres before the slowest point"
            return out(
                "braked_twice", "you braked twice",
                f"On lap {lap} {did}, then braked again and dropped to {mine.slow:.0f} km/h.",
                f"{once}. Then stay off the brake.",
            )
        return out(*self._corner_words(session_id, segment, lap, best, mine, theirs, marks, zero,
                                       start, end, like_best))

    @staticmethod
    def _marks(mine: _Lap, theirs: _Lap, lap: int, best: int, zero: float) -> list[dict]:
        """The slowest points, labelled on the speed chart."""
        def mark(of: str, who: _Lap, text: str) -> dict[str, Any]:
            return {"trace": "speed", "of": of, "x_m": round(who.slow_at - zero, 1),
                    "y": round(who.slow, 1), "text": text}

        if lap == best:
            return [mark("best", theirs, f"{theirs.slow:.0f} km/h")]
        if abs(mine.slow - theirs.slow) < 1 and abs(mine.slow_at - theirs.slow_at) <= 30:
            return [mark("best", theirs, f"{theirs.slow:.0f} km/h on both laps")]
        return [mark("best", theirs, f"{theirs.slow:.0f} km/h on lap {best}"),
                mark("lap", mine, f"{mine.slow:.0f} km/h on lap {lap}")]

    @staticmethod
    def _like_best(theirs: _Lap, best: int, zero: float) -> str:
        """What the best lap did here, as something to repeat."""
        parts = []
        if theirs.brake_at is not None:
            parts.append(f"brake about {_round(zero - theirs.brake_at)} metres before the "
                         "slowest point")
        parts.append(f"carry {theirs.slow:.0f} km/h through it")
        return f"Do it like lap {best}: {' and '.join(parts)}."

    def _corner_words(
        self, session_id: str, segment: dict, lap: int, best: int, mine: _Lap, theirs: _Lap,
        marks: list[dict], zero: float, start: float, end: float, like_best: str,
    ) -> tuple[str, str, str, str]:
        """The biggest of Layer 1's reasons in words, or on which side the time went."""
        findings = self._coaching.lap_findings(session_id, lap, best)
        found = next((c for c in findings.corners
                      if c.label == segment["label"] and not c.off_map), None)
        reasons = [d for d in (found.diags if found else [])
                   if d.agent in ("speed", "brake", "throttle") and not d.good and not d.variance
                   and d.time_loss > 0]
        reasons.sort(key=lambda d: -d.time_loss)
        speeds = (f"{mine.slow:.0f} km/h at the slowest point, against {theirs.slow:.0f} on lap "
                  f"{best}")
        if abs(mine.slow - theirs.slow) <= SAME_KMH:
            speeds = f"{mine.slow:.0f} km/h at the slowest point, about the same as lap {best}"
        for reason in reasons:
            if reason.agent == "speed" or reason.lockup:
                return ("too_slow", "you were too slow in the middle",
                        f"On lap {lap} you had {speeds}, your best.", like_best)
            if reason.agent == "brake" and None not in (mine.brake_at, theirs.brake_at):
                by = mine.brake_at - theirs.brake_at
                if abs(by) < 7:
                    continue
                early = by < 0
                word = "earlier" if early else "later"
                marks.append({"trace": "brake", "of": "lap",
                              "x_m": round(mine.brake_at - zero, 1),
                              "text": f"{abs(by):.0f} m {word}"})
                return (
                    "braked_early" if early else "braked_late",
                    f"you braked too {'early' if early else 'late'}",
                    f"On lap {lap} you braked {abs(by):.0f} metres {word} than on lap {best}, "
                    f"your best. You had {speeds}.",
                    f"Brake about {_round(zero - theirs.brake_at)} metres before the slowest "
                    "point.",
                )
            if reason.agent == "throttle" and None not in (mine.full_at, theirs.full_at):
                by = mine.full_at - theirs.full_at
                if by < 10:
                    continue
                marks.append({"trace": "throttle", "of": "lap",
                              "x_m": round(mine.full_at - zero, 1), "text": f"{by:.0f} m later"})
                return (
                    "late_throttle", "you were late on the throttle",
                    f"On lap {lap} you were at full throttle {by:.0f} metres later than on lap "
                    f"{best}, your best. You had {speeds}.",
                    f"Be at full throttle about {_round(theirs.full_at - zero)} metres after the "
                    "slowest point.",
                )
        return self._where(session_id, lap, best, zero, start, end, speeds, like_best, theirs)

    def _where(
        self, session_id: str, lap: int, best: int, zero: float, start: float, end: float,
        speeds: str, like_best: str, best_lap: _Lap,
    ) -> tuple[str, str, str, str]:
        """No single mistake: say on which side of the slowest point the time went, and what
        the best lap did on that side (not what it did at the slowest point itself)."""
        base = f"On lap {lap} you had {speeds}."
        mine = self._trace(session_id, "SessionTime", lap)
        theirs = self._trace(session_id, "SessionTime", best)
        dist = self._trace(session_id, "LapDist", best)
        if mine is None or theirs is None or dist is None:
            return "unclear", "no single mistake", base, like_best
        at = np.interp([start, zero, end], np.maximum.accumulate(dist), mine - theirs)
        before, after = float(at[1] - at[0]), float(at[2] - at[1])
        total = before + after
        if total > 0 and before >= MOST * total:
            brake = best_lap.brake_at
            until = ("until you brake, about "
                     f"{_round(zero - brake)} metres before the slowest point"
                     if brake is not None else "on the way in")
            return ("way_in", "you lost it on the way in",
                    f"{base} Most of the time went before it.",
                    f"Do it like lap {best}: keep your speed up {until}.")
        if total > 0 and after >= MOST * total:
            full = best_lap.full_at
            out = ("be at full throttle about "
                   f"{_round(full - zero)} metres after the slowest point"
                   if full is not None and full - zero >= 5 else "build your speed earlier")
            return ("way_out", "you lost it on the way out",
                    f"{base} Most of the time went after it.", f"Do it like lap {best}: {out}.")
        return ("unclear", "no single mistake", f"{base} The time went a little at a time.",
                like_best)

    @staticmethod
    def _run_words(
        mine: _Lap, theirs: _Lap, lap: int, best: int, start: float, end: float
    ) -> tuple[str, str, str, str]:
        """A run between corners: a lift, a slow start of it, or slow all the way."""
        inside = (mine.dist >= start) & (mine.dist <= end)
        step = float(np.median(np.diff(mine.dist)))
        a, b = mine.t["speed"][inside], theirs.t["speed"][inside]
        gap = float(np.mean(b - a))
        if "throttle" in mine.t and "throttle" in theirs.t:
            off = float((mine.t["throttle"][inside] < LIFT * 100).sum()) * step
            normal = float((theirs.t["throttle"][inside] < LIFT * 100).sum()) * step
            if off - normal >= LIFT_M:
                flat = normal < LIFT_M / 2
                return (
                    "lifted", "you came off the throttle",
                    f"On lap {lap} you were off full throttle for {_round(off)} metres, against "
                    f"{_round(normal)} on lap {best}, your best. You were {gap:.0f} km/h slower "
                    "on average.",
                    f"Keep it flat here, as you did on lap {best}." if flat
                    else f"Get back to full throttle as early as on lap {best}.",
                )
        third = max(1, int(inside.sum()) // 3)
        at_start = float(np.mean(b[:3] - a[:3]))
        at_end = float(np.mean(b[-third:] - a[-third:]))
        if at_start >= 2 * SAME_KMH and at_end < at_start / 2:
            return (
                "slow_start", "you came into it too slow",
                f"On lap {lap} you started it {at_start:.0f} km/h slower than on lap {best}, "
                "your best, and spent the rest catching up.",
                "Work on the exit of the corner before it.",
            )
        return (
            "slow_all_along", "you were slow all the way",
            f"On lap {lap} you were {gap:.0f} km/h slower on average than on lap {best}, your "
            "best.",
            f"Compare the exit of the corner before it with lap {best}: the speed is made there.",
        )
