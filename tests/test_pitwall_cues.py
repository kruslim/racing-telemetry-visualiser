"""The coach does not contradict itself or the race: the Spa re-test of 24 December 2026.

The words are the calls that went on the air there, the offs are the ones the detector saw.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from rtv.pitwall import tools as T
from rtv.pitwall.advice import NOTHING_NEW, AdviceLedger
from rtv.pitwall.agents.coach import CoachCall
from rtv.pitwall.agents.vehicle_engineer import EngineerCall, vehicle_engineer_policy
from rtv.pitwall.cues import cue_policy, direction, throttle_sooner
from rtv.pitwall.framework import EventRef, RadioMessage, RadioPriority, ToolContext
from rtv.pitwall.validator import FactSet
from rtv.racestate.models import EventType, RaceEvent, RaceState, Severity

SPEAKERS = {"label": "T4", "name": "Speaker's Corner", "provisional": False}
CAMPUS = {"label": "T7", "name": "Campus", "provisional": False}
BLANCHIMONT = {
    "label": "Blanchimont", "name": "Blanchimont", "provisional": False, "off_map": True,
}  # fmt: skip
STATE = RaceState()


def _event(kind=EventType.OFFTRACK, lap=6, place=None, pct=0.48, **payload) -> RaceEvent:
    payload = {"place": place, "lap_dist_pct": pct, **payload} if place else payload
    return RaceEvent(
        event_type=kind, tick=lap, session_time=lap * 140.0, lap=lap,
        severity=Severity.ADVISORY, payload=payload,
    )  # fmt: skip


def _call(text, corner="T4 Speaker's Corner", cue="") -> CoachCall:
    return CoachCall(
        priority=RadioPriority.ADVISORY, spoken_text=text, detail_text="", theme="braking",
        corner=corner, cue=cue, confidence="high", rationale="",
    )  # fmt: skip


class Race:
    """A ledger fed with offs and aired cues, and the coach's policy over what it shows."""

    def __init__(self) -> None:
        self.ledger = AdviceLedger()

    def off(self, lap, place, pct=0.48) -> RaceEvent:
        return self.ledger.stamp(_event(lap=lap, place=place, pct=pct), STATE, {})

    def aired(self, text, corner, lap, **kw) -> RadioMessage:
        event = _event(EventType.STINT_LAP_MILESTONE, lap=lap)
        call = _call(text, corner)
        message = RadioMessage(
            agent="coach", priority=call.priority, spoken_text=text, detail_text="",
            data=call.model_dump(mode="json"), event_ref=EventRef.of(event),
            session_time=event.session_time, subject="coaching", **kw,
        )  # fmt: skip
        self.ledger.record(message, event, STATE)
        return message

    def judge(self, call, event, facts=None) -> str | None:
        return cue_policy(call, STATE, self.ledger.context("coach", event, STATE), facts=facts)


def _trace(lap: int, text: str, corner=CAMPUS) -> FactSet:
    facts = FactSet()
    facts.add(
        "get_corner_detail",
        {
            "telemetry": {
                "available": True, "main_lap": lap,
                "corner": {**corner, "diagnostics": [{"text": text, "distance_m": 4794.0}]},
            }
        },
    )  # fmt: skip
    return facts


@pytest.mark.parametrize(
    ("text", "way"),
    [
        ("Brake earlier, get it settled before you turn in.", "slower"),
        ("Campus: you're braking nine metres early. Brake later, get back on it sooner.", "faster"),
        ("You're 13 under the minimum, carry more speed in and trust the grip.", "faster"),
        ("Brake later and carry the speed in.", "faster"),
        ("Brake a touch earlier and get to full throttle sooner on exit.", "slower"),
        ("Ease off the pedal sooner, don't carry it so deep.", None),
        ("Don't brake later there.", None),
        ("Get to full throttle earlier on the way out.", None),
        ("You braked later than the reference.", None),
        ("Keep it on the black stuff all the way through.", None),
        ("Carry less speed in.", "slower"),
    ],
)
def test_which_way_a_cue_points(text, way):
    found = direction(text)
    assert (found and found[0]) == way


def test_after_an_off_the_coach_may_not_say_go_faster_there():
    race = Race()
    for lap in (5, 6):
        race.off(lap, SPEAKERS)
    event = race.off(7, SPEAKERS)
    said = "Speaker's Corner again. You're 13 under the reference, carry more speed in."
    assert "went off on lap 5, 6, 7" in race.judge(_call(said), event)
    assert race.judge(_call("Brake earlier, get it settled before you turn in."), event) is None
    # Another corner, and the same one once it has been clean for a while.
    assert race.judge(_call("Brake later there.", "T3 Bruxelles"), event) is None
    review = _event(EventType.STINT_LAP_MILESTONE, lap=12)
    assert race.judge(_call("Brake later there."), review) is None


@pytest.mark.parametrize(
    ("text", "sooner"),
    [
        ("Get back to full throttle sooner, you're waiting 23 metres too long.", True),
        ("Get settled on entry, then pick up full throttle earlier on the way out.", True),
        ("Get the car settled earlier before you pick up the throttle.", False),
        ("Ease off the throttle sooner.", False),
        ("Don't chase the throttle earlier there.", False),
        ("Squeeze the throttle on, don't stab it.", False),
    ],
)
def test_after_an_off_the_coach_may_not_say_throttle_sooner_there(text, sooner):
    assert throttle_sooner(text) is sooner
    offs = [{"corner": "Campus", "label": "T7", "laps": [6]}]
    after_off = _event(lap=6, place=CAMPUS, offs_by_corner=offs)
    refused = cue_policy(_call(text, corner="T7 Campus"), None, after_off)
    assert (refused is not None and "throttle sooner" in refused) is sooner
    clean = _event(lap=6, place=CAMPUS, offs_by_corner=[])
    assert cue_policy(_call(text, corner="T7 Campus"), None, clean) is None


def test_a_cue_is_not_reversed_without_a_new_reason():
    race = Race()
    race.aired("Brake later, get back on it sooner.", "T7 Campus", 6)
    review = _event(EventType.STINT_LAP_MILESTONE, lap=16)
    turn = _call("Brake a touch earlier on the way in.", "T7 Campus")
    assert "was told to brake later at T7 Campus on lap 6" in race.judge(turn, review)
    assert race.judge(_call("Brake later.", "Campus"), review) is None  # the same advice
    # The trace that justifies it has to be newer than the advice it reverses.
    late = "Brake point 20 m late"
    assert race.judge(turn, review, _trace(6, late)) is not None
    assert race.judge(turn, review, _trace(15, "Brake point 9 m early")) is not None
    assert race.judge(turn, review, _trace(15, late)) is None
    # So does an off there: the earlier advice was too much.
    assert race.judge(turn, race.off(16, CAMPUS, pct=0.71)) is None


def test_new_tyres_do_not_make_the_coach_forget_but_a_dropped_cue_was_never_said():
    race = Race()
    message = race.aired("Brake earlier into there.", "T4 Speaker's Corner", 5)
    turn, review = _call("Brake later there."), _event(EventType.STINT_LAP_MILESTONE, lap=16)
    second_stint = RaceState()
    second_stint.player.stint = 2
    shown = race.ledger.context("coach", review, second_stint)
    assert shown.payload["cues_given"] == [
        {"corner": "Speaker's Corner", "label": "T4", "lap": 5, "cue": "brake earlier",
         "way": "slower"}
    ]  # fmt: skip
    assert cue_policy(turn, second_stint, shown) is not None
    message.expired = True
    assert race.judge(turn, review) is None


def test_offs_are_counted_at_the_corner_the_call_is_about():
    race = Race()
    race.off(11, SPEAKERS)
    race.off(12, SPEAKERS)
    event = race.off(12, BLANCHIMONT, pct=0.9)
    said = "Blanchimont: tidy it up on the way in, that's three offs in three laps."
    assert "gone off there 1 time(s)" in race.judge(_call(said, "Blanchimont"), event)
    event = race.off(14, BLANCHIMONT, pct=0.9)
    said = "Blanchimont: keep it on the black stuff, that's the second excursion there."
    assert race.judge(_call(said, "Blanchimont"), event) is None


@pytest.mark.parametrize("text", ["Fuel's critical, box this lap.", "Tidy it up and pit now."])
def test_the_coach_never_calls_the_stop(text):
    assert "strategist" in cue_policy(_call(text), STATE, _event(place=SPEAKERS))


def test_the_coach_may_name_the_pit_wall_and_the_pit_straight():
    assert cue_policy(_call("Stay left past the pit wall."), STATE, _event()) is None


def _review(text, finding="tyre_pressures", note=None) -> EngineerCall:
    return EngineerCall(
        priority=RadioPriority.INFO, spoken_text=text, detail_text="", finding=finding,
        setup_note=note, confidence="medium", rationale="",
    )  # fmt: skip


def test_at_pit_entry_the_tyres_are_still_on_the_car():
    entry = _event(EventType.PIT_ENTRY, lap=12)
    came_off = _review("Set came off in good shape, pressures levelled off.")
    assert "came off" in vehicle_engineer_policy(came_off, STATE, entry)
    assert vehicle_engineer_policy(_review("Pressures have levelled off."), STATE, entry) is None
    assert vehicle_engineer_policy(came_off, STATE, _event(EventType.DRIVER_QUESTION)) is None


def test_a_stint_review_with_nothing_to_do_is_not_said_over_the_stop():
    entry, ledger = _event(EventType.PIT_ENTRY, lap=12), AdviceLedger()

    def withheld(call):
        message = RadioMessage(
            agent="vehicle_engineer", priority=call.priority, spoken_text=call.spoken_text,
            detail_text="", data=call.model_dump(mode="json"), event_ref=EventRef.of(entry),
            session_time=1.0, subject="tyres",
        )  # fmt: skip
        return ledger.withhold(message, entry, STATE)

    assert withheld(_review("Nothing to change.", finding="none")) == NOTHING_NEW
    assert withheld(_review("Bias back two clicks.", finding="none", note="Bias 55%")) is None
    assert withheld(_review("Right front is high.")) is None


def test_a_lap_that_went_off_at_the_corner_is_not_compared_there():
    corner = SimpleNamespace(
        label="T4", name="Speaker's Corner", near=None, type="Slow corner", distance=467.0,
        sector=2, min_main=130.0, min_ref=135.0, net_dt=0.1, diags=[],
    )  # fmt: skip
    asked: list[tuple[int, int]] = []

    def lap_findings(_sid, main, ref):
        asked.append((main, ref))
        return SimpleNamespace(lap_length_m=1000.0, corners=[corner], notes=[])

    laps = [
        {"lap": n, "lap_time": t, "is_valid": True}
        for n, t in [(2, 144.0), (3, 141.7), (4, 142.5), (5, 141.6), (6, 140.6)]
    ]
    state = RaceState.model_validate(
        {
            "player": {"lap": 7},
            "track": {
                "lap_length_m": 1000.0, "corner_map_lap": 4, "provisional": False,
                "corners": [{"label": "T4", "name": "Speaker's Corner", "lap_dist_pct": 0.467}],
            },
        }
    )  # fmt: skip

    def detail(off_laps):
        events = [_event(lap=n, place=SPEAKERS, pct=0.47) for n in off_laps]
        ctx = ToolContext(
            state=state, event=_event(lap=7, place=SPEAKERS, pct=0.47), events=events,
            extras={
                "session_id": "s", "coaching": SimpleNamespace(lap_findings=lap_findings),
                "repo": SimpleNamespace(get_laps=lambda _sid: laps),
            },
            config={}, agent="coach",
        )  # fmt: skip
        return T.GET_CORNER_DETAIL(ctx, {})["telemetry"]

    assert detail([])["available"] and asked[-1] == (5, 6)
    assert detail([5, 6])["available"] and asked[-1] == (4, 3)
    blind = detail([3, 4, 5, 6])
    assert blind["available"] is False and "went off at this corner" in blind["unavailable"]
