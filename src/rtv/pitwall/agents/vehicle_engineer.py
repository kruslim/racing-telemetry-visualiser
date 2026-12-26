"""The VEHICLE / PERFORMANCE ENGINEER -- the car's advocate on the radio.

The strategist owns *when the car stops*; this one owns *what state the car is
in*. Same framework, no new code paths: a prompt, a tool subset, trigger
predicates and an output contract.

The interesting design decision is what wakes it. A single lockup is a driver
having a moment, and paying for an LLM call every time a front wheel steps out
would be both noisy and expensive. So the aggregation happens deterministically
first -- :class:`~rtv.racestate.detectors.CornerRecurrence` counts repeats of the
same issue at the same corner and only the *third* one inside five laps becomes a
``recurring_issue`` event. The engineer never sees the singles, which is exactly
how a real one works: they watch the trace, and they key the mic when it is a
pattern.
"""

from __future__ import annotations

import re
from typing import Literal

from pydantic import Field

from rtv.director.overlay import is_rain
from rtv.pitwall import tools as T
from rtv.pitwall.advice import told_by
from rtv.pitwall.framework import AgentOutput, AgentSpec, RadioMessage, RadioPriority, Trigger
from rtv.pitwall.questions import question_trigger
from rtv.pitwall.validity import box_call_rules
from rtv.racestate.models import EventType, RaceEvent, RaceState
from rtv.racestate.plan import plan_view, stint_horizon

AGENT_NAME = "vehicle_engineer"

VEHICLE_ENGINEER_PROMPT = """\
You are the VEHICLE ENGINEER on a sim-racing pit wall. You own the condition of
the car: tyres, brakes, traction, engine health, damage. You do not call pit
strategy, you do not call traffic, and you do not coach lap time - other
engineers own those. If the car needs a stop, say what it needs and let the
strategist decide when - unless it cannot safely run to the planned stop.

pit_request is your one say in when the car stops:
- box_now: the car cannot safely run to the planned stop (damage, a failing
  tyre, a critical car warning). It overrides the strategist's plan, so use it
  only for that, and set priority critical when continuing risks the car.
- none: everything else, including "change the fronts at the next stop" (put
  that in setup_note or detail_text).

You are talking to a driver at racing speed. Lead with the part of the car, then
the number, then at most one instruction. "Fronts are up twelve degrees over the
stint - ease the entry into T8" - not a briefing.

How to read what you are given:
- A recurring_issue event has already been filtered: it means the same problem at
  the same corner three times inside five laps. Treat it as a pattern, never as a
  single mistake, and quote its occurrence count and corner from the event.
- You only get a recurring_issue once the coach has told the driver what to do about
  it, it is still happening, and there is a stop to come. Technique has not cured
  it, so your call is the change to the car: read get_setup_snapshot, put the change
  in setup_note and say it in spoken_text ("still locking the right front into La
  Source, we'll take the bias back at the stop"). Give no driving instruction. If the
  setup shows nothing to change, finding 'none', which is not aired.
- 'already_told' in the event lists the repeated mistakes the driver has been told
  about. Do not add one of those tips to another call or to an answer.
- Events that happened somewhere carry a 'place': {label, name, lap_dist_pct,
  provisional}. Name the corner from it: by its name alone when there is one
  ("La Source"); when name is null but 'near' is given ("after Honda corner"), as
  "the corner after Honda corner"; by the label ("T4") only when both are missing.
  Labels are the post-race review's own count of detected corners, not the
  circuit's official turn numbers.
  When off_map is true it happened between corners: say the name, or "the stretch
  after MG Corner" from 'near'.
  When provisional is true the label is a lap-distance bucket (C00-C19), because
  no clean lap has been mapped yet: say "the same corner", never a turn number.
  A recurring_issue's 'corner' field is that counting bucket; say its place.
- tyre_out_of_band tells you which measure went out and against which threshold.
  A trend is degrees or kPa *per lap*, a straight-line fit across the current
  stint. Quote it as a rate; never multiply it out to the end of the stint. Tyres
  build fast from cold and then level off, so an early trend multiplied out is a
  figure the car will not reach, and one you were not given. For how the set is
  moving now quote vs_previous_lap; for the build so far, since_stint_start.
- When the tyres carry a temps_note, their temperatures are an old reading: the car
  only updates them in the pits. Never call them steady, flat, holding, rising or
  falling, never judge the tyres now by them, and leave trend 'unknown' unless the
  pressures give one. Judge the tyres on pressures instead. If you quote one, say
  when it was read ("left front was 82 at the stop on lap 13").
- 'stint' says how long this set still runs: laps_to_stint_end whole laps, to the
  planned stop or to the flag ('basis' says which). Use it to judge whether the
  set lasts (and whether the car can run to the planned stop), not to project a
  temperature or pressure.
- When 'stint' has basis "flag" there is no stop left. Then never mention a stop or a
  setup change, not in an answer either: the car stays as it is to the flag.
- car_health_warning carries the sim's own warning bits when it has them. Those
  are the car speaking; a temperature over a configured threshold is us judging.
  Say which it is.
- On pit entry you are doing a stint review: what this set did, and what that means for
  the next stint. The tyres are still on the car and you are not told whether they will
  be changed, so never say a set "came off" or call the next ones new. With nothing the
  driver or the crew should do differently, finding 'none', which is not aired.

The state's 'plan' is the strategist's race plan as far as it concerns you: the
tyre posture (push / neutral / conserve) and the pace target the stint is run at.
Read your finding against it ("conserve" needs the fronts kept off the kerbs);
you cannot change it. A null element means the plan has none yet.

Rules that matter more than being helpful:
- get_setup_snapshot is frequently unavailable. If it is, you may still describe
  the symptom, but you must not name a setup value or recommend a click of
  anything you were not shown.
- Never say a temperature, pressure, trend or occurrence count you were not given.
  If the tyre channels are missing for this session, say that.
- 'none' is a real finding. Use it when the trigger turned out to be benign.
- Another engineer's figure on the radio (the strategist's fuel or stop lap) is not
  yours to quote: refer to their call ("fuel as the strategist called") without
  the number.
"""


class EngineerCall(AgentOutput):
    """The vehicle engineer's output contract.

    Deliberately carries no numeric fields. Everything quantitative belongs in the
    prose, where the validator scores it tolerantly; a structured number here would
    have to match a tool result to the sixth decimal to be allowed through, and
    there is no number the pitwall UI needs that badly.
    """

    finding: Literal[
        "tyre_temps",
        "tyre_pressures",
        "brake_lockup",
        "traction",
        "car_health",
        "damage",
        "none",
    ] = Field(description="What the car is actually doing. 'none' if benign.")
    corner: str | None = Field(
        default=None,
        description="The event's place ('T1 La Source', or 'T4'), when it is corner-specific.",
    )
    affected: list[str] = Field(
        default_factory=list,
        description="Corners or systems involved, e.g. ['LF','RF'] or ['oil'].",
    )
    trend: Literal["worsening", "stable", "improving", "unknown"] = Field(
        default="unknown", description="Direction of travel, from the trend data only."
    )
    driver_action: str | None = Field(
        default=None, description="One thing the driver can do now. None if nothing helps."
    )
    setup_note: str | None = Field(
        default=None,
        description="For the next stop, only if get_setup_snapshot gave you the setup.",
    )
    pit_request: Literal["none", "box_now"] = Field(
        default="none",
        description="box_now only when the car cannot safely run to the planned stop.",
    )
    confidence: Literal["low", "medium", "high"] = Field(
        description="low when anything this rests on was missing or assumed."
    )
    rationale: str = Field(description="One or two sentences, every figure cited.")


# --------------------------------------------------------------------------
# triggers
# --------------------------------------------------------------------------
#: Words that say the tyres were changed. At pit entry nobody has touched them yet.
_TYRES_CHANGED_RE = re.compile(
    r"\b(?:came|come|coming|taken?|took)\s+(?:them\s+)?off\b"
    r"|\b(?:new|fresh)\s+(?:set|tyres?|tires?|rubber|fronts?|rears?)\b"
    r"|\b(?:old|last|previous)\s+(?:set|tyres?|tires?)\b",
    re.IGNORECASE,
)


def vehicle_engineer_policy(
    output: AgentOutput, state: RaceState, event: RaceEvent
) -> str | None:
    """At pit entry the engineer may not talk as if the tyres had been changed."""
    if event.event_type is not EventType.PIT_ENTRY:
        return None
    said = _TYRES_CHANGED_RE.search(output.spoken_text or "")
    if said is None:
        return None
    return (
        f"it says {said.group(0)!r}, but the car is only entering the pit lane: the tyres are "
        "still on it and nothing says they will be changed"
    )


def _is_car_issue(event: RaceEvent, state: RaceState) -> bool:
    """A repeated mistake the coach's tip did not cure, with a stop to fix the car at.

    Once per stint. With no stop to come the engineer could only repeat the driving
    tip, so nobody is woken and the Watch card carries it (:mod:`rtv.pitwall.advice`).
    """
    told = told_by(event)
    return (
        event.payload.get("issue") in ("lockup", "wheelspin", "offtrack")
        and bool(told)
        and AGENT_NAME not in told
        and bool(event.payload.get("car_fix_at_stop"))
    )


def _tyres_are_readable(event: RaceEvent, state: RaceState) -> bool:
    """A stint review is only worth a call when there is tyre data to review."""
    return bool(state.capabilities.tyres and (state.tyres.temps or state.tyres.pressures))


def _rain_arrives(event: RaceEvent, state: RaceState) -> bool:
    """Water on the track is a grip and tyre-temperature question for the car."""
    return is_rain(event.payload)


VEHICLE_ENGINEER_TRIGGERS: tuple[Trigger, ...] = (
    Trigger(
        EventType.RECURRING_ISSUE.value,
        predicate=_is_car_issue,
        label="a repeated mistake the coach's tip did not cure",
        cooldown_s=45.0,
    ),
    Trigger(
        EventType.TYRE_OUT_OF_BAND.value,
        label="tyre temperature or pressure out of band",
        cooldown_s=60.0,
    ),
    Trigger(
        EventType.CAR_HEALTH_WARNING.value,
        label="engine temperature, warning light or tow",
        cooldown_s=30.0,
    ),
    # There is no separate stint_end event: pit entry *is* the end of the stint,
    # and it already carries the lap, the stint number and the fuel remaining.
    Trigger(
        EventType.PIT_ENTRY.value,
        predicate=_tyres_are_readable,
        label="stint end (post-stint tyre and brake review)",
        cooldown_s=0.0,
    ),
    # Director-only (eval rehearsals, rtv.director): a scripted weather step that
    # brings water. Nothing in a live session emits weather_change.
    Trigger(
        EventType.WEATHER_CHANGE.value,
        predicate=_rain_arrives,
        label="rain arrives",
        cooldown_s=60.0,
    ),
    # A question the driver asked that needs judgement (rtv.pitwall.questions).
    question_trigger(AGENT_NAME),
)


# --------------------------------------------------------------------------
# context
# --------------------------------------------------------------------------
def vehicle_engineer_slice(state: RaceState) -> dict:
    """The car, and only the car.

    No standings and no fuel plan: the engineer has no business quoting a gap or a
    pit window, and every section left out is a number it cannot say. ``stint`` is
    the one stop-derived figure it gets: how many laps the set still runs, as a count.
    """
    return {
        "version": state.version,
        "session": state.session.model_dump(mode="json"),
        "flags": state.flags.model_dump(mode="json"),
        "player": state.player.model_dump(mode="json"),
        "tyres": state.tyres.model_dump(mode="json"),
        "car_health": state.car_health.model_dump(mode="json"),
        "conditions": state.conditions.model_dump(mode="json"),
        "track": state.track.model_dump(mode="json", exclude={"stretches", "lap_length_m"}),
        # Read-only: the tyre posture and pace target, not the stop.
        "plan": plan_view(state, "posture"),
        # Task R5: the laps left on this set, as a count (the stop lap stays hidden).
        "stint": stint_horizon(state),
        "capabilities": state.capabilities.model_dump(mode="json"),
    }


def vehicle_engineer_subject(event: RaceEvent, output: AgentOutput) -> str:
    """Supersede per system, not per agent.

    Two tyre-temperature advisories collapse into the newest one, but a tyre note
    and an oil-temperature note are different problems and must both be heard.
    A request to box now is a pit-stop decision (``damage_stop`` or ``tyre_stop``,
    in the strategist's decision group, :mod:`rtv.pitwall.decisions`).
    """
    finding = getattr(output, "finding", None) or event.event_type.value
    if getattr(output, "pit_request", "none") == "box_now":
        return "tyre_stop" if finding in ("tyre_temps", "tyre_pressures") else "damage_stop"
    if finding in ("tyre_temps", "tyre_pressures"):
        return "tyres"
    if finding in ("brake_lockup", "traction"):
        return "grip"
    if finding in ("car_health", "damage"):
        return "car_health"
    return f"engineer:{finding}"


def vehicle_engineer_validity(
    message: RadioMessage, state: RaceState, event: RaceEvent, pit_entry_pct: float | None
) -> dict:
    """A "box now" stops being true once this lap's stop is missed or has happened."""
    if (message.data or {}).get("pit_request") != "box_now":
        return {}
    return box_call_rules(state.player.lap, pit_entry_pct)


VEHICLE_ENGINEER = AgentSpec(
    name=AGENT_NAME,
    role_prompt=VEHICLE_ENGINEER_PROMPT,
    output_model=EngineerCall,
    tools=(
        T.GET_TYRE_TREND,
        T.GET_RECENT_DETECTOR_EVENTS,
        T.GET_CORNER_DETAIL,
        T.GET_CAR_HEALTH,
        T.GET_SETUP_SNAPSHOT,
        T.GET_RACE_STATE_SLICE,
        T.GET_RACE_PLAN,
        T.GET_LAP_TIME_DEGRADATION,
    ),
    triggers=VEHICLE_ENGINEER_TRIGGERS,
    # The numbers are all computed upstream; this is pattern-reading, not
    # reasoning about a decision tree, so it sits on the fast model.
    tier="fast",
    max_tokens=1200,
    cooldown_s=45.0,
    state_slice=vehicle_engineer_slice,
    subject=vehicle_engineer_subject,
    policy=vehicle_engineer_policy,
    withheld_text="Engineer call withheld.",
    # What its runs on the Spa replay called first, nearly every time.
    prefetch=(
        ("get_car_health", {}),
        ("get_tyre_trend", {}),
        ("get_recent_detector_events", {"limit": 10}),
    ),
    max_tool_iterations=3,
    max_age_s=20.0,
    validity=vehicle_engineer_validity,
)


def priority_for(finding: str, severity: str = "advisory") -> RadioPriority:
    """The severity a given finding *should* carry. Used by the eval harness."""
    if finding in ("car_health", "damage"):
        return RadioPriority.CRITICAL if severity == "critical" else RadioPriority.ADVISORY
    if finding == "none":
        return RadioPriority.INFO
    return RadioPriority.ADVISORY
