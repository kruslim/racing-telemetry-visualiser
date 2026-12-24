"""One tip per repeated mistake: what the driver was told decides who speaks, not a count.

The patterns are the Phillip Island F4 test's: Honda corner locks up every lap, MG Corner
is reported 33 s later while the coach is still on cooldown. Offline: the agents run on
``ScriptedProvider`` and the recurring events are built here.
"""

from __future__ import annotations

import json

import pytest
from evals.synthetic_race import ScenarioSpec, replay_scenario

from rtv.pitwall.activity import ActivityLog
from rtv.pitwall.advice import NO_CAR_CHANGE, NOTHING_NEW
from rtv.pitwall.agents.coach import COACH, CoachCall
from rtv.pitwall.agents.vehicle_engineer import VEHICLE_ENGINEER, EngineerCall
from rtv.pitwall.framework import RadioPriority
from rtv.pitwall.orchestrator import PitwallOrchestrator
from rtv.pitwall.provider import ScriptedProvider
from rtv.pitwall.radio import RadioFeed
from rtv.racestate import RaceStateEngine
from rtv.racestate.models import (
    EventType,
    FlagPhase,
    PlanElement,
    RaceEvent,
    RacePlan,
    Severity,
)

HONDA = ("C08", {"label": "T2", "name": "Honda corner", "provisional": False})
MG = ("C14", {"label": "T5", "name": "MG Corner", "provisional": False})


@pytest.fixture(scope="module")
def base():
    engine = RaceStateEngine(source="replay")
    replay_scenario(engine, ScenarioSpec())
    return engine


class Wall:
    """A coach and an engineer on one radio, with the race state under the test's hand."""

    def __init__(self, engine, *, stop: bool = False, setup: bool = True) -> None:
        self.state = engine.snapshot().model_copy(deep=True)
        self.state.stale = False
        self.state.flags.phase = FlagPhase.GREEN
        self.state.player.stint = 1
        self.state.player.laps_on_tyres = 4
        self.set_stop(stop)
        self.setup = {"setup": {"BrakeBias": "57.0%"}} if setup else {}
        self.reopened: list[tuple[str, str]] = []
        self.answers = {"coach": _tip(), "vehicle_engineer": _car_fix()}
        self.provider = ScriptedProvider(lambda *, agent, **_: self.answers[agent])
        self.log = ActivityLog()
        self.dropped: list = []
        wall = self

        class Engine:
            bus = engine.bus

            def snapshot(self):
                return wall.state

            def setup_snapshot(self):
                return wall.setup

            def reopen_recurrence(self, issue, corner):
                wall.reopened.append((issue, corner))

        self.orch = PitwallOrchestrator(
            Engine(), self.provider, [COACH, VEHICLE_ENGINEER],
            feed=RadioFeed(), clock=None, activity=self.log,
        )
        self.orch.feed.subscribe_callback(lambda m: m.expired and self.dropped.append(m))

    def set_stop(self, stop: bool) -> None:
        self.state.plan = RacePlan(stop_count=PlanElement(value=1 if stop else 0))

    async def send(self, event: RaceEvent) -> list[str]:
        """The agents whose call on ``event`` went on the channel."""
        self.state.player.lap = event.lap
        messages = await self.orch.handle_event(event, self.state)
        return [m.agent for m in messages if not m.expired and not m.refused]

    def skipped(self) -> dict[str, str]:
        rows = [r for r in self.log.history(500) if r["kind"] == "dispatch"]
        return rows[-1]["data"]["skipped"]

    def prompt(self) -> dict:
        """The event payload the last model call was shown."""
        text = self.provider.calls[-1]["messages"][0]["content"]
        text = text if isinstance(text, str) else text[0]["text"]
        line = next(x for x in text.splitlines() if x.startswith("Event payload: "))
        return json.loads(line.removeprefix("Event payload: "))


def _tip(theme="braking", corner="Honda corner", text="Brake a touch earlier there."):
    return CoachCall(
        priority=RadioPriority.ADVISORY, spoken_text=text, detail_text="Pattern.", theme=theme,
        corner=corner, cue=text, confidence="medium", rationale="Pattern.",
    )  # fmt: skip


def _car_fix(note: str | None = "Move the brake bias rearward.", finding="brake_lockup"):
    return EngineerCall(
        priority=RadioPriority.ADVISORY, spoken_text="Still locking. Bias comes back at the stop.",
        detail_text="Pattern.", finding=finding, corner="Honda corner", setup_note=note,
        confidence="medium", rationale="Pattern.",
    )  # fmt: skip


def _pattern(lap: int, where=HONDA, issue="lockup", laps=None, t=None) -> RaceEvent:
    corner, place = where
    laps = laps or [lap - 2, lap - 1, lap]
    return RaceEvent(
        event_type=EventType.RECURRING_ISSUE,
        tick=lap * 5400,
        session_time=t if t is not None else lap * 90.0,
        lap=lap,
        severity=Severity.ADVISORY,
        payload={
            "issue": issue, "corner": corner, "occurrences": len(laps), "window_laps": 5,
            "laps": laps, "first_lap": laps[0], "last_lap": laps[-1], "place": place,
        },
    )  # fmt: skip


def _off(lap: int, *, pct: float = 0.42, place=HONDA[1], provisional=False) -> RaceEvent:
    if provisional:  # before the first clean lap is mapped
        place = {"label": "C08", "name": None, "provisional": True}
    return RaceEvent(
        event_type=EventType.OFFTRACK, tick=lap * 5400, session_time=lap * 90.0, lap=lap,
        severity=Severity.ADVISORY, payload={"lap_dist_pct": pct, "place": place},
    )  # fmt: skip


def _milestone(lap: int) -> RaceEvent:
    return RaceEvent(
        event_type=EventType.STINT_LAP_MILESTONE, tick=lap * 5400, session_time=lap * 90.0,
        lap=lap, severity=Severity.INFO, payload={"stint": 1},
    )  # fmt: skip


async def test_with_no_stop_to_come_one_tip_is_all_the_driver_hears(base):
    wall = Wall(base, stop=False)
    assert await wall.send(_pattern(4)) == ["coach"]
    assert await wall.send(_pattern(7)) == []
    assert wall.skipped()["coach"] == "already_told"
    assert await wall.send(_pattern(10)) == []
    assert len(wall.provider.calls) == 1  # the repeats did not cost a model call either
    assert wall.reopened == []


async def test_with_a_stop_to_come_the_engineer_offers_the_car_change_once(base):
    wall = Wall(base, stop=True)
    assert await wall.send(_pattern(4)) == ["coach"]
    assert await wall.send(_pattern(7)) == ["vehicle_engineer"]
    assert wall.prompt()["already_told"] == [
        {"corner": "Honda corner", "issue": "lockup", "by": "coach", "lap": 4}
    ]
    assert await wall.send(_pattern(10)) == []
    assert set(wall.skipped().values()) == {"already_told"}


async def test_without_a_setup_to_read_the_engineer_is_not_woken(base):
    wall = Wall(base, stop=True, setup=False)
    assert await wall.send(_pattern(4)) == ["coach"]
    assert await wall.send(_pattern(7)) == []


async def test_an_engineer_with_no_car_change_does_not_air_the_tip_again(base):
    wall = Wall(base, stop=True)
    await wall.send(_pattern(4))
    wall.answers["vehicle_engineer"] = _car_fix(note=None)
    assert await wall.send(_pattern(7)) == []
    assert [m.expired_reason for m in wall.dropped] == [NO_CAR_CHANGE]


async def test_a_pattern_the_cooldown_swallowed_is_asked_for_again_and_told(base):
    """MG Corner, 33 s after Honda: the 5.5 fix counted it as told and nobody ever was."""
    wall = Wall(base)
    assert await wall.send(_pattern(4, t=400.0)) == ["coach"]
    assert await wall.send(_pattern(4, MG, t=433.0)) == []
    assert wall.skipped()["coach"] == "cooldown"
    assert wall.reopened == [("lockup", "C14")]
    wall.answers["coach"] = _tip(corner="MG Corner")
    assert await wall.send(_pattern(5, MG, t=525.0)) == ["coach"]


async def test_a_failed_or_refused_tip_was_not_told(base):
    wall = Wall(base)
    wall.answers["coach"] = _tip(text="Brake 37 metres earlier.")  # not a figure it was given
    assert await wall.send(_pattern(4)) == []
    assert wall.reopened == [("lockup", "C08")]
    wall.answers["coach"] = _tip()
    assert await wall.send(_pattern(6)) == ["coach"]


async def test_a_tip_that_never_aired_was_not_told(base):
    wall = Wall(base)
    await wall.send(_pattern(4))
    (queued,) = wall.orch.feed.pending()
    wall.orch.feed.expire(queued, "no longer valid")
    assert await wall.send(_pattern(7)) == ["coach"]


async def test_the_stint_review_does_not_repeat_a_told_tip(base):
    wall = Wall(base)
    await wall.send(_pattern(4))
    await wall.send(_pattern(4, MG, t=361.0))  # on cooldown, so nobody has called it
    assert await wall.send(_milestone(6)) == []  # answers with the Honda tip again
    assert wall.prompt()["not_told_yet"] == [
        {"corner": "MG Corner", "issue": "lockup", "laps": [2, 3, 4]}
    ]
    (dropped,) = wall.dropped
    assert dropped.expired_reason == "the coach already gave this tip on lap 4"
    assert dropped.speak is False and dropped.seq > 0


async def test_the_stint_review_may_take_an_untold_pattern_which_is_then_told(base):
    wall = Wall(base)
    await wall.send(_pattern(4))
    await wall.send(_pattern(4, MG, t=361.0))
    wall.answers["coach"] = _tip(corner="T5 MG Corner")
    assert await wall.send(_milestone(6)) == ["coach"]
    assert await wall.send(_pattern(7, MG)) == []


async def test_a_review_with_nothing_new_is_silent(base):
    wall = Wall(base)
    wall.answers["coach"] = _tip(theme="none", corner=None, text="You're on it.")
    assert await wall.send(_milestone(6)) == []
    assert [m.expired_reason for m in wall.dropped] == [NOTHING_NEW]


async def test_an_off_is_called_even_at_a_corner_with_a_told_tip(base):
    wall = Wall(base)
    await wall.send(_pattern(4))
    assert await wall.send(_off(6)) == ["coach"]


async def test_offs_at_one_corner_get_a_tip_and_the_pattern_call_not_one_each(base):
    """The Spa race: five offs at Speaker's Corner, five times "brake earlier"."""
    wall = Wall(base)
    assert await wall.send(_off(5, provisional=True)) == ["coach"]
    assert await wall.send(_off(6)) == []
    assert wall.skipped()["coach"] == "already_told"
    assert await wall.send(_off(7)) == []
    assert await wall.send(_pattern(7, issue="offtrack")) == ["coach"]
    assert await wall.send(_off(9)) == []
    assert await wall.send(_off(10, pct=0.72, place=MG[1])) == ["coach"]  # another corner
    wall.state.player.stint = 2
    assert await wall.send(_off(12)) == ["coach"]


async def test_another_issue_at_the_same_corner_is_another_tip(base):
    wall = Wall(base)
    await wall.send(_pattern(4))
    wall.answers["coach"] = _tip(theme="throttle")
    assert await wall.send(_pattern(6, issue="wheelspin")) == ["coach"]


async def test_one_corner_across_a_bucket_edge_is_one_pattern(base):
    wall = Wall(base)
    await wall.send(_pattern(4))
    assert await wall.send(_pattern(6, ("C09", HONDA[1]))) == []


async def test_a_habit_that_stopped_and_came_back_is_told_again(base):
    wall = Wall(base)
    await wall.send(_pattern(4))
    assert await wall.send(_pattern(9, laps=[7, 8, 9])) == []  # it never stopped
    assert await wall.send(_pattern(19, laps=[17, 18, 19])) == ["coach"]


async def test_a_new_stint_or_a_new_session_starts_over(base):
    wall = Wall(base)
    await wall.send(_pattern(4))
    wall.state.player.stint = 2
    assert await wall.send(_pattern(7)) == ["coach"]
    wall.orch.dispatch(
        RaceEvent(event_type=EventType.SESSION_START, tick=1, session_time=800.0, lap=0,
                  severity=Severity.INFO, payload={"session_type": "race"}),  # fmt: skip
        wall.state,
    )
    assert await wall.send(_pattern(10)) == ["coach"]


def test_a_skip_of_a_told_pattern_reads_plainly_on_both_screens():
    from rtv.desktop.model.calls import SKIP_REASONS
    from rtv.desktop.model.pitwall import SKIPPED_WHY

    assert SKIP_REASONS["already_told"] == "already told you about this"
    assert SKIPPED_WHY["already_told"] == "the driver already had this tip"
