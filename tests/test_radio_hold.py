"""Radio calls that can wait are held for a straight; safety calls never are."""

from __future__ import annotations

import asyncio

import pytest

from rtv.pitwall import hold
from rtv.pitwall.activity import ActivityLog
from rtv.pitwall.framework import LATE_PREFIX, EventRef, RadioMessage, RadioPriority
from rtv.pitwall.radio import RadioFeed
from rtv.racestate.driving import DriverLoad, DriverLoadTracker
from rtv.racestate.models import PlayerState, RaceState

BRAKING = {"braking": True, "on_straight": False}
CORNER = {"braking": False, "on_straight": False}
STRAIGHT = {"braking": False, "on_straight": True}


def _message(text="Brake earlier at Campus.", *, agent="coach", made=100.0, **kw) -> RadioMessage:
    return RadioMessage(
        agent=agent,
        priority=kw.pop("priority", RadioPriority.ADVISORY),
        spoken_text=text,
        detail_text=text,
        event_ref=EventRef(event_type="offtrack", key="offtrack", tick=1, session_time=made),
        session_time=made,
        subject=kw.pop("subject", "coaching"),
        computed_at_session_time=made,
        **kw,
    )


def _box(**kw) -> RadioMessage:
    return _message(
        "Box this lap, fuel only.", agent="strategist", subject="pit_stop",
        priority=RadioPriority.CRITICAL, data={"recommendation": "box_now"},
        valid_until_lap=12, invalid_if_on_pit_road=True, **kw,
    )


class Radio:
    """A feed on a hand-driven clock, pedals and lap."""

    def __init__(self, **kw) -> None:
        self.state = RaceState(player=PlayerState(lap=12, lap_dist_pct=0.3, on_pit_road=False))
        self.load: DriverLoad | None = None
        self.activity = ActivityLog(clock=lambda: (self.state.session_time, 0))
        self.feed = RadioFeed(
            state_source=lambda: self.state, load_source=lambda: self.load,
            tracer=self.activity, **kw,
        )

    def at(self, now: float, doing: dict, **load) -> list[str]:
        self.state.session_time = now
        where = {"lap": 12, "lap_dist_pct": 0.3}
        self.load = DriverLoad(session_time=now, **doing, **{**where, **load})
        return [m.spoken_text for m in self.feed.pump(now)]

    def trace(self, kind: str) -> list[dict]:
        return [r["data"] for r in self.activity.history() if r["kind"] == kind]


# ---- the radio -----------------------------------------------------------
def test_a_call_waits_for_the_straight_and_the_wait_can_be_seen():
    radio = Radio()
    message = _message()
    radio.feed.publish(message)
    assert radio.at(100, BRAKING) == []
    assert (message.held, message.held_reason, message.held_s) == (True, "braking", 0)
    assert radio.at(103, CORNER) == []
    assert (message.held_reason, message.held_s) == ("cornering", 3)
    assert radio.feed.pending()[0].to_api()["held"] is True

    assert radio.at(105, STRAIGHT) == ["Brake earlier at Campus."]
    assert (message.held, message.held_s, message.released_by) == (False, 5, "straight")
    [held], [aired] = radio.trace("radio_held"), radio.trace("radio_aired")
    assert held["message_id"] == aired["message_id"] == message.message_id
    assert held["held_reason"] == "braking"
    assert (aired["held_s"], aired["released_by"]) == (5, "straight")
    assert radio.feed.stats()["held"] == 1


def test_a_call_ready_on_a_straight_airs_at_once_and_was_never_held():
    radio = Radio()
    message = _message()
    radio.feed.publish(message)
    assert radio.at(100, STRAIGHT) == [message.spoken_text]
    assert message.held_s is None and message.released_by is None
    assert radio.trace("radio_held") == []


def test_a_call_does_not_start_on_a_straight_it_would_overrun():
    radio = Radio()
    radio.feed.publish(_message(" ".join(["word"] * 20)))  # 8 s of airtime
    assert radio.at(100, STRAIGHT, clear_s=4.0, longest_clear_s=20.0) == []
    assert radio.feed.pending()[0].held_reason == "straight"
    assert len(radio.at(130, STRAIGHT, clear_s=9.0, longest_clear_s=20.0)) == 1


def test_a_call_longer_than_every_straight_takes_the_longest():
    radio = Radio()
    radio.feed.publish(_message(" ".join(["word"] * 25)))  # 10 s of airtime
    assert radio.at(100, STRAIGHT, clear_s=3.0, longest_clear_s=6.0) == []
    assert len(radio.at(110, STRAIGHT, clear_s=5.8, longest_clear_s=6.0)) == 1


def test_waiting_for_a_straight_does_not_make_a_call_late():
    radio = Radio()
    on_time, late = _message(max_age_s=10.0), _message("Old news.", subject="x", max_age_s=10.0)
    radio.feed.publish(on_time)
    radio.at(105, BRAKING)
    radio.at(150, STRAIGHT)
    assert not on_time.late

    radio.feed.publish(late)  # 60 s old before it was ever held
    radio.at(160, BRAKING)
    assert radio.at(170, STRAIGHT) == [LATE_PREFIX + "Old news."]
    assert late.late_by_s == 60  # the ten seconds held are not in it


@pytest.mark.parametrize(
    "message",
    [
        _message("Yellow flag.", agent="spotter", priority=RadioPriority.CRITICAL),
        _message("Oil pressure gone.", agent="vehicle_engineer", priority=RadioPriority.CRITICAL),
        _message("Car left.", agent="spotter", expires_at_session_time=101.5),
        _message("P4 behind, closing.", agent="spotter", subject_car_idx=7),
        _message("How is my fuel?", agent="driver", speak=False),
    ],
    ids=["yellow", "engine", "alongside", "one car", "shown only"],
)
def test_what_never_waits(message):
    radio = Radio()
    radio.feed.publish(_message(priority=RadioPriority.CRITICAL, subject="pit_stop",
                                agent="strategist", data={"recommendation": "box_now"}))
    assert radio.at(100, BRAKING) == []
    radio.feed.publish(message)  # also passes the held stop call
    assert radio.at(100.5, BRAKING) == [message.spoken_text]


def test_a_held_box_call_is_not_passed_by_a_call_that_can_wait():
    radio = Radio()
    box, chat = _box(), _message("Fine.")
    radio.feed.publish(chat)
    radio.feed.publish(box)
    # Room for one word, not for the box call: the word must not take the straight.
    assert radio.at(100, STRAIGHT, clear_s=1.5, longest_clear_s=20.0, lap_left_s=90.0) == []
    assert radio.at(110, STRAIGHT, clear_s=9.0, longest_clear_s=20.0, lap_left_s=80.0) == [
        box.spoken_text
    ]


def test_a_short_call_may_use_a_straight_a_longer_one_cannot():
    radio = Radio()
    radio.feed.publish(_message(" ".join(["word"] * 20)))
    radio.feed.publish(_message("P5.", agent="spotter", subject="answer"))
    assert radio.at(100, STRAIGHT, clear_s=3.0, longest_clear_s=20.0) == ["P5."]


def test_a_box_call_airs_before_the_pit_entry_straight_or_not():
    radio = Radio()
    box = _box()
    radio.feed.publish(box)
    assert radio.at(100, CORNER, lap_left_s=60.0) == []
    assert radio.at(130, BRAKING, lap_left_s=20.0) == [box.spoken_text]
    assert box.released_by == "deadline"


def test_a_box_call_uses_the_learned_pit_entry():
    radio = Radio()
    radio.feed.seconds_between = lambda start, end: 11.0
    box = _box(invalid_if_lap_dist_past=0.9)
    radio.feed.publish(box)
    assert radio.at(100, CORNER, lap_left_s=60.0) == [box.spoken_text]


def test_a_box_call_is_not_held_before_the_lap_is_known():
    radio = Radio()
    radio.feed.publish(_box())
    assert len(radio.at(100, BRAKING)) == 1


def test_a_held_call_still_expires_and_is_still_superseded():
    radio = Radio()
    old, new = _message("Old."), _message("New.", made=101.0, valid_until_lap=12)
    seen: list[RadioMessage] = []
    radio.feed.subscribe_callback(seen.append)
    radio.feed.publish(old)
    radio.at(100, BRAKING)
    radio.feed.publish(new)
    radio.at(102, BRAKING, lap_left_s=50.0)
    radio.state.player.lap = 13
    assert radio.at(103, BRAKING, lap=13) == []
    assert [(m.spoken_text, m.superseded, m.expired, m.held) for m in seen] == [
        ("Old.", True, False, False), ("New.", False, True, False),
    ]


def test_no_straight_for_too_long_airs_it_once_the_brakes_are_off():
    radio = Radio(max_hold_s=30.0)
    message = _message()
    radio.feed.publish(message)
    assert radio.at(100, CORNER) == []
    assert radio.at(131, BRAKING) == []
    assert len(radio.at(132, CORNER)) == 1
    assert message.released_by == "max_wait"


def test_an_answer_to_the_driver_waits_less():
    radio = Radio()
    radio.feed.publish(_message("P5.", in_reply_to="q", subject="answer"))
    assert radio.at(100, CORNER) == []
    assert len(radio.at(100 + hold.ANSWER_MAX_HOLD_S, CORNER)) == 1


def test_a_remark_no_straight_had_room_for_is_dropped_not_said_in_a_corner():
    """Spa, lap 3: 70 s of waiting to say "Nothing to do"."""
    radio = Radio()
    remark = _message("Nothing to do.", agent="vehicle_engineer", priority=RadioPriority.INFO)
    read_out = _message("Incident, 1 of 17.", agent="race_control", subject="rc",
                        priority=RadioPriority.INFO, source="template")
    radio.feed.publish(remark)
    radio.feed.publish(read_out)
    assert radio.at(100, CORNER) == []
    assert radio.at(100 + hold.DEFAULT_MAX_HOLD_S - 1, CORNER) == []
    assert radio.at(100 + hold.DEFAULT_MAX_HOLD_S, CORNER) == ["Incident, 1 of 17."]
    assert remark.expired and "no straight had room" in remark.expired_reason


def _plan(made, lap, *, rec="plan_stop", fuel=15.0, **kw) -> RadioMessage:
    critical = rec == "box_now"
    return _message(
        f"{rec} {lap} at {made}", agent="strategist", made=made,
        subject=kw.pop("subject", "pit_stop"),
        priority=RadioPriority.CRITICAL if critical else RadioPriority.INFO,
        data={"recommendation": rec, "target_lap": lap, "fuel_to_add_l": fuel},
        valid_until_lap=lap, **kw,
    )


def _said(radio, *messages) -> list[bool]:
    """Whether each call airs, one after the other on an open straight."""
    out = []
    for m in messages:
        radio.feed.publish(m)
        out.append(bool(radio.at(m.session_time + 10, STRAIGHT)))
    return out


def test_an_unchanged_stop_plan_is_said_once():
    """Spa: lap 13 three times, then lap 12 a minute after the driver asked for the plan."""
    radio = Radio()
    answer = _plan(1081, 12, in_reply_to="q", subject="answer:q")
    calls = [_plan(227, 13), _plan(510, 13, fuel=17.0), _plan(573, 13), answer, _plan(1100, 12)]
    assert _said(radio, *calls) == [True, False, False, True, False]
    assert calls[1].expired_reason == "the driver already has this call"
    # Asked again, it is answered again; and a plan that moves back is news.
    again = _plan(1200, 12, in_reply_to="r", subject="answer:r")
    assert _said(radio, again, _plan(1300, 13)) == [True, True]


def test_box_this_lap_is_said_once_per_stop_lap():
    radio = Radio()
    first, second = _plan(100, 12, rec="box_now"), _plan(150, 12, rec="box_now")
    assert _said(radio, first, second) == [True, False]
    more_fuel = _plan(200, 12, rec="box_now", fuel=22.0)
    radio.state.player.lap = 12
    assert _said(radio, more_fuel) == [True]
    radio.state.player.lap = 13  # missed it: the next lap's call is a new one
    assert _said(radio, _plan(300, 13, rec="box_now")) == [True]


def test_a_box_call_that_never_aired_is_not_a_reason_to_drop_the_next():
    radio = Radio()
    first, second = _plan(100, 12, rec="box_now"), _plan(150, 12, rec="box_now")
    radio.feed.expire(first, "gone")
    assert _said(radio, second) == [True]


def test_the_pit_lane_is_a_good_moment():
    radio = Radio()
    radio.feed.publish(_message())
    assert len(radio.at(100, CORNER, idle=True)) == 1


@pytest.mark.parametrize("off", ["setting", "no channels"])
def test_nothing_is_held_when_the_rule_is_off_or_blind(off):
    radio = Radio(max_hold_s=0.0) if off == "setting" else Radio()
    radio.feed.publish(_message())
    radio.at(99, BRAKING) if off == "setting" else None
    radio.state.session_time = 100
    radio.load = radio.load if off == "setting" else None
    radio.feed.pump(100)
    assert radio.feed.stats()["emitted"] == 1


def test_an_old_reading_of_the_driver_holds_nothing():
    radio = Radio()
    radio.feed.publish(_message())
    radio.at(100, BRAKING)
    assert len(radio.feed.pump(100 + hold.MAX_LOAD_AGE_S + 1)) == 1  # no frames since


def test_flush_ignores_the_hold():
    radio = Radio()
    radio.feed.publish(_message())
    radio.at(100, BRAKING)
    assert len(radio.feed.flush()) == 1


async def test_a_stopped_clock_lets_held_calls_go(monkeypatch):
    monkeypatch.setattr("rtv.pitwall.radio.FROZEN_CLOCK_S", 0.3)
    radio = Radio()
    radio.at(100, BRAKING)
    radio.feed.publish(_message())
    task = asyncio.create_task(radio.feed.run())
    try:
        await asyncio.sleep(0.1)
        assert radio.feed.emitted == 0 and radio.feed.pending()[0].held
        for _ in range(100):
            if radio.feed.emitted:
                break
            await asyncio.sleep(0.05)
        assert radio.feed.emitted == 1
    finally:
        task.cancel()


# ---- learning where the driver brakes ------------------------------------
LAP_S = 100.0


def _drive(tracker: DriverLoadTracker, laps, *, start=0.0, until=1.0, pit_lap=None, hz=10):
    """Laps of 100 s, braking from 40 to 45 % and 80 to 82 %, cornering to 50 %."""
    t = start
    for lap in laps:
        for i in range(int(LAP_S * hz * (until if lap == laps[-1] else 1.0))):
            pct = i / (LAP_S * hz)
            brake = 0.40 <= pct < 0.45 or 0.80 <= pct < 0.82
            corner = 0.45 <= pct < 0.50
            tracker.observe(
                {"Brake": 0.8 * brake, "Throttle": 0.0 if brake else 1.0,
                 "LatAccel": 15.0 if corner else 1.0, "Speed": 50.0},
                t, lap=lap, pct=pct, on_pit_road=lap == pit_lap,
            )
            t += 1 / hz
    return tracker.load()


def test_the_first_lap_knows_now_but_not_what_is_coming():
    load = _drive(DriverLoadTracker(), [1], until=0.2)
    assert load.on_straight and load.clear_s is None and load.lap_left_s is None


def test_a_learned_lap_says_how_long_the_straight_lasts():
    load = _drive(DriverLoadTracker(), [1, 2], until=0.2)
    assert load.clear_s == pytest.approx(20, abs=0.5)
    assert load.lap_left_s == pytest.approx(80, abs=0.5)
    # From the exit of the last braking zone round to the first one of the next lap.
    assert load.longest_clear_s == pytest.approx(58, abs=0.5)
    late_in_the_lap = _drive(DriverLoadTracker(), [1, 2], until=0.9)
    assert late_in_the_lap.clear_s == pytest.approx(50, abs=0.5)


def test_braking_and_cornering_are_not_a_straight():
    braking = _drive(DriverLoadTracker(), [1, 2], until=0.43)
    assert (braking.doing, braking.clear_s) == ("braking", 0.0)
    assert _drive(DriverLoadTracker(), [1, 2], until=0.48).doing == "cornering"


def test_a_lap_through_the_pits_is_not_learned_from():
    assert _drive(DriverLoadTracker(), [1, 2], until=0.2, pit_lap=1).clear_s is None


def test_a_lap_joined_halfway_is_not_learned_from():
    tracker = DriverLoadTracker()
    tracker.observe({"Brake": 0.0, "Throttle": 1.0}, 0.0, lap=1, pct=0.5, on_pit_road=False)
    assert _drive(tracker, [2], start=1.0, until=0.2).clear_s is None


def test_no_pedal_channels_means_nobody_can_say():
    tracker = DriverLoadTracker()
    tracker.observe({"Speed": 50.0}, 0.0, lap=1, pct=0.5, on_pit_road=False)
    assert tracker.load() is None
