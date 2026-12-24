"""The race-state engine: one incremental update per frame, plus detectors.

The engine is deliberately source-agnostic. It exposes a single ingress --
:meth:`RaceStateEngine.on_frame` -- with exactly the signature the live poller's
``on_frame`` callback already uses, so live telemetry and replayed sessions drive
identical code. That is what makes replay a real test of the live path rather
than a parallel implementation.

Cost discipline: nothing is recomputed from scratch per tick. Cheap scalars
(player, flags, fuel level, health) update every frame; standings gaps run on a
decimated cadence; fuel statistics and tyre trends only recompute at lap
boundaries. :class:`~rtv.racestate.models.EngineMetrics` reports the measured
per-frame cost so the budget is observed rather than assumed.
"""

from __future__ import annotations

import math
import threading
import time
from collections import deque
from collections.abc import Mapping
from typing import Any

from rtv.catalog.enums import ENGINE_WARNINGS as ENGINE_WARNING_BITS
from rtv.catalog.enums import SESSION_STATE, TRK_LOC, decode_bitfield
from rtv.catalog.models import Catalog
from rtv.ingest.frame import Frame
from rtv.logging import get_logger
from rtv.racestate import channels as ch
from rtv.racestate import detectors as det
from rtv.racestate import plan as race_plan
from rtv.racestate import race_control as rc
from rtv.racestate.bus import EventBus
from rtv.racestate.driving import DriverLoad, DriverLoadTracker
from rtv.racestate.engine_warnings import EngineWarningMonitor
from rtv.racestate.lifecycle import SessionLifecycle, Signal
from rtv.racestate.models import (
    Capabilities,
    CarState,
    CornerRef,
    EventType,
    FlagPhase,
    LapRecord,
    NamedStretch,
    RaceEvent,
    RaceState,
    Severity,
    TrackState,
)
from rtv.racestate.strategy_math import DEFAULT_PIT_LANE_LOSS_S, lap_left
from rtv.tracks.live import LiveCornerMap, place_of
from rtv.tracks.reference import TrackReference
from rtv.tracks.session import reference_for

log = get_logger("racestate.engine")

#: Completed laps kept in ``RaceState.laps`` (a segment longer than this keeps the newest).
MAX_LAP_RECORDS = 400

#: Events that say where on the lap something happened. Each gets a ``place`` payload entry:
#: ``{label, name, lap_dist_pct, provisional}`` (see :mod:`rtv.tracks.live`).
PLACE_EVENTS = frozenset({"lockup", "wheelspin", "offtrack", "incident", "recurring_issue"})

#: Cars with a lap-distance below this are not in the world (iRacing uses -1).
_INACTIVE_PCT = -0.5
#: Timed sessions report an absurd laps-remaining sentinel; treat it as unknown.
_LAPS_REMAIN_SENTINEL = 10_000
#: Tolerance on the lap-count arithmetic below. Consumption is an *estimate*, so
#: a value a hair over an integer boundary (0.5000001 L/lap from float32 storage)
#: must not cost a whole lap of pit window.
_LAP_EPS = 1e-6
#: Tolerance on a fuel distance in laps. Level and track position are sampled a
#: frame apart, so a stop that is exactly reachable must not flicker a lap early.
_FUEL_EPS_LAPS = 1e-3
#: Frame-window bounds: no detector looks back further than a handful of frames.
_WINDOW_KEEP = 32
_WINDOW_TRIM_AT = 64
#: Session states before the start (``SESSION_STATE`` labels): the engine may not
#: have been started yet.
_PRE_START_SESSION_STATES = frozenset({"invalid", "get_in_car", "warmup", "parade_laps"})


def _idle_rpm(info: Mapping[str, Any] | None) -> float | None:
    """The car's idle revs from the session-info document, when it gives them."""
    idle = ((info or {}).get("DriverInfo") or {}).get("DriverCarIdleRPM")
    return float(idle) if isinstance(idle, (int, float)) and idle > 0 else None


def _lstsq_slope(xs: list[float], ys: list[float]) -> float | None:
    """Least-squares slope of y over x, or None when it is not determined."""
    n = len(xs)
    if n < 2:
        return None
    mx = sum(xs) / n
    my = sum(ys) / n
    denom = sum((x - mx) ** 2 for x in xs)
    if denom <= 0:
        return None
    return sum((x - mx) * (y - my) for x, y in zip(xs, ys, strict=True)) / denom


def _mean(vals: list[float]) -> float | None:
    return sum(vals) / len(vals) if vals else None


def _stdev(vals: list[float]) -> float | None:
    n = len(vals)
    if n < 2:
        return None
    m = sum(vals) / n
    return math.sqrt(sum((v - m) ** 2 for v in vals) / (n - 1))


class RaceStateEngine:
    """Maintains one :class:`RaceState` and publishes :class:`RaceEvent`s."""

    def __init__(
        self,
        *,
        bus: EventBus | None = None,
        config: det.DetectorConfig = det.DEFAULT_CONFIG,
        source: str = "live",
        fuel_laps: int = 5,
        gap_interval: int = 6,
        trend_window_s: float = 120.0,
        event_cooldown_s: float = 1.0,
        resilient: bool = False,
    ) -> None:
        self.bus = bus or EventBus()
        self.config = config
        self.source = source
        #: Live deployments set this. A fault on one frame is then counted in
        #: ``metrics.dropped_frames`` and swallowed, because 1/60th of a second of
        #: missing state is a far smaller failure than a pitwall that stops. Off
        #: by default so tests and replays still fail loudly on a real bug --
        #: an engine that silently emitted no events would pass every assertion
        #: about what it does *not* emit.
        self.resilient = resilient
        self._faults = 0
        self._last_fault: str | None = None
        self._last_fault_logged = -1e9
        self._last_frame_monotonic: float | None = None
        self._fuel_laps = fuel_laps
        self._gap_interval = max(1, gap_interval)
        # Fuel derivations refresh ~1 Hz. Lap boundaries alone are not enough:
        # the tank drains continuously, and a snapshot showing a full tank beside
        # a stale "1 lap remaining" would be internally inconsistent.
        self._fuel_interval = max(1, gap_interval * 10)
        self._trend_window_s = trend_window_s
        self._event_cooldown_s = event_cooldown_s
        #: Pit-lane loss the race plan prices stops with (services sets it from
        #: ``RTV_PITWALL_PIT_LANE_LOSS_S``, the same figure the strategist's tool uses).
        self.pit_lane_loss_s = DEFAULT_PIT_LANE_LOSS_S

        self._lock = threading.RLock()
        self._state = RaceState()
        self._state.session.source = source
        self._catalog: Catalog | None = None
        self._schema_hash: str | None = None
        #: The raw session-info YAML, when a caller has supplied it. Kept outside
        #: RaceState: it is static per session, so putting it in the 60 Hz object
        #: (and therefore in every agent's citable fact set) would be wasteful.
        self._session_info: dict[str, Any] = {}
        #: The venue reference resolved from the session info (corner names), if any.
        self._track_ref: TrackReference | None = None
        self._has_session_num = self._has_session_state = self._has_flags = False
        self.reset()

    # ------------------------------------------------------------------
    # lifecycle
    # ------------------------------------------------------------------
    def reset(self) -> None:
        """Clear all accumulators. Called on bind and between replays."""
        with self._lock:
            state = RaceState()
            state.session.source = self.source
            if self._catalog is not None:
                state.capabilities = self._capabilities(self._catalog)
                state.session.car_id = self._catalog.car_id
                state.session.track_id = self._catalog.track_id
            self._state = state

            # A list, not a deque: detectors slice the tail, and deques do not
            # support slicing. Trimmed in bulk below so appends stay amortised O(1).
            self._window: list[dict[str, Any]] = []
            self._frames = 0
            self._avg_ms = 0.0
            self._max_ms = 0.0
            self._faults = 0

            self._last_lap: int | None = None
            # Session time the current lap started at; None until a crossing.
            self._lap_started_at: float | None = None
            self._latched: set[str] = set()
            self._last_fire: dict[str, float] = {}

            # fuel
            self._fuel_used: deque[float] = deque(maxlen=self._fuel_laps)
            # Recent clean lap times: the pace a timed race's remaining laps are
            # projected at. Not the last lap alone, which may be an in-lap.
            self._clean_lap_times: deque[float] = deque(maxlen=self._fuel_laps)
            self._fuel_at_lap_start: float | None = None
            self._pit_window_announced = False
            self._pit_window_closing_announced = False
            self._fuel_margin_announced = False
            self._fuel_critical_announced = False

            # strategy triggers
            self._rival_pit_state: dict[int, bool] = {}
            # Lap fractions at which any car was seen entering pit road this
            # session: where the pit entry is (see :attr:`pit_entry_pct`).
            self._pit_entry_pcts: list[float] = []

            # vehicle-engineer / spotter triggers
            self._recurrence = det.CornerRecurrence(self.config)
            # where events happened, in the review's corner labels once a clean lap exists
            self._places = LiveCornerMap(self._track_ref, buckets=self.config.corner_buckets)
            self._traffic_sample: tuple[float, dict[int, float], str] | None = None
            #: Last decoded ``CarLeftRight`` state (``None`` = off or unknown).
            self._alongside: str | None = None
            #: What the current car-health finding has already been announced for.
            self._health_latched: frozenset[str] = frozenset()
            self._engine_warnings = EngineWarningMonitor(
                self.config, idle_rpm=_idle_rpm(self._session_info)
            )
            self._tyre_latched: str | None = None

            # race control (stage 09): incidents vs limit, offs, penalty flags
            self._race_control = rc.RaceControlMonitor(self.config)
            self._race_control.set_limit(*rc.incident_limit_from(self._session_info))
            self._sync_race_control()

            # stint / tyres
            self._lap_had_pit = False
            self._lap_all_green = True
            self._tyre_temp_sum: dict[str, float] = {}
            self._tyre_press_sum: dict[str, float] = {}
            self._tyre_n = 0
            # Session time the car has driven since a tyre temperature last changed.
            self._tyre_temp_held_s = 0.0
            self._tyre_temp_time: float | None = None
            self._stint_temp_laps: list[tuple[int, dict[str, float]]] = []
            self._stint_press_laps: list[tuple[int, dict[str, float]]] = []

            # what the driver is doing, for the radio (never in RaceState)
            self._driving = DriverLoadTracker()

            # laps
            self._player_best: float | None = None
            self._session_best: float | None = None

            # conditions trend
            self._cond_hist: deque[tuple[float, float | None, float | None]] = deque()
            self._last_cond_sample = -1e9

            # session lifecycle (one segment per practice / qualifying / race)
            self._lifecycle = SessionLifecycle()
            self._ended_state: RaceState | None = None

    def reset_segment(self) -> None:
        """Clear the accumulators for a new session segment, keeping the binding.

        Unlike :meth:`bind_catalog` the catalog, the session-info document, the
        session's name and source, the lifecycle (its segment counter) and the
        engine's own frame metrics survive: only what one session must not
        inherit from the previous one (fuel model, lap history, latches, stint,
        tyres, standings) starts again.
        """
        with self._lock:
            lifecycle, ended = self._lifecycle, self._ended_state
            driving = self._driving  # same car, same track: the braking points stand
            old = self._state
            frames, avg, worst, faults = self._frames, self._avg_ms, self._max_ms, self._faults
            self.reset()
            self._lifecycle, self._ended_state = lifecycle, ended
            self._driving = driving
            self._frames, self._avg_ms, self._max_ms, self._faults = frames, avg, worst, faults
            state = self._state
            state.version = old.version
            state.metrics = old.metrics.model_copy()
            state.stale, state.stale_reason = old.stale, old.stale_reason
            keep = old.session
            state.session.session_id = keep.session_id
            state.session.source = keep.source
            state.session.track_name = keep.track_name
            state.session.lap_length_m = keep.lap_length_m
            state.standings.lap_length_m = keep.lap_length_m
            state.lifecycle = lifecycle.summary()

    def end_segment(self, reason: str) -> RaceEvent | None:
        """Close the open session segment (the feed ended); publishes ``session_end``.

        Idempotent: with no open segment it does nothing and returns None. The
        next frame opens a new segment with fresh accumulators.
        """
        with self._lock:
            events = self._lifecycle_events(self._lifecycle.end(reason))
            if not events:
                return None
            self._state.lifecycle = self._lifecycle.summary()
            self._ended_state = self._state.model_copy(deep=True)
        for event in events:
            self.bus.publish(event)
        return events[0]

    def pop_ended_state(self) -> RaceState | None:
        """The final state of the segment that just ended (once), else None."""
        with self._lock:
            state, self._ended_state = self._ended_state, None
            return state

    @property
    def lifecycle(self) -> SessionLifecycle:
        return self._lifecycle

    def _lifecycle_events(self, signals: list[Signal], **extra: Any) -> list[RaceEvent]:
        return [
            self._event(sig.event_type, Severity.INFO, {**sig.payload, **extra})
            for sig in signals
        ]

    def bind_catalog(self, catalog: Catalog, *, session_id: str | None = None) -> None:
        """Probe the catalog for capabilities and reset accumulators."""
        with self._lock:
            self._catalog = catalog
            self._schema_hash = catalog.schema_hash
            self._resolve_channels(catalog)
            self.reset()
            self._state.session.session_id = session_id
            self._state.session.car_id = catalog.car_id
            self._state.session.track_id = catalog.track_id
            log.info(
                "Race state bound to %s catalog (%d variables); capabilities: %s",
                catalog.source,
                len(catalog),
                ", ".join(
                    k
                    for k, v in self._state.capabilities.model_dump().items()
                    if v is True
                )
                or "none",
            )

    # ---- connection lifecycle -------------------------------------------
    def mark_stale(self, reason: str) -> None:
        """Telemetry stopped arriving: freeze the state and say so.

        The engine has no clock of its own -- it only moves when a frame moves
        it -- so a disconnect does not *corrupt* the state, it silently freezes
        it. That is the dangerous case: "P4, 2.1 s behind" reads identically
        whether it is current or four minutes old. Flagging it is what lets a UI
        grey out and the agents stand down.
        """
        with self._lock:
            if self._state.stale:
                return
            self._state.stale = True
            self._state.stale_reason = reason
            self._state.version += 1  # so a subscriber sees a new snapshot
        log.info("Race state marked stale: %s", reason)

    def mark_live(self) -> None:
        """Frames are flowing again. Clear the flag and the detector window.

        The window is dropped deliberately. Every frame-window detector -- lock-up,
        wheelspin, off-track, pit and lap edges -- works on consecutive samples,
        and the frame before a four-minute gap is not the predecessor of the frame
        after it. Comparing across the gap would manufacture a lap completion, a
        pit transition or a wheel-lock out of a discontinuity nobody drove.
        """
        with self._lock:
            if not self._state.stale:
                return  # already live; the window must not be thrown away
            self._state.stale = False
            self._state.stale_reason = None
            self._window.clear()
            self._traffic_sample = None
            self._alongside = None
        log.info("Race state live again; detector window cleared across the gap.")

    @property
    def stale(self) -> bool:
        return self._state.stale

    def set_session_id(self, session_id: str | None) -> None:
        """Name the session without disturbing anything else.

        Distinct from :meth:`bind_catalog`, which resets every accumulator: a
        session id arriving from the poller must not throw away the fuel model.
        It is what lets ``get_corner_detail`` find this session in the store.

        A *different* id while a segment is open is a new session, though: the
        open segment ends (``session_end``, reason ``session_changed``) and the
        next frame starts a clean one.
        """
        with self._lock:
            current = self._state.session.session_id
            changed = (
                current is not None and session_id is not None and session_id != current
            )
        if changed:
            self.end_segment("session_changed")
        with self._lock:
            self._state.session.session_id = session_id

    def set_session_info(self, info: Mapping[str, Any] | None) -> None:
        """Feed the session-info YAML so track length (and names) are known.

        Optional: without it, gaps simply fall back to the lap-time basis.
        """
        if not info:
            return
        weekend = info.get("WeekendInfo") or {}
        with self._lock:
            self._session_info = dict(info)
            self._track_ref = reference_for(info)
            if not self._places.ready:
                self._places.reference = self._track_ref
            length = _parse_track_length(weekend.get("TrackLength"))
            if length is not None:
                self._state.session.lap_length_m = length
                self._state.standings.lap_length_m = length
            name = weekend.get("TrackDisplayName") or weekend.get("TrackName")
            if name:
                self._state.session.track_name = str(name)
            self._engine_warnings.idle_rpm = _idle_rpm(info)
            # The incident limit lives in the document, not in a channel.
            self._race_control.set_limit(*rc.incident_limit_from(info))
            self._race_control_capabilities(self._state.capabilities)
            self._sync_race_control()

    def setup_snapshot(self) -> dict[str, Any]:
        """The car setup as the sim reported it, or a stated reason it is absent.

        Read straight out of the session-info YAML with no interpretation: setup
        sections differ per car, so flattening them into a fixed schema would
        either lose fields or invent them. What is returned is exactly what the
        sim said, which is what makes it citable.
        """
        with self._lock:
            info = dict(self._session_info)
        if not info:
            return {
                "available": False,
                "unavailable": "No session-info document has been supplied for this session.",
            }
        setup = info.get("CarSetup")
        driver_info = info.get("DriverInfo") or {}
        out: dict[str, Any] = {
            "available": bool(setup),
            "car_id": self._state.session.car_id,
            "track_name": self._state.session.track_name,
            "lap_length_m": self._state.session.lap_length_m,
        }
        car_scalars = {
            key: driver_info[key]
            for key in (
                "DriverCarFuelMaxLtr",
                "DriverCarMaxFuelPct",
                "DriverCarRedLine",
                "DriverCarIdleRPM",
                "DriverCarSLShiftRPM",
            )
            if key in driver_info
        }
        if car_scalars:
            out["car"] = car_scalars
        if setup:
            out["setup"] = setup
            out["update_count"] = info.get("CarSetupUpdateCount")
        else:
            out["unavailable"] = (
                "This session's info document carries no CarSetup section "
                "(iRacing omits it for some cars and for spectated sessions)."
            )
        return out

    # ------------------------------------------------------------------
    # capability probing
    # ------------------------------------------------------------------
    def _resolve_channels(self, catalog: Catalog) -> None:
        """Pick the concrete channel names this catalog offers for each group."""
        self._tyre_temp_ch = {
            c: n for c, n in ch.TYRE_TEMP.items() if n in catalog
        }
        self._tyre_press_ch = {c: n for c, n in ch.TYRE_PRESSURE.items() if n in catalog}
        if not self._tyre_press_ch:
            # Fall back to the flattened 4-element TyrePressure array form.
            cols = {col for var in catalog.variables.values() for col, _ in var.columns}
            self._tyre_press_ch = {
                c: n for c, n in ch.TYRE_PRESSURE_FLAT.items() if n in cols
            }
        self._has_session_num = ch.SESSION_NUM in catalog
        self._has_session_state = ch.SESSION_STATE in catalog
        self._has_flags = ch.SESSION_FLAGS in catalog
        self._wheel_front = [c for c in ch.FRONT_WHEELS if ch.WHEEL_SPEED[c] in catalog]
        self._wheel_rear = [c for c in ch.REAR_WHEELS if ch.WHEEL_SPEED[c] in catalog]

    def _capabilities(self, catalog: Catalog) -> Capabilities:
        missing: list[str] = []

        def has(name: str) -> bool:
            if name in catalog:
                return True
            missing.append(name)
            return False

        def has_all(names) -> bool:
            # Evaluate every name so `missing` is complete, not short-circuited.
            return all([has(n) for n in names]) if names else False

        caps = Capabilities(
            session=has_all(ch.REQUIRED["session"]),
            flags=has_all(ch.REQUIRED["flags"]),
            standings=has_all(ch.REQUIRED["standings"]),
            player=has_all(ch.REQUIRED["player"]),
            fuel=has_all(ch.REQUIRED["fuel"]),
            pit=has_all(ch.REQUIRED["pit"]),
            incidents=has_all(ch.REQUIRED["incidents"]),
            offtrack=has_all(ch.REQUIRED["offtrack"]),
            lifecycle=has_all(ch.REQUIRED["lifecycle"]),
            car_alongside=has_all(ch.REQUIRED["car_alongside"]),
            tyres=bool(self._tyre_temp_ch or self._tyre_press_ch),
            car_health=any(n in catalog for n in ch.CAR_HEALTH_ANY),
            conditions=any(n in catalog for n in ch.CONDITIONS_ANY),
            lockup=bool(self._wheel_front) and ch.BRAKE in catalog and ch.SPEED in catalog,
            wheelspin=bool(self._wheel_rear)
            and ch.THROTTLE in catalog
            and ch.SPEED in catalog,
        )
        self._race_control_capabilities(caps)
        if not caps.tyres:
            missing.extend(sorted(set(ch.TYRE_TEMP.values()) | set(ch.TYRE_PRESSURE.values())))
        if not caps.lockup:
            missing.extend(ch.WHEEL_SPEED[c] for c in ch.FRONT_WHEELS)
        if not caps.wheelspin:
            missing.extend(ch.WHEEL_SPEED[c] for c in ch.REAR_WHEELS)
        caps.missing = sorted(set(missing))
        return caps

    def _race_control_capabilities(self, caps: Capabilities) -> None:
        """Race control's four flags, and why any of them is off (stage 09).

        The incident limit is a session-info fact, not a channel, so it is re-read
        whenever the document arrives (:meth:`set_session_info`).
        """
        limit, source = rc.incident_limit_from(self._session_info)
        caps.incident_limit = caps.incidents and limit is not None
        caps.track_limits = caps.offtrack
        caps.penalties = caps.flags
        caps.blue_flag_compliance = caps.standings
        missing: dict[str, list[str]] = {}
        if not caps.incidents:
            missing["incident_limit"] = [ch.PLAYER_INCIDENTS]
        elif limit is None:
            missing["incident_limit"] = [f"{rc.INCIDENT_LIMIT_KEY}: {source}"]
        if not caps.offtrack:
            missing["track_limits"] = [ch.PLAYER_TRACK_SURFACE]
        if not caps.flags:
            missing["penalties"] = [ch.SESSION_FLAGS]
        if not caps.standings:
            # Blue-flag compliance needs the field: a replayed .ibt has no CarIdx arrays.
            missing["blue_flag_compliance"] = list(ch.REQUIRED["standings"])
        self._race_control_missing = missing

    def _sync_race_control(self) -> None:
        """Copy the monitor into ``RaceState.race_control`` (only when it changed)."""
        self._state.race_control = self._race_control.summary(
            getattr(self, "_race_control_missing", {}), self._state.player.lap
        )

    # ------------------------------------------------------------------
    # ingress
    # ------------------------------------------------------------------
    def on_frame(self, frame: Frame, catalog: Catalog) -> None:
        """Ingest one decoded tick. Safe to call from any single producer thread."""
        started = time.perf_counter()
        try:
            with self._lock:
                if catalog.schema_hash != self._schema_hash:
                    self.bind_catalog(catalog, session_id=self._state.session.session_id)
                events = self._update(frame)
                elapsed_ms = (time.perf_counter() - started) * 1000.0
                self._frames += 1
                self._avg_ms += (elapsed_ms - self._avg_ms) / self._frames
                self._max_ms = max(self._max_ms, elapsed_ms)
                self._last_frame_monotonic = time.monotonic()
                m = self._state.metrics
                m.frames = self._frames
                m.last_update_ms = round(elapsed_ms, 4)
                m.avg_update_ms = round(self._avg_ms, 4)
                m.max_update_ms = round(self._max_ms, 4)
                m.events += len(events)
        except Exception as exc:
            if not self.resilient:
                raise
            self._note_fault(frame, exc)
            return
        # Publish outside the lock: consumer callbacks must not block the loop.
        for event in events:
            self.bus.publish(event)

    def _note_fault(self, frame: Frame, exc: Exception) -> None:
        """Count a swallowed per-frame fault, and log it at most once a second.

        Rate-limited on purpose: whatever broke on this frame will break on the
        next fifty-nine as well, and a stack trace per frame at 60 Hz turns a bug
        into an outage of its own. The count is reported in
        ``state.metrics.dropped_frames``, so the failure is visible even when the
        log has moved on.
        """
        with self._lock:
            self._faults += 1
            self._last_fault = f"{type(exc).__name__}: {exc}"
            self._state.metrics.dropped_frames = self._faults
            now = time.monotonic()
            should_log = now - self._last_fault_logged >= 1.0
            if should_log:
                self._last_fault_logged = now
        if should_log:
            log.exception(
                "Race-state update failed at tick %s (%d dropped so far)",
                frame.tick, self._faults,
            )

    def snapshot(self) -> RaceState:
        """A deep, consistent copy of the current state."""
        with self._lock:
            return self._state.model_copy(deep=True)

    def driver_load(self) -> DriverLoad | None:
        """Whether the driver is braking or on a straight, and how long that lasts.

        ``None`` when nobody can say: the pedal channels are missing, or the feed has
        stopped (see :mod:`rtv.racestate.driving`). The radio reads it.
        """
        with self._lock:
            return None if self._state.stale else self._driving.load()

    def seconds_between(self, start_pct: float, end_pct: float) -> float | None:
        """Seconds between two points of the lap at the driver's own recent pace."""
        with self._lock:
            return self._driving.seconds_between(start_pct, end_pct)

    @property
    def state(self) -> RaceState:
        """The live (mutable) state object -- prefer :meth:`snapshot`."""
        return self._state

    def health(self) -> dict[str, Any]:
        """Operator-facing answer to "is the hot loop actually running?".

        Deliberately distinct from :meth:`snapshot`, which answers "what is the
        race doing". A state object full of ``None`` looks identical whether the
        session has not started, the catalog carries none of the channels we
        wanted, or frames stopped arriving four minutes ago -- and those need
        three different responses from whoever is watching.

        ``seconds_since_frame`` is the one wall-clock number in this package, and
        it is monotonic and never enters a :class:`RaceEvent`, so the replay log
        stays reproducible.
        """
        with self._lock:
            state = self._state
            last = self._last_frame_monotonic
            caps = state.capabilities
            return {
                "bound": self._catalog is not None,
                "stale": state.stale,
                "stale_reason": state.stale_reason,
                # What is *feeding* it right now, which the replay driver
                # overwrites -- not the value it was constructed with.
                "source": state.session.source,
                "session_id": state.session.session_id,
                "schema_hash": self._schema_hash,
                "resilient": self.resilient,
                "frames": self._frames,
                "events": state.metrics.events,
                "faults": self._faults,
                "last_fault": self._last_fault,
                "seconds_since_frame": (
                    round(time.monotonic() - last, 3) if last is not None else None
                ),
                "version": state.version,
                "tick": state.tick,
                "session_time": state.session_time,
                "avg_update_ms": state.metrics.avg_update_ms,
                "max_update_ms": state.metrics.max_update_ms,
                "capabilities": {
                    k: v
                    for k, v in caps.model_dump().items()
                    if isinstance(v, bool) and v
                },
                "missing_channels": len(caps.missing),
                "bus": self.bus.stats(),
            }

    # ------------------------------------------------------------------
    # the incremental update
    # ------------------------------------------------------------------
    def _update(self, frame: Frame) -> list[RaceEvent]:
        values = frame.values
        if self._state.stale:
            # A frame arrived, so we are live again whatever anyone told us. Done
            # here rather than only in mark_live() so a resume works even when
            # nothing announces it -- the frame *is* the announcement.
            self.mark_live()
        # Session segments: a SessionNum change, a session clock that went back,
        # or the first frame after a segment ended starts a clean one.
        events: list[RaceEvent] = []
        session_num = (
            det.as_int(values, ch.SESSION_NUM) if self._has_session_num else None
        )
        boundary = self._lifecycle.boundary(session_num, frame.session_time)
        if boundary is not None:
            if boundary != "start":
                # Stamped with the previous frame: that is where the segment ended.
                events.extend(
                    self._lifecycle_events(
                        self._lifecycle.end("session_changed"), cause=boundary
                    )
                )
                self._state.lifecycle = self._lifecycle.summary()
                self._ended_state = self._state.model_copy(deep=True)
            if self._lifecycle.segment > 0:
                self.reset_segment()
        self._window.append(dict(values))
        if len(self._window) > _WINDOW_TRIM_AT:
            del self._window[:-_WINDOW_KEEP]
        self._places.observe(values)
        state = self._state
        state.version += 1
        state.tick = frame.tick
        state.session_time = frame.session_time
        state.wall_time = frame.wall_time

        caps = state.capabilities
        if boundary is not None:
            events.extend(
                self._lifecycle_events(
                    self._lifecycle.begin(
                        session_num,
                        self._session_info,
                        has_state=self._has_session_state,
                        has_flags=self._has_flags,
                        reason=boundary,
                    )
                )
            )

        self._update_session(values)
        if caps.flags:
            self._update_flags(values, events)
        if caps.player:
            self._update_player(values)
            self._driving.observe(
                values,
                frame.session_time,
                lap=state.player.lap,
                pct=state.player.lap_dist_pct,
                on_pit_road=state.player.on_pit_road,
            )
        signals = self._lifecycle.observe(
            session_state=state.session.state if self._has_session_state else None,
            flag_phase=state.flags.phase,
            lap=det.as_int(values, ch.LAP),
            session_time=frame.session_time,
        )
        if signals:
            events.extend(self._lifecycle_events(signals))
        if signals or boundary is not None:
            state.lifecycle = self._lifecycle.summary()
        if caps.fuel:
            self._update_fuel_level(values)
            if state.version % self._fuel_interval == 0:
                self._recompute_fuel_plan(events)
        if caps.tyres:
            self._update_tyres(values)
        if caps.car_health:
            self._update_car_health(values)
        if caps.conditions:
            self._update_conditions(values)
        if caps.standings and (state.version % self._gap_interval == 0):
            self._update_standings(values, events)

        self._run_detectors(frame, events)
        self._check_lap_boundary(frame, events)

        for event in events:
            event.state_version = state.version
            if event.event_type.value in PLACE_EVENTS:
                place = self._places.place(place_of(event.payload))
                if place is not None:
                    event.payload["place"] = place
        return events

    # ---- section updaters ------------------------------------------------
    def _update_session(self, values: Mapping[str, Any]) -> None:
        s = self._state.session
        st = det.as_int(values, ch.SESSION_STATE)
        if st is not None:
            s.state = SESSION_STATE.get(st, f"value:{st}")
        s.time_remaining = det.as_float(values, ch.SESSION_TIME_REMAIN)
        laps = det.as_int(values, ch.SESSION_LAPS_REMAIN)
        if laps is None:
            laps = det.as_int(values, ch.SESSION_LAPS_REMAIN_FALLBACK)
        s.laps_remaining = laps if laps is not None and 0 <= laps < _LAPS_REMAIN_SENTINEL else None
        total = det.as_int(values, ch.SESSION_LAPS_TOTAL)
        s.laps_total = total if total is not None and 0 < total < _LAPS_REMAIN_SENTINEL else None

    def _update_flags(self, values: Mapping[str, Any], events: list[RaceEvent]) -> None:
        f = self._state.flags
        raw = det.as_int(values, ch.SESSION_FLAGS)
        phase, active = det.flag_phase(raw)
        f.raw = raw
        f.active = active
        now = self._state.session_time
        if phase != f.phase:
            previous = f.phase
            f.phase = phase
            f.since_session_time = now
            f.time_in_state = 0.0
            events.append(
                self._event(
                    EventType.FLAG_CHANGE,
                    severity=Severity.CRITICAL
                    if phase in (FlagPhase.RED, FlagPhase.YELLOW)
                    else Severity.INFO,
                    payload={"from": previous.value, "to": phase.value, "active": active},
                )
            )
        elif f.since_session_time is not None:
            f.time_in_state = max(0.0, now - f.since_session_time)
        if phase is not FlagPhase.GREEN:
            self._lap_all_green = False
        changes = self._race_control.observe_flags(active, now)
        for payload in changes:
            if payload["state"] == "cleared":
                severity = Severity.INFO
            elif payload["flag"] == "furled":
                severity = Severity.ADVISORY
            else:
                severity = Severity.CRITICAL
            events.append(self._event(EventType.PENALTY, severity, payload))
        if changes:
            self._sync_race_control()

    def _update_player(self, values: Mapping[str, Any]) -> None:
        p = self._state.player
        p.lap = det.as_int(values, ch.LAP)
        p.lap_dist_pct = det.as_float(values, ch.LAP_DIST_PCT)
        p.speed = det.as_float(values, ch.SPEED)
        p.gear = det.as_int(values, ch.GEAR)
        p.rpm = det.as_float(values, ch.RPM)
        p.on_pit_road = det.as_bool(values, ch.ON_PIT_ROAD)
        p.position = det.as_int(values, ch.PLAYER_CAR_POSITION)
        p.class_position = det.as_int(values, ch.PLAYER_CAR_CLASS_POSITION)
        p.incidents = det.as_int(values, ch.PLAYER_INCIDENTS)
        surface = det.as_int(values, ch.PLAYER_TRACK_SURFACE)
        p.track_surface = TRK_LOC.get(surface) if surface is not None else None
        last = det.as_float(values, ch.LAP_LAST_LAP_TIME)
        p.last_lap_time = last if (last or 0) > 0 else None
        best = det.as_float(values, ch.LAP_BEST_LAP_TIME)
        p.best_lap_time = best if (best or 0) > 0 else self._player_best

    def _update_fuel_level(self, values: Mapping[str, Any]) -> None:
        fuel = self._state.fuel
        fuel.level = det.as_float(values, ch.FUEL_LEVEL)
        pct = det.as_float(values, ch.FUEL_LEVEL_PCT)
        fuel.level_pct = pct
        if fuel.level is not None and pct is not None and pct > 0.01:
            fuel.capacity = round(fuel.level / pct, 3)
        if self._fuel_at_lap_start is None and fuel.level is not None:
            self._fuel_at_lap_start = fuel.level

    def _update_tyres(self, values: Mapping[str, Any]) -> None:
        t = self._state.tyres
        before = dict(t.temps)
        for corner, name in self._tyre_temp_ch.items():
            v = det.as_float(values, name)
            if v is not None:
                t.temps[corner] = v
                self._tyre_temp_sum[corner] = self._tyre_temp_sum.get(corner, 0.0) + v
        for corner, name in self._tyre_press_ch.items():
            v = det.as_float(values, name)
            if v is not None:
                t.pressures[corner] = v
                self._tyre_press_sum[corner] = self._tyre_press_sum.get(corner, 0.0) + v
        self._tyre_n += 1
        self._judge_tyre_temps(before)

    def _judge_tyre_temps(self, before: dict[str, float]) -> None:
        """Tell a live tyre temperature from one the sim last refreshed in the pits.

        A tyre being driven never holds one temperature to the last digit, so readings
        that stand still for ``tyre_temp_hold_s`` of driving are old ones. A change on pit
        road (the crew's reading at a stop) is a new reading, not a live sensor.
        """
        t, now = self._state.tyres, self._state.session_time
        if not t.temps:
            return
        step = max(0.0, now - self._tyre_temp_time) if self._tyre_temp_time is not None else 0.0
        self._tyre_temp_time = now
        p = self._state.player
        driving = not p.on_pit_road and (p.speed or 0.0) >= self.config.tyre_temp_min_speed_ms
        if before and t.temps != before:
            self._tyre_temp_held_s = 0.0
            t.temps_read_lap = p.lap
            if driving:
                t.temps_live = True
        elif driving:
            self._tyre_temp_held_s += min(step, 1.0)
            if self._tyre_temp_held_s >= self.config.tyre_temp_hold_s and t.temps_live is not False:
                t.temps_live = False
                t.temp_trend = {}
                t.temp_change_since_stint_start = {}
                t.temp_change_vs_previous_lap = {}
        t.temps_note = _temps_note(t.temps_live, t.temps_read_lap)

    def _update_car_health(self, values: Mapping[str, Any]) -> None:
        h = self._state.car_health
        h.oil_temp = det.as_float(values, ch.OIL_TEMP)
        h.water_temp = det.as_float(values, ch.WATER_TEMP)
        h.oil_pressure = det.as_float(values, ch.OIL_PRESS)
        h.fuel_pressure = det.as_float(values, ch.FUEL_PRESS)
        h.voltage = det.as_float(values, ch.VOLTAGE)
        h.tow_time = det.as_float(values, ch.TOW_TIME)
        warn = det.as_int(values, ch.ENGINE_WARNINGS)
        rpm = self._state.player.rpm
        if warn is None and rpm is None:
            h.engine_running, h.engine_warnings = None, []
            return
        raw = [k for k, on in decode_bitfield(ENGINE_WARNING_BITS, warn or 0).items() if on]
        session, surface = self._state.session.state, self._state.player.track_surface
        h.engine_warnings = self._engine_warnings.observe(
            raw,
            rpm=rpm,
            now=self._state.session_time,
            in_car=surface != "not_in_world",
            off_is_normal=surface == "in_pit_stall"
            or session == "cool_down"
            # Our own flag, not the leader's: a stall on the last lap still matters.
            or (session == "checkered" and self._lifecycle.player_finished is True),
            before_start=session is None or session in _PRE_START_SESSION_STATES,
        )
        h.engine_running = self._engine_warnings.running

    def _update_conditions(self, values: Mapping[str, Any]) -> None:
        c = self._state.conditions
        c.air_temp = det.as_float(values, ch.AIR_TEMP)
        track = det.as_float(values, ch.TRACK_TEMP)
        if track is None:
            track = det.as_float(values, ch.TRACK_TEMP_FALLBACK)
        c.track_temp = track
        c.air_density = det.as_float(values, ch.AIR_DENSITY)
        c.air_pressure = det.as_float(values, ch.AIR_PRESSURE)
        c.humidity = det.as_float(values, ch.REL_HUMIDITY)
        c.wind_vel = det.as_float(values, ch.WIND_VEL)
        c.wind_dir = det.as_float(values, ch.WIND_DIR)
        c.track_wetness = det.as_float(values, ch.TRACK_WETNESS)

        now = self._state.session_time
        if now - self._last_cond_sample < 1.0:
            return
        self._last_cond_sample = now
        self._cond_hist.append((now, c.air_temp, c.track_temp))
        while self._cond_hist and now - self._cond_hist[0][0] > self._trend_window_s:
            self._cond_hist.popleft()
        # Slopes are reported per minute -- the units a strategist thinks in.
        air = [(t, v) for t, v, _ in self._cond_hist if v is not None]
        trk = [(t, v) for t, _, v in self._cond_hist if v is not None]
        if len(air) >= 2:
            slope = _lstsq_slope([t for t, _ in air], [v for _, v in air])
            c.air_temp_trend = round(slope * 60.0, 5) if slope is not None else None
        if len(trk) >= 2:
            slope = _lstsq_slope([t for t, _ in trk], [v for _, v in trk])
            c.track_temp_trend = round(slope * 60.0, 5) if slope is not None else None

    # ---- standings + gaps -----------------------------------------------
    def _update_standings(
        self, values: Mapping[str, Any], events: list[RaceEvent] | None = None
    ) -> None:
        st = self._state.standings
        pcts = values.get(ch.CAR_IDX_LAP_DIST_PCT)
        if not isinstance(pcts, (list, tuple)):
            return

        def arr(name: str):
            v = values.get(name)
            return v if isinstance(v, (list, tuple)) else None

        laps = arr(ch.CAR_IDX_LAP) or arr(ch.CAR_IDX_LAP_COMPLETED)
        positions = arr(ch.CAR_IDX_POSITION)
        class_positions = arr(ch.CAR_IDX_CLASS_POSITION)
        last_times = arr(ch.CAR_IDX_LAST_LAP_TIME)
        best_times = arr(ch.CAR_IDX_BEST_LAP_TIME)
        pit = arr(ch.CAR_IDX_ON_PIT_ROAD)
        surface = arr(ch.CAR_IDX_TRACK_SURFACE)

        player_idx = det.as_int(values, ch.PLAYER_CAR_IDX)
        if player_idx is None:
            player_idx = st.player_idx
        st.player_idx = player_idx

        def at(seq, i, cast):
            if seq is None or i >= len(seq) or seq[i] is None:
                return None
            try:
                out = cast(seq[i])
            except (TypeError, ValueError):
                return None
            return out

        cars: list[CarState] = []
        for idx, raw_pct in enumerate(pcts):
            pct = None if raw_pct is None else float(raw_pct)
            if pct is None or pct < _INACTIVE_PCT:
                continue  # not in the world
            lap = at(laps, idx, int)
            last = at(last_times, idx, float)
            best = at(best_times, idx, float)
            surf = at(surface, idx, int)
            cars.append(
                CarState(
                    idx=idx,
                    is_player=(idx == player_idx),
                    position=at(positions, idx, int),
                    class_position=at(class_positions, idx, int),
                    lap=lap,
                    lap_dist_pct=pct,
                    laps_completed=(lap + pct) if lap is not None else pct,
                    last_lap_time=last if (last or 0) > 0 else None,
                    best_lap_time=best if (best or 0) > 0 else None,
                    on_pit_road=None if at(pit, idx, int) is None else bool(pit[idx]),
                    track_surface=TRK_LOC.get(surf) if surf is not None else None,
                )
            )

        basis, scale = self._gap_scale(cars)
        st.gap_basis = basis
        st.reference_lap_time = self._reference_lap_time(cars)

        # Running order: most race distance covered first.
        order = sorted(
            cars, key=lambda c: (c.laps_completed is None, -(c.laps_completed or 0.0))
        )
        player = next((c for c in order if c.is_player), None)
        if scale is not None:
            for i, car in enumerate(order):
                if car.laps_completed is None:
                    continue
                if i > 0 and order[i - 1].laps_completed is not None:
                    car.gap_ahead = round(
                        (order[i - 1].laps_completed - car.laps_completed) * scale, 3
                    )
                if i + 1 < len(order) and order[i + 1].laps_completed is not None:
                    car.gap_behind = round(
                        (car.laps_completed - order[i + 1].laps_completed) * scale, 3
                    )
                if player is not None and player.lap_dist_pct is not None:
                    delta = (car.lap_dist_pct or 0.0) - player.lap_dist_pct
                    # Wrap to the nearest half-lap: gap is a track-position gap.
                    if delta > 0.5:
                        delta -= 1.0
                    elif delta <= -0.5:
                        delta += 1.0
                    car.gap_to_player = round(delta * scale, 3)
        st.cars = order
        if events is not None:
            self._detect_rival_stops(order, player, events)

    def _detect_rival_stops(
        self, order: list[CarState], player: CarState | None, events: list[RaceEvent]
    ) -> None:
        """Edge-detect a nearby rival entering the pits.

        Standings-derived, like the blue flag: one source of truth, and testable
        offline without the sim having told us anything extra. Only rivals within
        ``rival_position_window`` places matter -- a car two laps down stopping is
        not a strategic event for us.
        """
        window = self.config.rival_position_window
        player_pos = player.position if player is not None else None
        for car in order:
            if car.is_player or car.on_pit_road is None:
                continue
            was = self._rival_pit_state.get(car.idx)
            self._rival_pit_state[car.idx] = car.on_pit_road
            if was is not False or car.on_pit_road is not True:
                continue  # not a green->pit edge (or the first sighting)
            self._note_pit_entry(car.lap_dist_pct)
            if (
                player_pos is not None
                and car.position is not None
                and abs(car.position - player_pos) > window
            ):
                continue
            events.append(
                self._event(
                    EventType.RIVAL_PITTED,
                    Severity.ADVISORY,
                    {
                        "car_idx": car.idx,
                        "position": car.position,
                        "player_position": player_pos,
                        "gap_to_player": car.gap_to_player,
                        "lap": car.lap,
                    },
                )
            )

    def _reference_lap_time(self, cars: list[CarState]) -> float | None:
        """A lap time we can defend: the player's, else the field's best."""
        p = self._state.player
        for candidate in (p.best_lap_time, self._player_best, p.last_lap_time):
            if candidate and candidate > 0:
                return candidate
        times = [c.best_lap_time for c in cars if c.best_lap_time]
        times += [c.last_lap_time for c in cars if c.last_lap_time]
        return min(times) if times else None

    def _gap_scale(self, cars: list[CarState]) -> tuple[str | None, float | None]:
        """Seconds per lap-fraction, plus the basis used to get there.

        Preference order is stability-first: a known lap time converts a
        lap-distance delta into a steady gap, whereas instantaneous speed makes
        gaps swing wildly through slow corners. If neither is available the gap
        is simply unknown -- we do not invent one.
        """
        ref = self._reference_lap_time(cars)
        if ref and ref > 0:
            return "lap_time_pct", ref
        length = self._state.session.lap_length_m
        speed = self._state.player.speed
        if length and speed and speed > 5.0:
            return "lap_length_speed", length / speed
        return None, None

    # ---- detectors -------------------------------------------------------
    def _run_detectors(self, frame: Frame, events: list[RaceEvent]) -> None:
        caps = self._state.capabilities
        window = self._window
        first_new = len(events)

        if caps.lockup:
            self._latching(
                "lockup", det.detect_lockup(window, self.config), events,
                EventType.LOCKUP, Severity.ADVISORY,
            )
        if caps.wheelspin:
            self._latching(
                "wheelspin", det.detect_wheelspin(window, self.config), events,
                EventType.WHEELSPIN, Severity.INFO,
            )
        rc_changed = False
        if caps.offtrack:
            payload = det.detect_offtrack(window)
            if payload:
                events.append(
                    self._event(EventType.OFFTRACK, Severity.ADVISORY, payload)
                )
                rc_changed = True
                limits = self._race_control.observe_off(
                    lap=self._state.player.lap,
                    session_time=self._state.session_time,
                    lap_dist_pct=payload.get("lap_dist_pct"),
                )
                if limits:
                    events.append(self._event(EventType.TRACK_LIMITS, Severity.ADVISORY, limits))
        if caps.incidents:
            count = self._state.player.incidents
            stage = None
            if count != self._race_control.incidents:
                rc_changed = True
                stage = self._race_control.observe_incidents(count)
            payload = det.detect_incident(window)
            if payload:
                limit = self._race_control.limit
                if limit is not None:
                    # A known limit makes the count a race-control read-out.
                    payload["incident_limit"] = limit
                    payload["incidents_remaining"] = self._race_control.remaining()
                    payload["incident_stage"] = self._race_control.stage
                events.append(
                    self._event(EventType.INCIDENT, Severity.CRITICAL, payload)
                )
            if stage:
                events.append(
                    self._event(
                        EventType.INCIDENT_LIMIT,
                        Severity.ADVISORY if stage["stage"] == "approaching" else Severity.CRITICAL,
                        stage,
                    )
                )
        if rc_changed:
            self._sync_race_control()
        if caps.pit:
            self._pit_transitions(events)
        if caps.standings:
            blue = det.detect_blue_flag(self._state.standings, self.config)
            self._latching(
                "blue_flag",
                blue,
                events,
                EventType.BLUE_FLAG,
                Severity.ADVISORY,
                cooldown=5.0,
            )
            me = next((c for c in self._state.standings.cars if c.is_player), None)
            ignored = self._race_control.observe_blue(
                blue, me.laps_completed if me is not None else None, self._state.session_time
            )
            if ignored:
                events.append(
                    self._event(EventType.BLUE_FLAG_IGNORED, Severity.ADVISORY, ignored)
                )
            self._check_traffic(events)
        if caps.car_health:
            self._check_car_health(events)
        if caps.car_alongside:
            self._check_alongside(frame, events)
        self._aggregate_recurrence(events, first_new)

    def reopen_recurrence(self, issue: str, corner: str) -> None:
        """A ``recurring_issue`` reached nobody: report it again at the next repeat."""
        with self._lock:
            self._recurrence.reopen(issue, corner)

    def _aggregate_recurrence(self, events: list[RaceEvent], first_new: int) -> None:
        """Fold this frame's one-off findings into per-corner recurrence.

        Deliberately downstream of the detectors: the singles still reach the bus
        (the UI wants them), but an agent is only woken by the aggregate.
        """
        p = self._state.player
        found: list[RaceEvent] = []
        for event in events[first_new:]:
            if event.event_type.value not in det.RECURRING_ISSUE_TYPES:
                continue
            payload = self._recurrence.record(
                event.event_type.value,
                lap=p.lap,
                session_time=self._state.session_time,
                lap_dist_pct=p.lap_dist_pct,
                payload=event.payload,
            )
            if payload is not None:
                found.append(
                    self._event(EventType.RECURRING_ISSUE, Severity.ADVISORY, payload)
                )
        events.extend(found)

    def _check_traffic(self, events: list[RaceEvent]) -> None:
        """Nearest car that is close *and* closing, sampled about once a second."""
        now = self._state.session_time
        basis = self._state.standings.gap_basis
        gaps = {
            car.idx: car.gap_to_player
            for car in self._state.standings.cars
            if car.gap_to_player is not None and not car.is_player
        }
        if not gaps or basis is None:
            return
        previous = self._traffic_sample
        if previous is None:
            self._traffic_sample = (now, gaps, basis)
            return
        dt = now - previous[0]
        if dt < self.config.traffic_sample_s:
            return
        self._traffic_sample = (now, gaps, basis)
        if previous[2] != basis:
            # The gap *basis* changed (a lap time became known, so gaps stopped
            # being derived from instantaneous speed). Every gap moved at once and
            # none of the cars did: comparing across that is measuring our own
            # arithmetic, not the race.
            return
        self._latching(
            "traffic_close",
            det.detect_closing_traffic(
                self._state.standings, previous[1], dt, self.config
            ),
            events,
            EventType.TRAFFIC_CLOSE,
            Severity.ADVISORY,
            cooldown=10.0,
        )

    def _check_alongside(self, frame: Frame, events: list[RaceEvent]) -> None:
        """Every change of the sim's own left/right proximity sensor, every frame.

        Not decimated like the standings: a car alongside is a sub-second fact,
        and this is one integer compare per tick.
        """
        raw = det.as_int(frame.values, ch.CAR_LEFT_RIGHT)
        self._alongside, payload = det.detect_car_alongside(self._alongside, raw)
        if payload is None:
            return
        severity = Severity.INFO if payload["side"] == "clear" else Severity.ADVISORY
        events.append(self._event(EventType.CAR_ALONGSIDE, severity, payload))

    def _check_car_health(self, events: list[RaceEvent]) -> None:
        """Latched by *finding*: a new warning fires even while an older one is still on."""
        payload = det.detect_car_health(self._state.car_health, self.config)
        current = (
            frozenset(payload.get("warnings") or [payload["measure"]]) if payload else frozenset()
        )
        news, self._health_latched = current - self._health_latched, current
        if not news:
            return
        events.append(
            self._event(
                EventType.CAR_HEALTH_WARNING,
                Severity.CRITICAL if payload.get("critical") else Severity.ADVISORY,
                payload,
            )
        )

    def _latching(
        self,
        name: str,
        payload: dict | None,
        events: list[RaceEvent],
        event_type: EventType,
        severity: Severity,
        cooldown: float | None = None,
    ) -> None:
        """Fire once per episode: re-arm only after the condition clears."""
        if payload is None:
            self._latched.discard(name)
            return
        if name in self._latched:
            return
        gap = cooldown if cooldown is not None else self._event_cooldown_s
        now = self._state.session_time
        if now - self._last_fire.get(name, -1e9) < gap:
            return
        self._latched.add(name)
        self._last_fire[name] = now
        events.append(self._event(event_type, severity, payload))

    def _note_pit_entry(self, pct: float | None) -> None:
        if pct is not None and 0.0 <= pct <= 1.0:
            self._pit_entry_pcts.append(float(pct))
            del self._pit_entry_pcts[:-32]

    @property
    def pit_entry_pct(self) -> float | None:
        """Where pit road starts, as a lap fraction, once a car has been seen entering it.

        Measured, not configured: the median lap fraction at which any car's
        ``OnPitRoad`` went true this session. ``None`` before the first entry
        (an ``.ibt`` has the player's own stops only). The radio uses it to drop
        a box call once the car has passed the entry (:mod:`rtv.pitwall.validity`).
        """
        with self._lock:
            values = sorted(self._pit_entry_pcts)
        if not values:
            return None
        mid = len(values) // 2
        return values[mid] if len(values) % 2 else (values[mid - 1] + values[mid]) / 2

    def _pit_transitions(self, events: list[RaceEvent]) -> None:
        transition = det.detect_pit_transition(self._window)
        if transition is None:
            return
        p = self._state.player
        if transition == "entry":
            self._lap_had_pit = True
            self._note_pit_entry(p.lap_dist_pct)
            events.append(
                self._event(
                    EventType.PIT_ENTRY,
                    Severity.INFO,
                    {"lap": p.lap, "stint": p.stint, "fuel": self._state.fuel.level},
                )
            )
        else:
            self._lap_had_pit = True
            p.stint += 1
            p.laps_on_tyres = 0
            p.stint_start_lap = p.lap
            self._stint_temp_laps.clear()
            self._stint_press_laps.clear()
            # Trends describe the set that just came off; on new rubber they are
            # not merely stale, they are about a different tyre.
            self._state.tyres.stint_laps = 0
            self._state.tyres.temp_trend = {}
            self._state.tyres.pressure_trend = {}
            self._state.tyres.temp_change_since_stint_start = {}
            self._state.tyres.pressure_change_since_stint_start = {}
            self._state.tyres.temp_change_vs_previous_lap = {}
            self._state.tyres.pressure_change_vs_previous_lap = {}
            self._tyre_latched = None  # a new set is a new band question
            # A refuel re-arms the fuel warnings.
            self._fuel_critical_announced = False
            self._pit_window_announced = False
            self._pit_window_closing_announced = False
            self._fuel_margin_announced = False
            self._fuel_at_lap_start = self._state.fuel.level
            events.append(
                self._event(
                    EventType.PIT_EXIT,
                    Severity.INFO,
                    {"lap": p.lap, "stint": p.stint, "fuel": self._state.fuel.level},
                )
            )
            events.append(
                self._event(
                    EventType.STINT_START,
                    Severity.INFO,
                    {"stint": p.stint, "lap": p.lap},
                )
            )
            self._refresh_plan(events, pit_exit=True)

    # ---- race plan -------------------------------------------------------
    def _refresh_plan(self, events: list[RaceEvent], *, pit_exit: bool = False) -> None:
        """Derive or refresh the race plan (race segments only); emit ``plan_revised``."""
        state = self._state
        old = state.plan.version if state.plan is not None else None
        revision = race_plan.refresh_plan(
            state,
            pit_exit=pit_exit,
            pit_lane_loss_s=self.pit_lane_loss_s,
            # A scripted regulation (eval rehearsals only) is on the bus like any event.
            events=self._regulation_events(),
        )
        if revision is not None:
            events.append(self._plan_event(revision, old))

    def _regulation_events(self) -> list[RaceEvent]:
        """The regulation changes and pit exits in the ring buffer, for the plan.

        Only the race director emits ``regulation_change`` (``rtv.director``, eval
        path), so on a live session this is the pit exits alone and changes nothing.
        """
        kinds = (EventType.REGULATION_CHANGE, EventType.PIT_EXIT)
        return [e for e in self.bus.history() if e.event_type in kinds]

    def _plan_event(self, revision: Any, old_version: int | None) -> RaceEvent:
        return self._event(
            EventType.PLAN_REVISED,
            Severity.INFO,
            {
                "old_version": old_version,
                "new_version": revision.version,
                "provenance": revision.provenance,
                "agent": revision.agent,
                "changes": revision.changes,
                "rationale": revision.rationale,
                "lap": revision.lap,
            },
        )

    def propose_plan_revision(
        self,
        proposal: Mapping[str, Any],
        *,
        agent: str = "strategist",
        state: RaceState | None = None,
        events: list[RaceEvent] | tuple[RaceEvent, ...] = (),
    ) -> race_plan.ProposalOutcome:
        """Check a plan proposal and apply it if it passes (:func:`race_plan.propose_revision`).

        ``state`` is the snapshot the proposing agent was shown; the checks run against
        it, the write goes to the live plan. An accepted revision publishes a
        ``plan_revised`` event on :attr:`bus`; a rejected one changes nothing.
        """
        with self._lock:
            old = self._state.plan.version if self._state.plan is not None else None
            outcome = race_plan.propose_revision(
                self._state,
                proposal,
                agent=agent,
                events=events,
                pit_lane_loss_s=self.pit_lane_loss_s,
                check_state=state,
            )
            event = self._plan_event(outcome.revision, old) if outcome.accepted else None
            if event is not None:
                event.state_version = self._state.version
        if event is not None:
            self.bus.publish(event)
        return outcome

    # ---- lap boundary ----------------------------------------------------
    def _check_lap_boundary(self, frame: Frame, events: list[RaceEvent]) -> None:
        completion = det.detect_lap_completion(self._window)
        if completion is None:
            return
        lap = completion["lap"]
        lap_time = completion["lap_time"]
        if lap_time is None and self._lap_started_at is not None:
            # The official time has not been published yet (see the detector);
            # start-to-start session time is the same lap to one frame.
            lap_time = round(frame.session_time - self._lap_started_at, 3)
        self._lap_started_at = frame.session_time
        p = self._state.player
        self._race_control.roll_lap(completion.get("new_lap"))
        self._sync_race_control()

        events.append(
            self._event(
                EventType.LAP_COMPLETED,
                Severity.INFO,
                {
                    "lap": lap,
                    "lap_time": lap_time,
                    "stint": p.stint,
                    "green": self._lap_all_green and not self._lap_had_pit,
                },
            )
        )

        self._state.laps.append(
            LapRecord(
                lap=lap,
                lap_time=lap_time,
                stint=p.stint,
                stint_lap=1 + sum(1 for r in self._state.laps if r.stint == p.stint),
                green=self._lap_all_green,
                pit=self._lap_had_pit,
                session_time=round(frame.session_time, 3),
            )
        )
        del self._state.laps[:-MAX_LAP_RECORDS]

        if lap_time:
            if self._player_best is None or lap_time < self._player_best:
                self._player_best = lap_time
                p.best_lap_time = lap_time
                events.append(
                    self._event(
                        EventType.PERSONAL_BEST,
                        Severity.INFO,
                        {"lap": lap, "lap_time": lap_time},
                    )
                )
            if self._session_best is None or lap_time < self._session_best:
                self._session_best = lap_time
                events.append(
                    self._event(
                        EventType.SESSION_FASTEST_LAP,
                        Severity.INFO,
                        {"lap": lap, "lap_time": lap_time},
                    )
                )

        clean = self._lap_all_green and not self._lap_had_pit
        if self._places.lap_done(lap, clean=clean and bool(lap_time)):
            self._state.track = TrackState(
                corner_map_lap=self._places.lap,
                provisional=False,
                corners=[CornerRef(**c) for c in self._places.corners],
                stretches=[NamedStretch(**s) for s in self._places.stretches],
                lap_length_m=self._places.length_m,
            )
        if clean:
            p.laps_on_tyres += 1
            if lap_time:
                self._clean_lap_times.append(lap_time)
        self._roll_fuel(lap, clean, events)
        self._roll_tyres(lap, clean)
        self._check_tyre_band(events)
        self._refresh_plan(events)

        # A stint milestone is a *lap-count* event, not a timer: it is the
        # deterministic cadence the strategist is allowed to wake up on.
        every = self.config.stint_milestone_laps
        if clean and every > 0 and p.laps_on_tyres > 0 and p.laps_on_tyres % every == 0:
            events.append(
                self._event(
                    EventType.STINT_LAP_MILESTONE,
                    Severity.INFO,
                    {
                        "lap": lap,
                        "stint": p.stint,
                        "laps_on_tyres": p.laps_on_tyres,
                        "every": every,
                        "lap_time": lap_time,
                        "fuel_per_lap": self._state.fuel.per_lap,
                    },
                )
            )

        # Re-arm the per-lap accumulators for the lap now starting.
        self._last_lap = completion["new_lap"]
        self._lap_had_pit = False
        self._lap_all_green = self._state.flags.phase is FlagPhase.GREEN
        self._tyre_temp_sum = {}
        self._tyre_press_sum = {}
        self._tyre_n = 0

    def _roll_fuel(self, lap: int, clean: bool, events: list[RaceEvent]) -> None:
        fuel = self._state.fuel
        if not self._state.capabilities.fuel:
            return
        level = fuel.level
        if level is not None and self._fuel_at_lap_start is not None and clean:
            used = self._fuel_at_lap_start - level
            if used > 0:
                self._fuel_used.append(used)
        if level is not None:
            self._fuel_at_lap_start = level

        samples = list(self._fuel_used)
        fuel.samples = len(samples)
        fuel.per_lap = round(_mean(samples), 4) if samples else None
        std = _stdev(samples)
        fuel.per_lap_std = round(std, 4) if std is not None else None
        # This frame is the first of the new lap, but LapDistPct can still read
        # 0.99x for a frame or two around the line: the car is *at* the line.
        # Mid-lap refreshes count from the car's position instead (lap_left), as
        # counting whole laps while the tank drained made the margin fall by up
        # to a lap inside every lap: on the Spa replay it dipped under the 1-lap
        # threshold right after the stop and fired fuel_margin_low.
        self._recompute_fuel_plan(events, at_line=True)

    def _reference_pace(self) -> float | None:
        """Median of recent clean laps, else the last or best lap."""
        if self._clean_lap_times:
            ordered = sorted(self._clean_lap_times)
            mid = len(ordered) // 2
            if len(ordered) % 2:
                return ordered[mid]
            return (ordered[mid - 1] + ordered[mid]) / 2.0
        p = self._state.player
        return p.last_lap_time or p.best_lap_time

    def _recompute_fuel_plan(self, events: list[RaceEvent], *, at_line: bool = False) -> None:
        fuel = self._state.fuel
        state = self._state
        per_lap = fuel.per_lap
        level = fuel.level
        if not per_lap or per_lap <= 0 or level is None:
            return

        laps_in_tank = level / per_lap
        fuel.laps_remaining = round(laps_in_tank, 3)
        left = 1.0 if at_line else lap_left(state)

        # Laps still to run, as a distance from the car's position: the flags
        # first, then the sim's own counter, else the clock. The flags settle the
        # end of a timed race, where the clock is useless: iRacing sends -1 once
        # it runs out and then starts a new countdown, which read as two more
        # laps on the Spa replay's last lap.
        laps_to_finish: float | None = None
        phase = state.flags.phase
        pace = self._reference_pace()
        if phase is FlagPhase.CHECKERED:
            laps_to_finish = 0.0
        elif phase is FlagPhase.WHITE:
            laps_to_finish = left
        elif state.session.laps_remaining is not None:
            # The sim's counter includes the lap being run.
            laps_to_finish = max(0, state.session.laps_remaining - 1) + left
        elif state.session.time_remaining is not None and pace:
            # A timed race ends at the first crossing after the clock reaches
            # zero. Checked on the Spa file: the white came out at the line with
            # 98 s left and the race ended one lap later.
            after_this_lap = max(0.0, state.session.time_remaining - left * pace)
            laps_to_finish = left + math.ceil(after_this_lap / pace - _LAP_EPS)
        fuel.laps_to_finish = round(laps_to_finish, 3) if laps_to_finish is not None else None

        if laps_to_finish is not None:
            fuel.fuel_to_finish = round(laps_to_finish * per_lap, 3)
            fuel.margin_l = round(level - fuel.fuel_to_finish, 3)
            fuel.margin_laps = round(fuel.laps_remaining - laps_to_finish, 3)

        current_lap = state.player.lap
        if current_lap is not None:
            # The last lap whose end the car still reaches: the rest of this lap,
            # then whole laps. Counting the full tank from the line here made the
            # bound one lap late (lap 14 at Spa, where the car would have run dry
            # on lap 14).
            fuel.pit_window_latest_lap = current_lap + max(
                0, math.floor(laps_in_tank - left + _FUEL_EPS_LAPS)
            )
            if fuel.capacity and laps_to_finish is not None:
                # Stopping earlier than this leaves more laps than a full tank
                # can cover, so it would force a second stop.
                shortfall = laps_to_finish - left - (fuel.capacity / per_lap)
                fuel.pit_window_earliest_lap = current_lap + max(
                    0, math.ceil(shortfall - _FUEL_EPS_LAPS)
                )
            else:
                fuel.pit_window_earliest_lap = None

        # "Open" means a stop is actually *needed* and may be taken now. Without
        # the margin test the window would also read open when the car is
        # already carrying enough fuel to see the flag -- true, but useless
        # advice, and it would re-announce after every stop.
        stop_required = fuel.margin_laps is not None and fuel.margin_laps < 0
        was_open = fuel.window_open
        fuel.window_open = bool(
            stop_required
            and fuel.pit_window_earliest_lap is not None
            and fuel.pit_window_latest_lap is not None
            and current_lap is not None
            and fuel.pit_window_earliest_lap <= current_lap <= fuel.pit_window_latest_lap
        )
        if fuel.window_open and not was_open and not self._pit_window_announced:
            self._pit_window_announced = True
            events.append(
                self._event(
                    EventType.PIT_WINDOW_OPEN,
                    Severity.ADVISORY,
                    {
                        "lap": current_lap,
                        "earliest_lap": fuel.pit_window_earliest_lap,
                        "latest_lap": fuel.pit_window_latest_lap,
                        "laps_remaining": fuel.laps_remaining,
                        "per_lap": per_lap,
                    },
                )
            )

        # The window is *closing* once the run-dry bound is within reach. Distinct
        # from "open": open says a stop is available, closing says it is now urgent.
        if (
            fuel.window_open
            and not self._pit_window_closing_announced
            and fuel.pit_window_latest_lap is not None
            and current_lap is not None
            and current_lap >= fuel.pit_window_latest_lap - self.config.pit_window_closing_laps
        ):
            self._pit_window_closing_announced = True
            events.append(
                self._event(
                    EventType.PIT_WINDOW_CLOSING,
                    Severity.ADVISORY,
                    {
                        "lap": current_lap,
                        "latest_lap": fuel.pit_window_latest_lap,
                        "laps_remaining": fuel.laps_remaining,
                        "per_lap": per_lap,
                    },
                )
            )

        # Margin is slack against the *finish*, not against running dry: it can go
        # negative many laps before fuel_critical, and that is the strategist's cue.
        if (
            fuel.margin_laps is not None
            and fuel.margin_laps < self.config.fuel_margin_laps
            and not self._fuel_margin_announced
        ):
            self._fuel_margin_announced = True
            events.append(
                self._event(
                    EventType.FUEL_MARGIN_LOW,
                    Severity.ADVISORY,
                    {
                        "lap": current_lap,
                        "margin_laps": fuel.margin_laps,
                        "margin_l": fuel.margin_l,
                        "threshold_laps": self.config.fuel_margin_laps,
                        "per_lap": per_lap,
                    },
                )
            )

        # Low fuel that still reaches the flag is not critical: on the last lap
        # it would have the strategist calling a stop the car doesn't need.
        reaches_flag = fuel.margin_laps is not None and fuel.margin_laps >= 0
        if (
            fuel.laps_remaining is not None
            and fuel.laps_remaining < self.config.fuel_critical_laps
            and not reaches_flag
            and not self._fuel_critical_announced
        ):
            self._fuel_critical_announced = True
            events.append(
                self._event(
                    EventType.FUEL_CRITICAL,
                    Severity.CRITICAL,
                    {
                        "lap": current_lap,
                        "level": level,
                        "laps_remaining": fuel.laps_remaining,
                    },
                )
            )

    def _check_tyre_band(self, events: list[RaceEvent]) -> None:
        """Evaluated at the lap boundary, because that is when a trend changes.

        Latched by measure and re-armed on new rubber, so a stint that runs hot
        produces one advisory rather than one per lap.
        """
        if not self._state.capabilities.tyres:
            return
        tyres = self._state.tyres
        if tyres.temps_live is None:
            # The start line comes seconds after the grid: too soon to know whether the
            # readings are from before the race, so no alarm rests on them yet.
            tyres = tyres.model_copy(update={"temps_live": False})
        payload = det.detect_tyre_condition(tyres, self.config)
        if payload is None:
            self._tyre_latched = None
            return
        if self._tyre_latched == payload["measure"]:
            return
        self._tyre_latched = payload["measure"]
        events.append(
            self._event(EventType.TYRE_OUT_OF_BAND, Severity.ADVISORY, payload)
        )

    def _roll_tyres(self, lap: int, clean: bool) -> None:
        t = self._state.tyres
        if not self._state.capabilities.tyres or self._tyre_n == 0:
            return
        n = self._tyre_n
        if self._tyre_temp_sum:
            self._stint_temp_laps.append(
                (lap, {c: v / n for c, v in self._tyre_temp_sum.items()})
            )
        if self._tyre_press_sum:
            self._stint_press_laps.append(
                (lap, {c: v / n for c, v in self._tyre_press_sum.items()})
            )
        t.stint_laps = len(self._stint_temp_laps) or len(self._stint_press_laps)
        # An old reading averaged over a lap is the same number every lap: a trend of zero
        # drawn from it would read as "temperatures steady".
        temp_laps = [] if t.temps_live is False else self._stint_temp_laps
        t.temp_trend = _corner_trends(temp_laps)
        t.pressure_trend = _corner_trends(self._stint_press_laps)
        t.temp_change_since_stint_start = _corner_change(temp_laps, 0)
        t.pressure_change_since_stint_start = _corner_change(self._stint_press_laps, 0)
        t.temp_change_vs_previous_lap = _corner_change(temp_laps, -2)
        t.pressure_change_vs_previous_lap = _corner_change(self._stint_press_laps, -2)

    # ---- helpers ---------------------------------------------------------
    def _event(
        self, event_type: EventType, severity: Severity, payload: dict
    ) -> RaceEvent:
        return RaceEvent(
            event_type=event_type,
            tick=self._state.tick,
            session_time=self._state.session_time,
            lap=self._state.player.lap,
            severity=severity,
            payload=payload,
        )


def _temps_note(live: bool | None, read_lap: int | None) -> str | None:
    """What an agent must know about ``TyreState.temps`` before quoting it."""
    if live:
        return None
    if live is None:
        return (
            "Not yet known whether these temperatures are current: the car has not driven "
            "long enough to tell. Do not call them steady or judge the tyres by them."
        )
    taken = "before this session" if read_lap is None else f"in the pits on lap {read_lap}"
    return (
        f"Old reading, taken {taken}: this car's tyre temperatures do not update while it "
        "drives. It does not say what the tyres are doing now, steady or not."
    )


def _corner_change(samples: list[tuple[int, dict[str, float]]], ref: int) -> dict[str, float]:
    """Per corner, the last lap mean minus the lap mean at index ``ref`` (0 or -2)."""
    if len(samples) < 2:
        return {}
    last, then = samples[-1][1], samples[ref][1]
    return {c: round(v - then[c], 2) for c, v in last.items() if c in then}


def _corner_trends(samples: list[tuple[int, dict[str, float]]]) -> dict[str, float]:
    """Least-squares slope per corner across the stint, in units per lap."""
    if len(samples) < 2:
        return {}
    laps = [float(lap) for lap, _ in samples]
    out: dict[str, float] = {}
    for corner in samples[-1][1]:
        ys = [vals[corner] for _, vals in samples if corner in vals]
        if len(ys) != len(laps):
            continue
        slope = _lstsq_slope(laps, ys)
        if slope is not None:
            out[corner] = round(slope, 4)
    return out


def _parse_track_length(raw: Any) -> float | None:
    """``"3.70 km"`` -> ``3700.0``. Returns None for anything unparseable."""
    if raw is None:
        return None
    text = str(raw).strip().lower()
    try:
        if text.endswith("km"):
            return float(text[:-2].strip()) * 1000.0
        if text.endswith("mi"):
            return float(text[:-2].strip()) * 1609.344
        if text.endswith("m"):
            return float(text[:-1].strip())
        return float(text) * 1000.0  # iRacing reports kilometres by default
    except ValueError:
        return None
