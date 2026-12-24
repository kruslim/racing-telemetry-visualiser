"""The race-state schema: one versioned :class:`RaceState` plus the event types.

These Pydantic models are the whole public contract of the pitwall's hot loop.
Downstream stages (strategist / vehicle engineer / spotter / coach agents) read
``RaceState`` snapshots and subscribe to ``RaceEvent``s -- they never touch raw
60 Hz frames, exactly as the Layer-1 ``LapFindings`` shield the coach from them.

Grounding rule enforced throughout: a field is ``None`` unless a channel present
in this session's runtime catalog produced it, and :class:`Capabilities` records
which groups were backed by real channels. Nothing is estimated into existence.
"""

from __future__ import annotations

from enum import StrEnum
from typing import Any, Literal

from pydantic import BaseModel, Field


class Severity(StrEnum):
    INFO = "info"
    ADVISORY = "advisory"
    CRITICAL = "critical"


class EventType(StrEnum):
    """Every event the deterministic detectors can emit (the event catalog)."""

    FLAG_CHANGE = "flag_change"
    SESSION_STATE_CHANGE = "session_state_change"
    LAP_COMPLETED = "lap_completed"
    PERSONAL_BEST = "personal_best"
    SESSION_FASTEST_LAP = "session_fastest_lap"
    LOCKUP = "lockup"
    WHEELSPIN = "wheelspin"
    OFFTRACK = "offtrack"
    INCIDENT = "incident"
    PIT_ENTRY = "pit_entry"
    PIT_EXIT = "pit_exit"
    STINT_START = "stint_start"
    PIT_WINDOW_OPEN = "pit_window_open"
    PIT_WINDOW_CLOSING = "pit_window_closing"
    FUEL_MARGIN_LOW = "fuel_margin_low"
    FUEL_CRITICAL = "fuel_critical"
    STINT_LAP_MILESTONE = "stint_lap_milestone"
    RIVAL_PITTED = "rival_pitted"
    BLUE_FLAG = "blue_flag"
    #: A one-off lockup is noise; the same one at the same corner three laps
    #: running is a finding. Aggregated deterministically before any agent wakes.
    RECURRING_ISSUE = "recurring_issue"
    TYRE_OUT_OF_BAND = "tyre_out_of_band"
    CAR_HEALTH_WARNING = "car_health_warning"
    TRAFFIC_CLOSE = "traffic_close"
    #: iRacing's own proximity sensor (``CarLeftRight``) changed: a car (or two)
    #: is now alongside on the left or right, or the sides are clear again. The
    #: one lateral signal the sim exposes; live telemetry only (``.ibt`` files do
    #: not record it). ``payload.side`` is the new state, ``payload.from`` the old.
    CAR_ALONGSIDE = "car_alongside"
    #: Director-only (see :mod:`rtv.director`). No detector emits these two: the
    #: catalog contract in ``racestate/channels.py`` has no channel that would
    #: say "rain is coming in ten minutes" or "a mandatory stop is now required",
    #: and inferring one from a temperature drift would be the invented figure
    #: this codebase refuses everywhere else. They exist so a scripted scenario
    #: can express a weather step or a regulation change *as an ordinary event*,
    #: which is what makes the director seam need no special case downstream.
    WEATHER_CHANGE = "weather_change"
    REGULATION_CHANGE = "regulation_change"
    #: Vision-only (see :mod:`rtv.vision.live`). No detector emits it and the
    #: engine never reads it: a VLM's words about a moment the telemetry already
    #: flagged, number-free, ``payload.source == "vision"``. Spotter and coach may
    #: take it, always at the lowest radio priority.
    VISUAL_OBSERVATION = "visual_observation"
    #: Session lifecycle (see :mod:`rtv.racestate.lifecycle`). Emitted by the
    #: engine from SessionNum, SessionState, the flag phase and the lap counter.
    #: No agent is woken by them; the orchestrator uses them to arm and disarm
    #: under RTV_PITWALL_AUTONOMOUS, and services uses them to cut journal runs.
    SESSION_START = "session_start"
    SESSION_GREEN = "session_green"
    SESSION_CHECKERED = "session_checkered"
    SESSION_END = "session_end"
    #: The race plan changed (:mod:`rtv.racestate.plan`): a derived refresh or an
    #: accepted strategist proposal. ``payload`` says what changed, why, and the old
    #: and new plan version. No agent is woken by it.
    PLAN_REVISED = "plan_revised"
    #: Not a detector event: the driver asked the pitwall something (push-to-talk
    #: or the desktop text box). ``payload.text`` is the question, ``payload.owner``
    #: the agent the router chose, ``payload.intent`` a template lookup or ``None``,
    #: ``payload.question_id`` the driver transcript's radio ``message_id``. See
    #: :mod:`rtv.pitwall.questions`. On the bus so the journal records it.
    DRIVER_QUESTION = "driver_question"
    #: Race control (stage 09, :mod:`rtv.racestate.race_control`). Aggregates of
    #: what the stewards would see, computed in the engine before any agent wakes.
    #: ``incident_limit``: the player's incident count crossed a stage against the
    #: session's limit (``approaching``, ``final`` = one 4x from it, ``reached``).
    INCIDENT_LIMIT = "incident_limit"
    #: Repeated off-tracks inside a window of laps (from the offtrack detector).
    TRACK_LIMITS = "track_limits"
    #: A driver flag on the player changed (SessionFlags black, furled, repair,
    #: disqualify): ``payload.flag``, ``payload.state`` ``shown`` or ``cleared``.
    PENALTY = "penalty"
    #: A car lapping us stayed within the blue-flag gap for N corners. Needs
    #: CarIdx standings, so it never fires on a replayed ``.ibt``.
    BLUE_FLAG_IGNORED = "blue_flag_ignored"


class FlagPhase(StrEnum):
    """Coarse race phase distilled from the SessionFlags bitfield."""

    UNKNOWN = "unknown"
    GREEN = "green"
    YELLOW = "yellow"
    RED = "red"
    WHITE = "white"
    CHECKERED = "checkered"


class RaceEvent(BaseModel):
    """A single deterministic observation, timestamped in session time.

    ``state_version`` pins the event to the :class:`RaceState` version that was
    current when it fired, so a consumer can always fetch the exact context.
    Deliberately contains no wall-clock field: replaying the same session twice
    must produce a byte-identical event sequence.
    """

    event_type: EventType
    tick: int
    session_time: float
    lap: int | None = None
    severity: Severity = Severity.INFO
    payload: dict[str, Any] = Field(default_factory=dict)
    state_version: int = 0

    @property
    def key(self) -> str:
        """Stable discriminator used by tests/smoke: ``flag_change:yellow``."""
        if self.event_type is EventType.FLAG_CHANGE:
            return f"{self.event_type.value}:{self.payload.get('to')}"
        if self.event_type is EventType.CAR_ALONGSIDE:
            return f"{self.event_type.value}:{self.payload.get('side')}"
        return self.event_type.value

    def to_api(self) -> dict[str, Any]:
        return {**self.model_dump(mode="json"), "key": self.key}


class Capabilities(BaseModel):
    """Which state groups this session's catalog can actually support."""

    session: bool = False
    flags: bool = False
    standings: bool = False
    player: bool = False
    fuel: bool = False
    tyres: bool = False
    car_health: bool = False
    conditions: bool = False
    pit: bool = False
    # detector-level capabilities
    lockup: bool = False
    wheelspin: bool = False
    offtrack: bool = False
    incidents: bool = False
    #: Session lifecycle: SessionNum, SessionState and SessionFlags all present.
    #: Without them a transition the catalog cannot back leaves the lifecycle
    #: state "unknown" (see :mod:`rtv.racestate.lifecycle`).
    lifecycle: bool = False
    #: ``CarLeftRight`` is present (live sessions only), so ``car_alongside`` fires.
    car_alongside: bool = False
    #: Race control (stage 09). ``incident_limit``: the incident counter exists
    #: *and* the session-info YAML gives a numeric ``IncidentLimit``.
    #: ``track_limits``: the offtrack detector runs. ``penalties``: SessionFlags is
    #: present, so the player's black / furled / repair / DQ bits are read.
    #: ``blue_flag_compliance``: CarIdx standings exist. Why one is False is in
    #: :attr:`RaceState.race_control` ``.missing``.
    incident_limit: bool = False
    track_limits: bool = False
    penalties: bool = False
    blue_flag_compliance: bool = False
    #: Channels the engine looked for and did not find, for operator diagnosis.
    missing: list[str] = Field(default_factory=list)


class SessionSummary(BaseModel):
    session_id: str | None = None
    source: str = "live"  # "live" | "replay"
    state: str | None = None  # decoded SessionState label
    time_remaining: float | None = None
    laps_remaining: int | None = None
    laps_total: int | None = None
    car_id: str | None = None
    track_id: str | None = None
    track_name: str | None = None
    lap_length_m: float | None = None


class LifecycleSummary(BaseModel):
    """Where the current session segment is (:mod:`rtv.racestate.lifecycle`)."""

    #: idle | practice | qualify | race | pre_green | green | checkered |
    #: cool_down | ended | unknown
    state: str = "idle"
    #: Segments started since the engine was last reset (1 = the first).
    segment: int = 0
    session_num: int | None = None
    #: practice | qualify | race, or None when the session-info document does
    #: not say (``notes`` explains).
    session_type: str | None = None
    #: The SessionType string iRacing wrote ("Open Qualify", "Warmup", ...).
    session_type_raw: str | None = None
    #: iRacing's decoded SessionState label.
    session_state: str | None = None
    green_at: float | None = None
    checkered_at: float | None = None
    #: True once the player crossed the line after the checkered flag.
    player_finished: bool | None = None
    ended_reason: str | None = None
    notes: list[str] = Field(default_factory=list)


class FlagState(BaseModel):
    raw: int | None = None
    phase: FlagPhase = FlagPhase.UNKNOWN
    active: list[str] = Field(default_factory=list)
    #: Session time at which the current phase began.
    since_session_time: float | None = None
    time_in_state: float = 0.0


class CarState(BaseModel):
    """One entry in the standings, derived from the per-car-index arrays."""

    idx: int
    is_player: bool = False
    position: int | None = None
    class_position: int | None = None
    lap: int | None = None
    lap_dist_pct: float | None = None
    #: lap + lap_dist_pct -- the single number the running order sorts on.
    laps_completed: float | None = None
    last_lap_time: float | None = None
    best_lap_time: float | None = None
    on_pit_road: bool | None = None
    track_surface: str | None = None
    #: Seconds to the car ahead / behind in the running order (None if the gap
    #: basis is unknown -- see :attr:`StandingsState.gap_basis`).
    gap_ahead: float | None = None
    gap_behind: float | None = None
    #: Signed seconds relative to the player (+ = ahead of the player).
    gap_to_player: float | None = None


class StandingsState(BaseModel):
    cars: list[CarState] = Field(default_factory=list)
    player_idx: int | None = None
    #: How gaps were converted from lap-distance deltas to seconds:
    #: ``"lap_length_speed"`` (delta_pct * lap_length / speed) or
    #: ``"lap_time_pct"`` (delta_pct * a known lap time). ``None`` => gaps unknown.
    gap_basis: str | None = None
    lap_length_m: float | None = None
    reference_lap_time: float | None = None


class PlayerState(BaseModel):
    lap: int | None = None
    position: int | None = None
    class_position: int | None = None
    lap_dist_pct: float | None = None
    speed: float | None = None
    gear: int | None = None
    rpm: float | None = None
    last_lap_time: float | None = None
    best_lap_time: float | None = None
    on_pit_road: bool | None = None
    track_surface: str | None = None
    incidents: int | None = None
    #: 1-based; incremented on every pit exit.
    stint: int = 1
    #: Green-flag laps completed since the current stint began.
    laps_on_tyres: int = 0
    stint_start_lap: int | None = None


class FuelState(BaseModel):
    level: float | None = None
    level_pct: float | None = None
    capacity: float | None = None  # derived: level / level_pct
    #: Rolling mean/std of consumption over the last N *green* laps.
    per_lap: float | None = None
    per_lap_std: float | None = None
    samples: int = 0
    laps_remaining: float | None = None  # level / per_lap
    laps_to_finish: float | None = None  # race laps still to run
    fuel_to_finish: float | None = None
    margin_l: float | None = None  # level - fuel_to_finish
    margin_laps: float | None = None  # laps_remaining - laps_to_finish
    pit_window_earliest_lap: int | None = None
    pit_window_latest_lap: int | None = None
    window_open: bool = False


class TyreState(BaseModel):
    #: Per corner (LF/RF/LR/RR); missing corners are simply absent from the dict.
    temps: dict[str, float] = Field(default_factory=dict)
    pressures: dict[str, float] = Field(default_factory=dict)
    #: Per-corner least-squares slope of the per-lap mean temperature across the
    #: current stint, in degrees per lap. Needs >= 2 completed stint laps.
    temp_trend: dict[str, float] = Field(default_factory=dict)
    pressure_trend: dict[str, float] = Field(default_factory=dict)
    stint_laps: int = 0
    #: Per corner, the last completed lap's mean minus the stint's first lap mean
    #: (``*_since_stint_start``) and minus the lap before it (``*_vs_previous_lap``).
    #: Derived once here so an agent copies the change instead of computing it.
    temp_change_since_stint_start: dict[str, float] = Field(default_factory=dict)
    pressure_change_since_stint_start: dict[str, float] = Field(default_factory=dict)
    temp_change_vs_previous_lap: dict[str, float] = Field(default_factory=dict)
    pressure_change_vs_previous_lap: dict[str, float] = Field(default_factory=dict)
    #: iRacing refreshes the carcass temperatures only in the pits for some cars. False
    #: when ``temps`` has stood still while the car was driving, so it is an old reading
    #: and says nothing about now; the temperature trend and changes are then left empty.
    #: None until the car has driven long enough to tell.
    temps_live: bool | None = None
    #: The lap an old reading was taken on; None when it predates this session.
    temps_read_lap: int | None = None
    #: The same in words, for the agents that read this section. None while live.
    temps_note: str | None = None


class CarHealthState(BaseModel):
    oil_temp: float | None = None
    water_temp: float | None = None
    oil_pressure: float | None = None
    fuel_pressure: float | None = None
    voltage: float | None = None
    tow_time: float | None = None
    #: False when the engine is off or stalled: a pressure near zero then is normal.
    #: None when the catalog has neither revs nor warning bits.
    engine_running: bool | None = None
    #: The sim's warning bits, without those that only say the engine is off or the
    #: revs are low (see :mod:`rtv.racestate.engine_warnings`).
    engine_warnings: list[str] = Field(default_factory=list)


class ConditionsState(BaseModel):
    air_temp: float | None = None
    track_temp: float | None = None
    air_density: float | None = None
    air_pressure: float | None = None
    humidity: float | None = None
    wind_vel: float | None = None
    wind_dir: float | None = None
    track_wetness: float | None = None
    #: Degrees per minute, least-squares over the trend window (None until enough
    #: samples have accumulated).
    air_temp_trend: float | None = None
    track_temp_trend: float | None = None


class EngineMetrics(BaseModel):
    """Self-timing so the hot loop's cost is observable, not assumed."""

    frames: int = 0
    events: int = 0
    last_update_ms: float = 0.0
    avg_update_ms: float = 0.0
    max_update_ms: float = 0.0
    dropped_frames: int = 0


class CornerRef(BaseModel):
    """One corner of the session's own corner map: the review's label and the circuit's name."""

    label: str  # "T7", numbered as the post-race review numbers it
    name: str | None = None  # "Pouhon"; None where the venue reference maps no name
    lap_dist_pct: float  # the apex, as a lap-distance fraction
    near: str | None = None  # "after Honda corner", for an unnamed corner next to a named one


class NamedStretch(BaseModel):
    """One of the venue's named stretches on this lap (:func:`rtv.tracks.session.corner_map`)."""

    name: str
    kind: str  # "corner" | "straight"
    start_pct: float
    end_pct: float


class TrackState(BaseModel):
    """The corner map events are labelled against (:mod:`rtv.tracks.live`).

    Empty and ``provisional`` until the first clean lap: places are then lap-distance buckets
    (``C09``). Built once from that lap with the review's apex detection, so a live ``T7`` is
    the review's ``T7``.
    """

    corner_map_lap: int | None = None
    provisional: bool = True
    corners: list[CornerRef] = Field(default_factory=list)
    #: What places away from every corner are named from; not shown to the agents.
    stretches: list[NamedStretch] = Field(default_factory=list)
    lap_length_m: float = 0.0


class LapRecord(BaseModel):
    """One completed lap of the player's, as the projection layer reads it."""

    lap: int
    lap_time: float | None = None
    stint: int = 1
    #: 1-based position of this lap inside its stint (the out-lap is 1).
    stint_lap: int = 1
    #: Every frame of the lap was green.
    green: bool = True
    #: The car was on pit road at some point in the lap (an in- or out-lap).
    pit: bool = False
    session_time: float | None = None


#: Where a plan element came from. ``derived``: the engine worked it out from the
#: deterministic data. ``agent_proposed``: the strategist proposed it and the
#: proposal passed the FactSet and sanity checks. ``operator_set``: a person set it.
PlanProvenance = Literal["derived", "agent_proposed", "operator_set"]
TyrePosture = Literal["push", "neutral", "conserve"]


class PlanElement(BaseModel):
    """One number (or posture) of the race plan, with where it came from."""

    value: int | float | str | None = None
    #: ``lap`` (a lap number), ``laps``, ``L``, ``L/lap``, ``s`` or None for a count/word.
    unit: str | None = None
    provenance: PlanProvenance = "derived"
    rationale: str = ""
    #: The plan version this element was set in.
    version: int = 0
    set_by: str = "engine"
    set_at_lap: int | None = None


class PlanRevision(BaseModel):
    """One change to the plan, or one proposal that was turned down."""

    version: int
    accepted: bool
    provenance: PlanProvenance = "derived"
    agent: str | None = None
    #: element -> {"from": old value, "to": new value}
    changes: dict[str, dict[str, Any]] = Field(default_factory=dict)
    rationale: str = ""
    #: Why a proposal was rejected (``None`` when accepted).
    reason: str | None = None
    lap: int | None = None
    session_time: float = 0.0
    state_version: int = 0


class RacePlan(BaseModel):
    """The pitwall's persistent, versioned race plan (:mod:`rtv.racestate.plan`).

    Exists only in race segments, from the first lap the data supports any element.
    An element left ``None`` has no grounding; ``missing`` says why. A revision is a
    proposal, not a write: see :class:`rtv.racestate.plan.PlanKeeper`.
    """

    version: int = 0
    segment: int = 0
    #: Stops still to make before the flag.
    stop_count: PlanElement | None = None
    next_stop_lap: PlanElement | None = None
    #: Litres to add at the next stop (the next stint's fuel load).
    fuel_to_add_l: PlanElement | None = None
    #: Consumption the current stint is run at (lower than learned = fuel save).
    fuel_per_lap_target_l: PlanElement | None = None
    pace_target_s: PlanElement | None = None
    tyre_posture: PlanElement | None = None
    stops_done: int = 0
    #: element -> why it has no value.
    missing: dict[str, str] = Field(default_factory=dict)
    #: Accepted and rejected changes, oldest first (the last 40).
    revisions: list[PlanRevision] = Field(default_factory=list)


class TrackOff(BaseModel):
    """One off-track the race-control window counts."""

    lap: int | None = None
    session_time: float = 0.0
    lap_dist_pct: float | None = None


class RaceControlState(BaseModel):
    """What the stewards would see about the player (:mod:`rtv.racestate.race_control`).

    Every number is copied from a channel or the session-info YAML; a detector the
    catalog cannot back is listed in :attr:`missing` with why, never guessed.
    """

    incidents: int | None = None
    #: The session's incident limit from ``WeekendOptions.IncidentLimit``; ``None``
    #: when it is "unlimited" or absent (:attr:`limit_source` says which).
    incident_limit: int | None = None
    incidents_remaining: int | None = None
    #: ``session_info`` | ``unlimited`` | ``absent`` | ``unreadable``
    limit_source: str = "absent"
    #: The last incident-limit stage reached: approaching | final | reached.
    incident_stage: str | None = None
    #: Off-tracks inside the last :attr:`offs_window_laps` laps.
    offs_in_window: int = 0
    offs_window_laps: int = 0
    offs: list[TrackOff] = Field(default_factory=list)
    #: The player's driver flags now showing (black, furled, repair, disqualify).
    penalty: list[str] = Field(default_factory=list)
    penalty_since: float | None = None
    #: True when a showing penalty is served in the pit lane (black, repair).
    serve_in_pit: bool = False
    #: detector -> why it cannot run on this session.
    missing: dict[str, list[str]] = Field(default_factory=dict)


class RaceState(BaseModel):
    """The single continuously-updated object the pitwall reasons over."""

    version: int = 0
    tick: int = 0
    session_time: float = 0.0
    wall_time: float | None = None
    #: True when telemetry stopped arriving (iRacing quit, the sim was paused,
    #: the session ended). Every number below is then the *last known* value, not
    #: a current one -- a distinction a pitwall cannot afford to blur, so it is a
    #: field rather than something a consumer has to infer from a frame counter.
    stale: bool = False
    stale_reason: str | None = None
    session: SessionSummary = Field(default_factory=SessionSummary)
    flags: FlagState = Field(default_factory=FlagState)
    lifecycle: LifecycleSummary = Field(default_factory=LifecycleSummary)
    standings: StandingsState = Field(default_factory=StandingsState)
    player: PlayerState = Field(default_factory=PlayerState)
    fuel: FuelState = Field(default_factory=FuelState)
    tyres: TyreState = Field(default_factory=TyreState)
    car_health: CarHealthState = Field(default_factory=CarHealthState)
    conditions: ConditionsState = Field(default_factory=ConditionsState)
    track: TrackState = Field(default_factory=TrackState)
    #: The player's completed laps in this segment (the projection layer's input).
    laps: list[LapRecord] = Field(default_factory=list)
    #: The race plan; ``None`` outside race segments and before the data supports one.
    plan: RacePlan | None = None
    #: Incidents against the limit, track-limit offs, penalty flags (stage 09).
    race_control: RaceControlState = Field(default_factory=RaceControlState)
    capabilities: Capabilities = Field(default_factory=Capabilities)
    metrics: EngineMetrics = Field(default_factory=EngineMetrics)

    def to_api(self) -> dict[str, Any]:
        return self.model_dump(mode="json")
