"""Is the driver free to listen: off the brakes on a straight, and for how long?

The radio holds a call that can wait until the driver has a moment for it
(:mod:`rtv.pitwall.hold`). That needs two things the race state does not carry:

* **Now.** On a straight means off the brakes, flat on the throttle and not leaning
  on the tyres. A car crawling along or in the pit lane is free too.
* **What is coming.** Starting a ten second call three seconds before a braking zone
  is no better than starting it in one. So the tracker learns where this driver
  brakes: for every completed lap it keeps, per slice of the lap, the seconds to
  the next braking point, and answers with the median of the last few laps. Nothing
  is configured per track, and before the first full lap the answer is "unknown".

Measured and deterministic, like the rest of the engine. It is kept out of
:class:`~rtv.racestate.models.RaceState` on purpose: it is a fact about the next few
seconds, no use to an agent whose answer takes ten, and it would only widen what
agents may cite.
"""

from __future__ import annotations

from collections import deque
from collections.abc import Mapping
from dataclasses import dataclass, replace
from statistics import median
from typing import Any

from rtv.racestate import channels as ch
from rtv.racestate import detectors as det

#: Pedal fractions: brake pressure above this is braking, throttle at least this is flat.
BRAKING = 0.05
FLAT_OUT = 0.9
#: Lateral acceleration (m/s^2) above which the car is cornering, flat out or not.
CORNERING_MS2 = 8.0
#: Slower than this (m/s) the driver has time to listen whatever the pedals say.
SLOW_MS = 12.0
#: Slices of the lap the braking map is kept in (about 14 m each at Spa).
SLICES = 500
#: Completed laps the map is the median of.
MAP_LAPS = 3
#: A lap whose samples skip more than this fraction of the track is not learned from.
MAX_SAMPLE_GAP = 0.02


@dataclass(frozen=True)
class DriverLoad:
    """What the driver is doing at :attr:`session_time`."""

    session_time: float
    braking: bool
    #: Flat out in a straight line.
    on_straight: bool
    #: Rolling down the pit lane, or barely moving: free to listen, no straight to wait for.
    idle: bool = False
    #: Seconds to the next braking point at this driver's own pace; ``None`` = unknown.
    clear_s: float | None = None
    #: The longest such stretch a lap has, measured from a straight.
    longest_clear_s: float | None = None
    #: Seconds until the end of the lap at this driver's own pace.
    lap_left_s: float | None = None
    lap: int | None = None
    lap_dist_pct: float | None = None

    @property
    def doing(self) -> str:
        """``braking``, ``cornering`` or ``straight``: why a call is or isn't held."""
        if self.braking:
            return "braking"
        return "straight" if self.on_straight or self.idle else "cornering"


@dataclass(frozen=True)
class _LapMap:
    #: Per slice: seconds to the next braking point (0 = braking there).
    clear: list[float]
    #: Per slice: seconds left of the lap.
    left: list[float]
    #: Per slice: whether the car was on a straight there.
    straight: list[bool]


class DriverLoadTracker:
    """Follows the pedals frame by frame and learns the lap's braking points."""

    def __init__(self) -> None:
        self._laps: deque[_LapMap] = deque(maxlen=MAP_LAPS)
        self._longest: float | None = None
        self._lap: int | None = None
        self._clean = False
        #: ``(session_time, lap_dist_pct, braking, on_straight)`` this lap.
        self._samples: list[tuple[float, float, bool, bool]] = []
        self._load: DriverLoad | None = None

    def load(self) -> DriverLoad | None:
        """The newest reading, or ``None`` without throttle and brake channels."""
        now = self._load
        if now is None or not self._laps:
            return now
        pct = now.lap_dist_pct
        clear = left = None
        if pct is not None and 0.0 <= pct <= 1.0:
            i = _slice(pct)
            clear = 0.0 if now.braking else median(m.clear[i] for m in self._laps)
            left = median(m.left[i] for m in self._laps)
        return replace(now, clear_s=clear, longest_clear_s=self._longest, lap_left_s=left)

    def seconds_between(self, start_pct: float, end_pct: float) -> float | None:
        """Seconds from one point of the lap to a later one, at this driver's pace."""
        if not self._laps:
            return None
        a, b = _slice(start_pct), _slice(end_pct)
        return median(m.left[a] - m.left[b] for m in self._laps)

    def observe(
        self,
        values: Mapping[str, Any],
        session_time: float,
        *,
        lap: int | None,
        pct: float | None,
        on_pit_road: bool | None,
    ) -> None:
        brake = det.as_float(values, ch.BRAKE)
        throttle = det.as_float(values, ch.THROTTLE)
        if brake is None or throttle is None:
            self._load = None
            return
        speed = det.as_float(values, ch.SPEED)
        lateral = det.as_float(values, ch.LAT_ACCEL)
        braking = brake > BRAKING
        straight = (
            not braking
            and throttle >= FLAT_OUT
            and (lateral is None or abs(lateral) <= CORNERING_MS2)
        )
        self._learn(session_time, lap, pct, braking, straight, bool(on_pit_road))
        self._load = DriverLoad(
            session_time=session_time,
            braking=braking,
            on_straight=straight,
            idle=(bool(on_pit_road) and not braking) or (speed is not None and speed < SLOW_MS),
            lap=lap,
            lap_dist_pct=pct,
        )

    # ---- learning --------------------------------------------------------
    def _learn(
        self,
        now: float,
        lap: int | None,
        pct: float | None,
        braking: bool,
        straight: bool,
        on_pit_road: bool,
    ) -> None:
        if lap is None or pct is None or not 0.0 <= pct <= 1.0:
            self._clean = False
            return
        if lap != self._lap:
            if self._clean and self._lap is not None and lap == self._lap + 1:
                self._finish(now)
            self._lap, self._samples, self._clean = lap, [], pct <= MAX_SAMPLE_GAP
        if not self._clean:
            return
        if on_pit_road or (self._samples and now <= self._samples[-1][0]):
            # A stop, or a clock that went back: not a lap that says where he brakes.
            self._clean = False
            return
        if self._samples:
            step = pct - self._samples[-1][1]
            if step > MAX_SAMPLE_GAP:
                self._clean = False
                return
            if step < 0:
                # The distance wraps a frame before the lap counter; a spin rolls back.
                return
        self._samples.append((now, pct, braking, straight))

    def _finish(self, end: float) -> None:
        samples = self._samples
        if len(samples) < 2 or samples[-1][1] < 1.0 - MAX_SAMPLE_GAP:
            return
        start = samples[0][0]
        first_brake = next((t for t, _, braking, _ in samples if braking), None)
        if first_brake is None:
            return  # nobody laps a circuit without braking: a tow, or no real lap
        clear, left, straights = [0.0] * SLICES, [0.0] * SLICES, [False] * SLICES
        # Past the last braking point the next one is the first of the lap after.
        upcoming = end + (first_brake - start)
        filled = SLICES
        for t, pct, braking, straight in reversed(samples):
            if braking:
                upcoming = t
            for i in range(_slice(pct), filled):
                clear[i], left[i], straights[i] = upcoming - t, end - t, straight
            filled = min(filled, _slice(pct))
        for i in range(filled):
            clear[i], left[i], straights[i] = clear[filled], left[filled], straights[filled]
        self._laps.append(_LapMap(clear, left, straights))
        stretches = [
            median(m.clear[i] for m in self._laps)
            for i in range(SLICES)
            if self._laps[-1].straight[i]
        ]
        self._longest = max(stretches) if stretches else None


def _slice(pct: float) -> int:
    return min(SLICES - 1, int(pct * SLICES))
