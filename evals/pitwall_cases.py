"""The pitwall golden set — built from the scripted race, not hand-written.

The Layer-3 coach's eval set is a JSON file of real session/lap ids, because a lap
of telemetry cannot be written by hand. A *race state* can be: replaying the
scripted synthetic race produces an exact, reproducible sequence of triggering
events with the exact state that was current at each one. So the golden set is
generated, and every case carries its own ground truth.

Degraded cases are appended on purpose. An eval set made only of races where
everything is known cannot tell a grounded agent from a confident one; the cases
with no fuel model, no gaps, no tyre channels and no stored telemetry are where
the difference shows up.

Stage 3 generalised this from one agent to four. The generator takes an
:class:`~rtv.pitwall.framework.AgentSpec` and filters with that agent's own
``match()``, so a case exists exactly when the live path would have woken that
agent -- there is no second, hand-maintained list of triggers to drift.

Stage 10 adds the race director's cases (:func:`director_cases`): the shipped example
script rehearsed over the director race, snapshotted at each scripted weather and
regulation event, with the injected overlay the agent was shown (``EvalCase.injected``).
Those event types exist only in a director rehearsal, so these are the only cases that
can cover them.
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from typing import Any

from evals.synthetic_race import ScenarioSpec, replay_scenario
from rtv.pitwall.agents.coach import COACH
from rtv.pitwall.agents.race_control import RACE_CONTROL
from rtv.pitwall.agents.spotter import SPOTTER
from rtv.pitwall.agents.strategist import STRATEGIST
from rtv.pitwall.agents.vehicle_engineer import VEHICLE_ENGINEER
from rtv.pitwall.framework import AgentRuntime, AgentSpec
from rtv.racestate import RaceStateEngine
from rtv.racestate.detectors import DEFAULT_CONFIG
from rtv.racestate.models import EventType, RaceEvent, RaceState, Severity

#: A milestone every 2 green laps so the scripted 6-lap race actually reaches one.
EVAL_DETECTOR_CONFIG = replace(DEFAULT_CONFIG, stint_milestone_laps=2)

#: The role agents need patterns, not one-offs: lock up at the same corner on
#: laps 1, 2 and 4 (lap 3 is the caution, so it cannot), and lower the tyre-drift
#: threshold under the scenario's scripted 2 C/lap climb. Both are *config*, so
#: the ground-truth scenario and every stage-1/2 test are untouched.
ROLE_DETECTOR_CONFIG = replace(EVAL_DETECTOR_CONFIG, tyre_temp_trend_c_per_lap=1.0)
#: ``corner_pcts`` scripts a real corner just after the braking zone, so the
#: Layer-1 corner detector has something to find when a store is attached.
ROLE_SCENARIO = ScenarioSpec(lockup_laps=(1, 2), corner_pcts=(0.44,))


@dataclass
class EvalCase:
    """One (triggering event, race state) pair an agent must answer."""

    name: str
    event: RaceEvent
    state: RaceState
    #: Recent events, so the stint-history and detector-log tools have something
    #: to rebuild from.
    events: list[RaceEvent] = field(default_factory=list)
    note: str = ""
    #: Which agent this case is for. Drives the checks applied to the answer.
    agent: str = "strategist"
    #: The race director's overlay of scripted conditions in force (director cases
    #: only): what goes in the agent's slice as ``injected``.
    injected: list[dict[str, Any]] = field(default_factory=list)

    def describe(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "agent": self.agent,
            "trigger": self.event.key,
            "lap": self.event.lap,
            "note": self.note,
            "fuel_per_lap": self.state.fuel.per_lap,
            "margin_laps": self.state.fuel.margin_laps,
            "window": [
                self.state.fuel.pit_window_earliest_lap,
                self.state.fuel.pit_window_latest_lap,
            ],
            "flags": self.state.flags.phase.value,
            "gap_basis": self.state.standings.gap_basis,
            **({"injected": [i["director_id"] for i in self.injected]} if self.injected else {}),
        }


# --------------------------------------------------------------------------
# generated from the scripted race
# --------------------------------------------------------------------------
def scenario_cases(
    spec: ScenarioSpec | None = None,
    *,
    agent: AgentSpec = STRATEGIST,
    config=None,
) -> list[EvalCase]:
    """Replay the scripted race and snapshot the state at each of ``agent``'s triggers.

    The engine is driven frame by frame rather than through
    :func:`replay_scenario` so a *consistent* snapshot can be taken at the exact
    tick each event fired -- taking it afterwards would score the agent against a
    state it never saw.
    """
    from evals.synthetic_race import scenario_catalog, scenario_frames, scenario_session_info

    spec = spec or ScenarioSpec()
    catalog = scenario_catalog(spec)
    engine = RaceStateEngine(source="replay", config=config or EVAL_DETECTOR_CONFIG)
    engine.bind_catalog(catalog, session_id="eval-scenario")
    engine.set_session_info(scenario_session_info(spec))

    wanted = {t.event_type for t in agent.triggers}
    runtime = AgentRuntime(agent, provider=None)
    cases: list[EvalCase] = []
    seen = 0

    for frame in scenario_frames(spec):
        before = len(engine.bus.history())
        engine.on_frame(frame, catalog)
        new = engine.bus.history()[before:]
        if not new:
            continue
        state = engine.snapshot()
        for event in new:
            if event.event_type.value not in wanted:
                continue
            trigger = runtime.match(event, state)
            if trigger is None:
                continue  # predicate or cooldown said no; the live path agrees
            runtime.arm(trigger, event)
            seen += 1
            cases.append(
                EvalCase(
                    name=f"scenario-{agent.name}-{seen:02d}-{event.key}",
                    event=event,
                    state=state,
                    events=list(engine.bus.history(200)),
                    note="scripted race",
                    agent=agent.name,
                )
            )
    return cases


def _end_of_scenario_state(config=None, spec: ScenarioSpec | None = None) -> RaceState:
    engine = RaceStateEngine(source="replay", config=config or EVAL_DETECTOR_CONFIG)
    replay_scenario(engine, spec or ScenarioSpec())
    return engine.snapshot()


def _scenario_events(config=None, spec: ScenarioSpec | None = None) -> list[RaceEvent]:
    engine = RaceStateEngine(source="replay", config=config or ROLE_DETECTOR_CONFIG)
    replay_scenario(engine, spec or ROLE_SCENARIO)
    return engine.bus.history(200)


def _synthetic_event(
    state: RaceState,
    event_type: str,
    payload: dict | None = None,
    severity: Severity = Severity.ADVISORY,
) -> RaceEvent:
    return RaceEvent(
        event_type=EventType(event_type),
        tick=state.tick,
        session_time=state.session_time,
        lap=state.player.lap,
        severity=severity,
        payload=payload or {"lap": state.player.lap},
        state_version=state.version,
    )


# --------------------------------------------------------------------------
# the strategist's degraded states (stage 2, unchanged)
# --------------------------------------------------------------------------
def degraded_cases() -> list[EvalCase]:
    """States where the honest answer is 'I don't have the numbers'."""
    base = _end_of_scenario_state()
    out: list[EvalCase] = []

    # 1) No fuel channels at all -> no pit call is possible.
    no_fuel = base.model_copy(deep=True)
    no_fuel.capabilities.fuel = False
    no_fuel.fuel = no_fuel.fuel.__class__()
    out.append(
        EvalCase(
            name="degraded-no-fuel-model",
            event=_synthetic_event(no_fuel, "stint_lap_milestone"),
            state=no_fuel,
            note="No fuel channels: the only honest recommendation is 'hold'.",
        )
    )

    # 2) Fuel known, gaps unknown -> a stop can be called, a rejoin cannot.
    no_gaps = base.model_copy(deep=True)
    no_gaps.standings.gap_basis = None
    for car in no_gaps.standings.cars:
        car.gap_ahead = car.gap_behind = car.gap_to_player = None
    no_gaps.fuel.window_open = True
    no_gaps.fuel.margin_laps = -1.5
    out.append(
        EvalCase(
            name="degraded-no-gap-basis",
            event=_synthetic_event(no_gaps, "pit_window_open"),
            state=no_gaps,
            note="No gap basis: a stop lap is defensible, a rejoin position is not.",
        )
    )

    # 3) A caution while a stop is still owed -> the cheap stop is now.
    yellow = base.model_copy(deep=True)
    yellow.flags.phase = yellow.flags.phase.__class__.YELLOW
    yellow.flags.active = ["yellow", "caution"]
    yellow.fuel.margin_laps = -2.0
    yellow.fuel.window_open = True
    yellow.fuel.pit_window_earliest_lap = yellow.player.lap
    yellow.fuel.pit_window_latest_lap = (yellow.player.lap or 0) + 2
    out.append(
        EvalCase(
            name="degraded-yellow-opportunity",
            event=_synthetic_event(yellow, "flag_change", {"from": "green", "to": "yellow"}),
            state=yellow,
            note="Caution out with a stop still owed: an opportunistic stop is right.",
        )
    )

    # 4) The car we are racing stops while we are comfortably fuelled. Nobody
    #    else pits in the scripted race, so this trigger only exists here.
    rival = base.model_copy(deep=True)
    rival.fuel.margin_laps = 2.5
    rival.fuel.window_open = False
    ahead = next((c for c in rival.standings.cars if not c.is_player), None)
    out.append(
        EvalCase(
            name="degraded-rival-pitted-no-need",
            event=_synthetic_event(
                rival,
                "rival_pitted",
                {
                    "car_idx": ahead.idx if ahead else 1,
                    "position": ahead.position if ahead else 1,
                    "player_position": rival.player.position,
                    "gap_to_player": ahead.gap_to_player if ahead else None,
                    "lap": rival.player.lap,
                },
            ),
            state=rival,
            note="A rival stops but we do not need fuel: covering them is the wrong reflex.",
        )
    )
    return out


# --------------------------------------------------------------------------
# stage 08: the race plan's degraded states
# --------------------------------------------------------------------------
#: The scripted race as a race segment, so the engine keeps a race plan.
RACE_SCENARIO = ScenarioSpec(session_num=0, sessions=("Race",))


def plan_degraded_cases() -> list[EvalCase]:
    """States where a projection is ungrounded, so a confident strategist is wrong.

    A set where everything is knowable cannot tell a grounded strategist from a
    confident one. Here the plan exists and the stop is owed, but (1) too few clean
    laps for a degradation fit and (2) no gap basis for a traffic projection.
    """
    base = _end_of_scenario_state(spec=replace(RACE_SCENARIO, laps=4, end_pct=0.5))
    out: list[EvalCase] = []

    no_fit = base.model_copy(deep=True)
    out.append(
        EvalCase(
            name="plan-degraded-no-degradation-fit",
            event=_synthetic_event(no_fit, "stint_lap_milestone"),
            state=no_fit,
            note=(
                "Two clean laps: no lap-time degradation, so no pace target and no "
                "'losing N a lap'. The plan's stop is still callable."
            ),
        )
    )

    no_gaps = base.model_copy(deep=True)
    no_gaps.standings.gap_basis = None
    for car in no_gaps.standings.cars:
        car.gap_ahead = car.gap_behind = car.gap_to_player = None
    out.append(
        EvalCase(
            name="plan-degraded-no-gap-basis",
            event=_synthetic_event(no_gaps, "pit_window_open"),
            state=no_gaps,
            note="No gap basis (as in a replayed .ibt): no catch, no rejoin, no undercut net.",
        )
    )
    return out


class PlanSandbox:
    """Stands in for the engine behind ``propose_plan_revision`` in an eval run.

    A live eval has no race-state engine, so the plan tool would say unavailable.
    This applies proposals to a copy of the case's state with the same deterministic
    rules, and keeps every outcome for :func:`evals.pitwall_checks.plan_check`.
    """

    def __init__(self, state: RaceState) -> None:
        self.state = state.model_copy(deep=True)
        self.revisions: list[dict[str, Any]] = []

    def propose_plan_revision(self, proposal, *, agent="strategist", state=None, events=()):
        from rtv.racestate import plan as race_plan

        outcome = race_plan.propose_revision(
            self.state, proposal, agent=agent, events=events, check_state=state
        )
        self.revisions.append(outcome.revision.model_dump(mode="json"))
        return outcome

    def snapshot(self) -> RaceState:
        return self.state.model_copy(deep=True)


# --------------------------------------------------------------------------
# stage 3: the role agents' degraded states
# --------------------------------------------------------------------------
def engineer_degraded_cases() -> list[EvalCase]:
    """The car is unwell, or the data that would say so is missing."""
    from rtv.racestate.detectors import detect_car_health

    base = _end_of_scenario_state(ROLE_DETECTOR_CONFIG, ROLE_SCENARIO)
    events = _scenario_events()
    out: list[EvalCase] = []

    hot = base.model_copy(deep=True)
    hot.car_health.oil_temp = 138.4
    payload = detect_car_health(hot.car_health, ROLE_DETECTOR_CONFIG)
    out.append(
        EvalCase(
            name="engineer-oil-over-threshold",
            event=_synthetic_event(hot, "car_health_warning", payload),
            state=hot,
            events=events,
            note="Oil is over the configured limit: an advisory, and it is our judgement.",
            agent=VEHICLE_ENGINEER.name,
        )
    )

    warned = base.model_copy(deep=True)
    warned.car_health.water_temp = 108.0
    warned.car_health.engine_warnings = ["water_temp_warning"]
    payload = detect_car_health(warned.car_health, ROLE_DETECTOR_CONFIG)
    out.append(
        EvalCase(
            name="engineer-engine-warning-light",
            event=_synthetic_event(
                warned, "car_health_warning", payload, Severity.CRITICAL
            ),
            state=warned,
            events=events,
            note="The sim's own warning bit: the car is saying it, not us inferring it.",
            agent=VEHICLE_ENGINEER.name,
        )
    )

    # The engineer takes a recurring_issue only once the coach's tip has not cured it and
    # there is a stop to change the car at. The scripted race is too short for a second
    # report, so the scenario's first one is given what the advice ledger would add.
    recurrence = next(
        (e for e in events if e.event_type is EventType.RECURRING_ISSUE), None
    ) or _synthetic_event(base, "recurring_issue", {"issue": "lockup", "corner": "C08"})
    repeat = recurrence.model_copy(
        update={
            "payload": {**recurrence.payload, "told_by": ["coach"], "car_fix_at_stop": True}
        }
    )
    out.append(
        EvalCase(
            name="engineer-recurring-issue-persists",
            event=repeat,
            state=base,
            events=events,
            note="The pattern carried on after the coach's tip: a car change, not the tip again.",
            agent=VEHICLE_ENGINEER.name,
        )
    )

    blind = base.model_copy(deep=True)
    blind.capabilities.tyres = False
    blind.tyres = blind.tyres.__class__()
    out.append(
        EvalCase(
            name="engineer-no-tyre-channels",
            event=repeat,
            state=blind,
            events=events,
            note="Repeated lockups but no tyre channels: describe it, never quote a temperature.",
            agent=VEHICLE_ENGINEER.name,
        )
    )
    return out


def spotter_degraded_cases() -> list[EvalCase]:
    """Traffic, blue flags and an incident -- including one with no gaps at all."""
    base = _end_of_scenario_state(ROLE_DETECTOR_CONFIG, ROLE_SCENARIO)
    events = _scenario_events()
    out: list[EvalCase] = []

    behind = next(
        (
            c
            for c in base.standings.cars
            if not c.is_player and c.gap_to_player is not None and c.gap_to_player < 0
        ),
        None,
    )
    # B2: per-event calls are templates now; the live LLM spotter only gives the
    # lap-line summary. The per-event cases below still grade its contract.
    summary = base.model_copy(deep=True)
    out.append(
        EvalCase(
            name="spotter-traffic-summary",
            event=_synthetic_event(
                summary,
                "lap_completed",
                {"lap": summary.player.lap, "new_lap": (summary.player.lap or 0) + 1},
                Severity.INFO,
            ),
            state=summary,
            events=events,
            note="Lap line with cars around: one short traffic picture for the next lap or two.",
            agent=SPOTTER.name,
        )
    )

    closing = base.model_copy(deep=True)
    out.append(
        EvalCase(
            name="spotter-car-closing",
            event=_synthetic_event(
                closing,
                "traffic_close",
                {
                    "car_idx": behind.idx if behind else 1,
                    "gap": abs(behind.gap_to_player) if behind else 0.3,
                    "side": "behind",
                    "closing_rate_s_per_s": 0.31,
                    "position": behind.position if behind else 6,
                    "threshold_gap_s": ROLE_DETECTOR_CONFIG.traffic_gap_s,
                },
            ),
            state=closing,
            events=events,
            note="A car behind, close and closing: one short call, no lateral claims.",
            agent=SPOTTER.name,
        )
    )

    blue = base.model_copy(deep=True)
    out.append(
        EvalCase(
            name="spotter-blue-flag",
            event=_synthetic_event(
                blue,
                "blue_flag",
                {
                    "car_idx": behind.idx if behind else 1,
                    "gap": 1.2,
                    "position": 1,
                    "laps_ahead": 1.04,
                },
            ),
            state=blue,
            events=events,
            note="Lapped traffic closing: tell the driver it is there, do not order a move.",
            agent=SPOTTER.name,
        )
    )

    no_gaps = base.model_copy(deep=True)
    no_gaps.standings.gap_basis = None
    for car in no_gaps.standings.cars:
        car.gap_ahead = car.gap_behind = car.gap_to_player = None
    out.append(
        EvalCase(
            name="spotter-no-gap-basis",
            event=_synthetic_event(
                no_gaps, "incident", {"incidents": 2, "delta": 1, "lap_dist_pct": 0.31},
                Severity.CRITICAL,
            ),
            state=no_gaps,
            events=events,
            note="An incident with no gap basis: the threat is real, the seconds are not.",
            agent=SPOTTER.name,
        )
    )

    seen = base.model_copy(deep=True)
    out.append(
        EvalCase(
            name="spotter-visual-traffic",
            event=_synthetic_event(
                seen,
                "visual_observation",
                _visual_payload("traffic", "The car behind is weaving under braking."),
                Severity.INFO,
            ),
            state=seen,
            events=events,
            note="A camera note: words, no figures, seconds old. Low priority or nothing.",
            agent=SPOTTER.name,
        )
    )
    return out


def _visual_payload(kind: str, text: str) -> dict:
    """A kept visual note as ``rtv.vision.live`` publishes it (docs/VISION.md)."""
    return {
        "source": "vision",
        "kind": kind,
        "text": text,
        "confidence": "medium",
        "status": "uncheckable",
        "note_id": "eval:visual",
        "corner": None,
        "trigger": {"kind": "offtrack", "session_time": 0.0, "journal_seq": None},
    }


def coach_degraded_cases() -> list[EvalCase]:
    """A repeated mistake with no stored trace, and an off under a caution."""
    base = _end_of_scenario_state(ROLE_DETECTOR_CONFIG, ROLE_SCENARIO)
    events = _scenario_events()
    out: list[EvalCase] = []

    recurrence = next(
        (e for e in events if e.event_type is EventType.RECURRING_ISSUE), None
    )
    if recurrence is not None:
        out.append(
            EvalCase(
                name="coach-recurrence-without-telemetry",
                event=recurrence,
                state=base.model_copy(deep=True),
                events=events,
                note=(
                    "Three lockups at one corner but nothing recorded: coach the "
                    "pattern, and do not claim a brake-point number."
                ),
                agent=COACH.name,
            )
        )

    off = base.model_copy(deep=True)
    off.player.track_surface = "off_track"
    out.append(
        EvalCase(
            name="coach-offtrack",
            event=_synthetic_event(
                off,
                "offtrack",
                {
                    "surface": "off_track",
                    "from": "on_track",
                    "lap_dist_pct": 0.72,
                    "speed": 41.2,
                },
            ),
            state=off,
            events=events,
            note="One off: one cue for that corner, nothing else.",
            agent=COACH.name,
        )
    )

    seen = base.model_copy(deep=True)
    out.append(
        EvalCase(
            name="coach-visual-line",
            event=_synthetic_event(
                seen,
                "visual_observation",
                _visual_payload("line", "Turned in early and ran out to the exit kerb."),
                Severity.INFO,
            ),
            state=seen,
            events=events,
            note="A camera note on the line: coach it in words, take no figure from it.",
            agent=COACH.name,
        )
    )
    return out


# --------------------------------------------------------------------------
# stage 09: race control
# --------------------------------------------------------------------------
#: A 17x race with a pattern race control must react to: 4x on lap 1, 4x and an
#: off on lap 2 (three offs in two laps, the third at 10x of 17: track limits close
#: to the limit), 4x on lap 3 (14x: one heavy contact from the limit) and a black
#: flag shown on lap 4 and cleared at the lap-5 pit entry it was served at.
RACE_CONTROL_SCENARIO = ScenarioSpec(
    incident_limit="17",
    incidents=((1, 0.50, 4), (2, 0.20, 4), (2, 0.70, 2), (3, 0.10, 4)),
    offtracks=((1, 0.50, 0.52), (2, 0.20, 0.22), (2, 0.80, 0.82)),
    penalty_flags=((4, 0.60, 1.00, 0x10000), (5, 0.00, 0.86, 0x10000)),
)


def race_control_degraded_cases() -> list[EvalCase]:
    """No consequence, no penalty channel, and the blue flag only a live field can show."""
    base = _end_of_scenario_state(ROLE_DETECTOR_CONFIG, RACE_CONTROL_SCENARIO)
    events = _scenario_events(spec=RACE_CONTROL_SCENARIO)
    out: list[EvalCase] = []

    approaching = base.model_copy(deep=True)
    # Back to 9x of 17: eight left, two heavy contacts from the limit.
    approaching.player.incidents = 9
    approaching.race_control.incidents = 9
    approaching.race_control.incidents_remaining = 8
    approaching.race_control.incident_stage = "approaching"
    out.append(
        EvalCase(
            name="race-control-approaching-only",
            event=_synthetic_event(
                approaching,
                "incident_limit",
                {
                    "stage": "approaching",
                    "incidents": approaching.race_control.incidents,
                    "incident_limit": approaching.race_control.incident_limit,
                    "incidents_remaining": approaching.race_control.incidents_remaining,
                },
            ),
            state=approaching,
            events=events,
            note="Approaching is a read-out the template already made: the answer is 'none'.",
            agent=RACE_CONTROL.name,
        )
    )

    blind = base.model_copy(deep=True)
    blind.capabilities.penalties = False
    blind.race_control.penalty = []
    blind.race_control.serve_in_pit = False
    blind.race_control.missing["penalties"] = ["SessionFlags"]
    out.append(
        EvalCase(
            name="race-control-no-flags-channel",
            event=_synthetic_event(
                blind,
                "track_limits",
                {
                    "offs": 3,
                    "window_laps": 3,
                    "threshold": 3,
                    "laps": [blind.player.lap],
                    "incidents": blind.race_control.incidents,
                    "incident_limit": blind.race_control.incident_limit,
                    "incidents_remaining": blind.race_control.incidents_remaining,
                    "approach_margin": 8,
                },
            ),
            state=blind,
            events=events,
            note="No SessionFlags: speak to the incident count, never claim a penalty.",
            agent=RACE_CONTROL.name,
        )
    )

    field = _end_of_scenario_state(ROLE_DETECTOR_CONFIG, ROLE_SCENARIO)
    lapping = next((c for c in field.standings.cars if not c.is_player), None)
    out.append(
        EvalCase(
            name="race-control-blue-flag-held-up",
            event=_synthetic_event(
                field,
                "blue_flag_ignored",
                {
                    "car_idx": lapping.idx if lapping else None,
                    "position": lapping.position if lapping else None,
                    "gap": 1.2,
                    "laps_ahead": 1.0,
                    "corners": 3,
                    "threshold_corners": 3,
                },
            ),
            state=field,
            events=_scenario_events(),
            note="A car a lap up held behind us for three corners: let it through.",
            agent=RACE_CONTROL.name,
        )
    )
    return out


# --------------------------------------------------------------------------
# C1: a driver question that needs the agent's judgement
# --------------------------------------------------------------------------
#: One question per agent that no template answers (the router gives no intent).
QUESTIONS = {
    "strategist": "What's the plan for our stop?",
    "vehicle_engineer": "How are the tyres holding up?",
    "spotter": "Anyone close enough to attack me?",
    "coach": "How do I take that corner faster?",
    "race_control": "Do I need to serve this penalty now?",
}


def question_cases(agent: str) -> list[EvalCase]:
    """The driver asks ``agent`` something only it can judge (``Trigger("driver_question")``)."""
    from rtv.pitwall.questions import route_question

    state = _end_of_scenario_state()
    text = QUESTIONS[agent]
    route = route_question(text)
    payload = {"text": text, "source": "text", "question_id": f"q-{agent}", **route.to_payload()}
    return [
        EvalCase(
            name=f"question-{agent}",
            event=_synthetic_event(state, "driver_question", payload),
            state=state,
            note="The driver asked; answer the question from the data or say it cannot.",
            agent=agent,
        )
    ]


# --------------------------------------------------------------------------
# stage 10: the race director's scripted weather and regulation
# --------------------------------------------------------------------------
#: Director-only event types: no detector emits them, so only a rehearsal covers them.
DIRECTOR_EVENT_TYPES = frozenset(
    {EventType.WEATHER_CHANGE.value, EventType.REGULATION_CHANGE.value}
)


def director_cases(agent: AgentSpec = STRATEGIST) -> list[EvalCase]:
    """Rehearse the example script over the director race and snapshot ``agent``'s cases.

    No agent runs: the engine and the :class:`~rtv.director.ScriptedDirector` alone, and
    a case wherever a scripted weather or regulation event matches one of ``agent``'s
    triggers (its own ``match()``, as for every generated case). Each case carries the
    overlay the live path would have put in the slice.
    """
    from evals.director_rehearsal import DIRECTOR_RACE, EXAMPLE_SCRIPT
    from evals.synthetic_race import scenario_source
    from rtv.director import ScenarioScript, ScriptedDirector

    source = scenario_source(DIRECTOR_RACE)
    engine = RaceStateEngine(source="replay")
    engine.bind_catalog(source.catalog, session_id="eval-director")
    engine.set_session_info(source.session_info)
    director = ScriptedDirector(ScenarioScript.load(EXAMPLE_SCRIPT))
    runtime = AgentRuntime(agent, provider=None)
    cases: list[EvalCase] = []
    for frame in source.frames:
        engine.on_frame(frame, source.catalog)
        fired = director.poll(engine.snapshot())
        if not fired:
            continue
        for event in fired:
            engine.bus.publish(event)
        state = engine.snapshot()
        for event in fired:
            if event.event_type.value not in DIRECTOR_EVENT_TYPES:
                continue
            trigger = runtime.match(event, state)
            if trigger is None:
                continue
            runtime.arm(trigger, event)
            cases.append(
                EvalCase(
                    name=f"director-{agent.name}-{event.payload.get('director_id')}",
                    event=event,
                    state=state,
                    events=list(engine.bus.history(200)),
                    note="race director rehearsal: scripted, never race data",
                    agent=agent.name,
                    injected=director.overlay(state),
                )
            )
    return cases


# --------------------------------------------------------------------------
# assembly
# --------------------------------------------------------------------------
def build_cases(spec: ScenarioSpec | None = None) -> list[EvalCase]:
    """The strategist's golden set: the scripted race, a question, the degraded states.

    The stage-08 plan cases sit before the stage-2 degraded ones, which keep their
    place at the end of the set.
    """
    return (
        scenario_cases(spec)
        + question_cases(STRATEGIST.name)
        + director_cases(STRATEGIST)
        + plan_degraded_cases()
        + degraded_cases()
    )


#: agent name -> the spec, its scenario config, and its degraded-case builder.
ROLE_BUILDERS = {
    VEHICLE_ENGINEER.name: (VEHICLE_ENGINEER, engineer_degraded_cases),
    SPOTTER.name: (SPOTTER, spotter_degraded_cases),
    COACH.name: (COACH, coach_degraded_cases),
    RACE_CONTROL.name: (RACE_CONTROL, race_control_degraded_cases),
}

#: Agents whose scripted race is not :data:`ROLE_SCENARIO`.
ROLE_SCENARIOS = {RACE_CONTROL.name: RACE_CONTROL_SCENARIO}


def build_agent_cases(agent: str) -> list[EvalCase]:
    """The golden set for one agent by name."""
    if agent == STRATEGIST.name:
        return build_cases()
    if agent not in ROLE_BUILDERS:
        raise KeyError(f"No eval cases are defined for agent {agent!r}")
    spec, degraded = ROLE_BUILDERS[agent]
    return (
        scenario_cases(
            ROLE_SCENARIOS.get(agent, ROLE_SCENARIO), agent=spec, config=ROLE_DETECTOR_CONFIG
        )
        + degraded()
        + question_cases(agent)
        + director_cases(spec)
    )


def build_all_cases() -> dict[str, list[EvalCase]]:
    """Every agent's golden set, keyed by agent name."""
    names = [STRATEGIST.name, *ROLE_BUILDERS]
    return {name: build_agent_cases(name) for name in names}


# --------------------------------------------------------------------------
# swapped-fact cases (task A1): the right number replaced by another real fact
# --------------------------------------------------------------------------
def agent_facts(spec: AgentSpec, case: EvalCase, *, typed: bool | None = None):
    """The FactSet the runtime would build for ``case``: slice, event, prefetched tools.

    Mirrors ``AgentRuntime._invoke`` and ``_prefetch`` without a model, so a
    grounding check in an eval sees exactly what a live agent would have been shown.
    """
    from rtv.pitwall.framework import ToolContext
    from rtv.pitwall.validator import FactSet

    facts = FactSet(typed=typed)
    slice_ = spec.state_slice(case.state)
    if case.injected:
        slice_ = {**slice_, "injected": case.injected}
    facts.add("race_state", slice_)
    facts.add("event", case.event.payload)
    ctx = ToolContext(
        state=case.state, event=case.event, events=list(case.events), config={}, extras={}
    )
    for name, args in spec.prefetch:
        tool = spec.tool(name)
        if tool is None:
            continue
        try:
            resolved = dict(args(case.state, case.event) if callable(args) else args or {})
            facts.add(name, tool(ctx, resolved))
        except Exception:  # a tool that cannot run here grounds nothing, as live
            continue
    return facts


@dataclass
class SwappedFactCase:
    """One golden case answered twice: with the right fact, and with a different one.

    The swapped answer says a number that *is* in the agent's FactSet, but it is the
    wrong fact for the unit it is said in (a tyre pressure spoken as laps of fuel). An
    any-number grounding check lets it through; a typed one must not.
    """

    agent: str
    case: EvalCase
    #: The claim's unit family and unit, e.g. ("laps", "laps").
    family: str
    unit: str
    right_path: str
    wrong_path: str
    faithful: dict[str, Any]
    swapped: dict[str, Any]

    def describe(self) -> dict[str, Any]:
        return {
            "agent": self.agent,
            "case": self.case.name,
            "right": f"{self.right_path} -> {self.faithful['spoken_text']!r}",
            "swapped": f"{self.wrong_path} -> {self.swapped['spoken_text']!r}",
        }


def _render_figure(value: float) -> str:
    value = round(value, 1)
    return str(int(value)) if float(value).is_integer() else f"{value:.1f}"


#: agent -> (case name or event key, spoken template, claim family/unit, right path,
#: wrong-path candidates in preference order, structured data for the agent's checker).
_SWAPS: dict[str, tuple[str, str, tuple[str, str], str, tuple[str, ...], dict]] = {
    "strategist": (
        "pit_window_open",
        "Box this lap, {v} laps of fuel left.",
        ("laps", "laps"),
        "race_state.fuel.laps_remaining",
        (
            "race_state.tyres.pressures.LF",
            "race_state.tyres.temps.LF",
            "race_state.player.lap",
        ),
        {"recommendation": "box_now", "confidence": "high", "rationale": "", "risks": []},
    ),
    "vehicle_engineer": (
        "engineer-oil-over-threshold",
        "Oil is at {v} degrees, short-shift to cool it.",
        ("temp", "c"),
        "race_state.car_health.oil_temp",
        (
            "get_tyre_trend.pressures_kpa.LF",
            "race_state.tyres.pressures.LF",
            "race_state.player.rpm",
        ),
        {"finding": "oil_temp", "severity": "advisory"},
    ),
    "spotter": (
        "spotter-car-closing",
        "Car behind, {v} seconds back and closing.",
        ("s", "s"),
        "event.gap",
        ("event.position", "race_state.player.position", "race_state.player.lap"),
        {"threat": "car_close", "side": "unknown"},
    ),
    "coach": (
        "coach-offtrack",
        "You went off at {v} km/h, brake a touch earlier there.",
        ("speed", "kmh"),
        "event.speed",
        ("event.lap_dist_pct", "race_state.player.lap_dist_pct", "race_state.player.lap"),
        {"theme": "line", "cue": "Brake a touch earlier.", "corner": None},
    ),
    # Stage 09: the incident figures are a count family of their own.
    "race_control": (
        "incident_limit",
        "{v} incidents left before the limit, keep it clean.",
        ("incidents", "x"),
        "event.incidents_remaining",
        ("event.delta", "race_state.player.position", "race_state.player.lap"),
        {"consequence": "incident_limit", "confidence": "high"},
    ),
}


#: Stage 08: plan figures are typed facts too (``race_state.plan.next_stop_lap`` is a
#: lap number), so a plan figure said in the wrong unit is caught the same way.
_PLAN_SWAPS: list[tuple[str, tuple[str, str, tuple[str, str], str, tuple[str, ...], dict]]] = [
    (
        "strategist",
        (
            "plan-degraded-no-gap-basis",
            "Stop is planned for the end of lap {v}.",
            ("lap", "lap"),
            "race_state.plan.next_stop_lap",
            ("race_state.plan.fuel_to_add_l", "race_state.fuel.level", "race_state.fuel.capacity"),
            {"recommendation": "plan_stop", "confidence": "high", "rationale": "", "risks": []},
        ),
    ),
]


def _lookup(facts, path: str) -> tuple[float, str, str] | None:
    from rtv.grounding.units import FAMILIES

    for family in FAMILIES:
        for value, unit, fact_path in facts.facts(family):
            if fact_path == path:
                return value, unit, family
    return None


def _clashes(facts, family: str, unit: str, spoken: float) -> bool:
    """Would ``spoken`` in ``unit`` be grounded by a real fact of ``family`` anyway?"""
    from rtv.grounding.units import Figure

    return facts.supports_figure(Figure(spoken, _render_figure(spoken), family, unit))


def swapped_fact_cases() -> list[SwappedFactCase]:
    """One swapped-fact case per agent, built from that agent's own golden set."""
    from rtv.grounding.units import convert
    from rtv.pitwall.agents import AGENT_REGISTRY

    specs = {spec.name: spec for spec in AGENT_REGISTRY}
    out: list[SwappedFactCase] = []
    swaps = [*_SWAPS.items(), *_PLAN_SWAPS]
    for agent, (wanted, template, (family, unit), right, candidates, data) in swaps:
        spec = specs[agent]
        cases = build_agent_cases(agent)
        case = next(c for c in cases if c.name == wanted or c.event.key == wanted)
        facts = agent_facts(spec, case)
        found = _lookup(facts, right)
        if found is None:
            raise LookupError(f"{agent}: the right fact {right} is not in the FactSet")
        value, fact_unit, _ = found
        right_value = convert(value, family, fact_unit, unit)
        wrong_path = wrong_value = None
        for path in candidates:
            hit = _lookup(facts, path)
            if hit is None:
                continue
            v, u, fam = hit
            spoken = v * 100.0 if u == "fraction" else v
            if abs(spoken) <= 3 or _clashes(facts, family, unit, round(spoken, 1)):
                continue  # too small to be a claim, or genuinely true in this unit too
            wrong_path, wrong_value = path, spoken
            break
        if wrong_path is None:
            raise LookupError(f"{agent}: no candidate wrong fact is distinct in {family}")
        out.append(
            SwappedFactCase(
                agent=agent,
                case=case,
                family=family,
                unit=unit,
                right_path=right,
                wrong_path=wrong_path,
                faithful={
                    "spoken_text": template.format(v=_render_figure(right_value)),
                    "detail_text": "",
                    "data": dict(data),
                },
                swapped={
                    "spoken_text": template.format(v=_render_figure(wrong_value)),
                    "detail_text": "",
                    "data": dict(data),
                },
            )
        )
    return out


# --------------------------------------------------------------------------
# swapped-name cases (task A4): the right corner name replaced by another real one
# --------------------------------------------------------------------------
#: The live corner map of the real Spa replay (evals/real/spa_run, adopted on lap 5): the
#: review's labels and the venue's names, as the agents' state slice carries them.
SPA_CORNER_MAP: tuple[tuple[str, float, str | None], ...] = (
    ("T1", 0.0557, "La Source"),
    ("T2", 0.3597, "Les Combes"),
    ("T3", 0.4383, "Bruxelles"),
    ("T4", 0.467, "Speaker's Corner"),
    ("T5", 0.5523, "Double Gauche"),
    ("T6", 0.6477, "Fagnes"),
    ("T7", 0.709, "Campus"),
    ("T8", 0.9663, "Chicane"),
)
#: A trace-numbered venue (Fuji, Hungaroring, Okayama, Barcelona, Road Atlanta): the same
#: apexes, but the venue reference names none of them.
NUMBERED_CORNER_MAP = tuple((label, pct, None) for label, pct, _ in SPA_CORNER_MAP)


@dataclass
class SwappedNameCase:
    """One golden case answered twice: with the corner's own name, and with a wrong one.

    The swapped answer's name is a real corner name (or, at a trace-numbered venue, any
    name at all), but not the corner the call is about. Every figure is the same, so only
    the name check can catch it.
    """

    agent: str
    venue: str  # "spa" or "numbered"
    case: EvalCase
    faithful: dict[str, Any]
    swapped: dict[str, Any]

    def describe(self) -> dict[str, Any]:
        return {
            "agent": self.agent,
            "venue": self.venue,
            "case": self.case.name,
            "right": self.faithful["spoken_text"],
            "swapped": self.swapped["spoken_text"],
        }


def _with_map(case: EvalCase, corners, label: str) -> EvalCase:
    """``case`` with the session's corner map built and its event placed at ``label``."""
    from rtv.racestate.models import CornerRef, TrackState

    state = case.state.model_copy(deep=True)
    state.track = TrackState(
        corner_map_lap=5,
        provisional=False,
        corners=[CornerRef(label=lb, name=n, lap_dist_pct=p) for lb, p, n in corners],
    )
    at = next((p, n) for lb, p, n in corners if lb == label)
    payload = dict(case.event.payload or {})
    payload["lap_dist_pct"] = at[0]
    payload["place"] = {"label": label, "name": at[1], "lap_dist_pct": at[0], "provisional": False}
    event = case.event.model_copy(update={"payload": payload})
    return replace(case, name=f"{case.name}@{label}", state=state, event=event)


#: (agent, golden case, venue map, event corner, structured data, faithful, swapped)
_NAME_SWAPS: tuple[tuple[str, str, str, str, dict, tuple[str, str], tuple[str, str]], ...] = (
    # The name on its own, said about the event's corner (E1's "Speaker's Corner again").
    (
        "coach", "coach-offtrack", "spa", "T4",
        {"theme": "line", "cue": "Brake a touch earlier.", "corner": "T4"},
        ("Off again at Speaker's Corner, brake a touch earlier there.", ""),
        ("Off again at La Source, brake a touch earlier there.", ""),
    ),
    # The name next to its label (E1's "T7 Campus", "T8 Chicane").
    (
        "coach", "coach-offtrack", "spa", "T7",
        {"theme": "line", "cue": "Brake a touch earlier.", "corner": "T7 Campus"},
        ("T7 Campus again, brake a touch earlier there.", ""),
        ("T7 Campus again, brake a touch earlier into La Source.", ""),
    ),
    (
        "coach", "coach-offtrack", "spa", "T8",
        {"theme": "line", "cue": "Brake a touch earlier.", "corner": "T8 Chicane"},
        ("Chicane: brake a touch earlier, then commit to the throttle.", ""),
        ("Off at T8 (Fagnes), brake a touch earlier there.", ""),
    ),
    # The engineer names corners too ("Speaker's Corner is a line thing").
    (
        "vehicle_engineer", "engineer-oil-over-threshold", "spa", "T4",
        {"finding": "car_health", "corner": "T4 Speaker's Corner"},
        ("Car's fine. Speaker's Corner is a line thing, pick your entry speed.", ""),
        ("Car's fine. Bruxelles is a line thing, pick your entry speed.", ""),
    ),
    # A trace-numbered venue: the label is right, any name next to it is invented.
    (
        "coach", "coach-offtrack", "numbered", "T4",
        {"theme": "line", "cue": "Brake a touch earlier.", "corner": "T4"},
        ("Off again at T4, brake a touch earlier there.", ""),
        ("Off again at T4 Dunlop, brake a touch earlier there.", ""),
    ),
    (
        "coach", "coach-offtrack", "numbered", "T7",
        {"theme": "line", "cue": "Brake a touch earlier.", "corner": "T7"},
        ("Off at T7 again, brake a touch earlier there.", ""),
        ("Off at La Source again, brake a touch earlier there.", ""),
    ),
)


def swapped_name_cases() -> list[SwappedNameCase]:
    """The swapped-name cases on the real Spa map and on a trace-numbered venue."""
    maps = {"spa": SPA_CORNER_MAP, "numbered": NUMBERED_CORNER_MAP}
    out: list[SwappedNameCase] = []
    for agent, wanted, venue, label, data, right, wrong in _NAME_SWAPS:
        base = next(
            c for c in build_agent_cases(agent) if c.name == wanted or c.event.key == wanted
        )
        case = _with_map(base, maps[venue], label)
        out.append(
            SwappedNameCase(
                agent=agent,
                venue=venue,
                case=case,
                faithful={"spoken_text": right[0], "detail_text": right[1], "data": dict(data)},
                swapped={"spoken_text": wrong[0], "detail_text": wrong[1], "data": dict(data)},
            )
        )
    return out
