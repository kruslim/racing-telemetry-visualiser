"""Which of the sim's engine warnings mean something is wrong with the car.

iRacing raises ``engine_stalled`` and the oil/fuel pressure bits whenever the
engine is not turning, whatever the reason, so on their own they cannot tell a
fault from an engine that is off. What two real races (Spa GT3, Phillip Island F4)
show, and what this module is built on:

- RPM never reads zero: a dead engine sits at 300.
- The oil-pressure bit is on whenever revs are well below idle. As an engine dies
  it comes on *before* the stalled bit, and it lingers after the stalled bit clears
  while the starter cranks. It is a symptom of low revs, not a second fault.
- Both bits flicker for seconds while an engine dies or fires up.

So a pressure bit counts only while the engine is turning; a stall lasts until the
revs are back, however the bits flicker; and either has to hold for a moment. A
stall is then a fault unless the car is somewhere an engine is normally off.
"""

from __future__ import annotations

from collections.abc import Collection

from rtv.racestate.detectors import DEFAULT_CONFIG, DetectorConfig

STALLED = "engine_stalled"
#: Bits that any engine turning too slowly raises, healthy or not.
PRESSURE_BITS = frozenset({"oil_pressure_warning", "fuel_pressure_warning"})


class EngineWarningMonitor:
    """Turns the raw warning bits, frame by frame, into the ones worth believing.

    One per session segment. ``running`` is ``None`` until the first frame.
    """

    def __init__(
        self, config: DetectorConfig = DEFAULT_CONFIG, *, idle_rpm: float | None = None
    ) -> None:
        self.config = config
        self.idle_rpm = idle_rpm
        self.running: bool | None = None
        #: Dead since a stalled bit, until the revs are back.
        self._stalled = False
        #: Started at least once since the driver got in.
        self._has_run = False
        self._since: dict[str, float] = {}

    @property
    def running_rpm(self) -> float:
        """Revs from which the engine counts as turning under its own power."""
        idle = self.idle_rpm or self.config.engine_idle_rpm_default
        return idle * self.config.engine_running_idle_fraction

    def observe(
        self,
        raw: Collection[str],
        *,
        rpm: float | None,
        now: float,
        in_car: bool = True,
        off_is_normal: bool = False,
        before_start: bool = False,
    ) -> list[str]:
        """The warnings to believe on this frame, in the sim's order.

        ``off_is_normal``: an engine that is off here is no news (pit stall, race
        over). ``before_start``: it is no news until it has first been started.
        ``in_car`` false (car not in the world) means it has to be started again.
        """
        if not in_car:
            self._has_run = False
        self.running = self._is_running(raw, rpm)
        if self.running:
            self._has_run = True

        expected = off_is_normal or not in_car or (before_start and not self._has_run)
        believed = {STALLED} if self._stalled and not expected else set()
        if self.running:
            believed |= PRESSURE_BITS.intersection(raw)
        # Timed from when each became a fault, not from when its bit came on.
        self._since = {w: self._since.get(w, now) for w in believed}
        held = {
            w for w, since in self._since.items()
            if now - since >= self.config.engine_fault_hold_s
        }
        out = [w for w in raw if w in held or (w != STALLED and w not in PRESSURE_BITS)]
        if STALLED in held and STALLED not in out:
            out.append(STALLED)  # the bit flickered off, but the engine is still dead
        return out

    def _is_running(self, raw: Collection[str], rpm: float | None) -> bool:
        if STALLED in raw:
            self._stalled = True
        elif rpm is None:
            # No revs to go by: only the bits can say the engine is back.
            self._stalled = self._stalled and not PRESSURE_BITS.isdisjoint(raw)
        elif rpm >= self.running_rpm:
            self._stalled = False
        return not self._stalled and (rpm is None or rpm >= self.running_rpm)
