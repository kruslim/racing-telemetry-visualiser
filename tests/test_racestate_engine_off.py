"""An engine that is simply switched off is not a stall (fully offline).

iRacing raises ``engine_stalled`` and the oil/fuel pressure warning bits whenever
the engine is not running: in the car before it is started, parked after the flag,
in the pit stall. Two real races (Spa, Phillip Island) aired "the engine's stalled"
for exactly that. A stall once the engine has run is still a critical call.

The bits do not switch cleanly either: as an engine dies the oil-pressure bit comes on
first and both flicker, so a stall must come out as one call that says "stalled".
"""

from __future__ import annotations

from collections.abc import Callable

from evals.synthetic_race import scenario_catalog, scenario_frames, scenario_session_info

from rtv.racestate import RaceStateEngine
from rtv.racestate import detectors as det
from rtv.racestate.engine_warnings import EngineWarningMonitor
from rtv.racestate.models import CarHealthState, EventType

#: EngineWarnings with the engine off: oil pressure (0x4) and engine stalled (0x8).
ENGINE_OFF = 0x0C
#: SessionState values (irsdk_SessionState).
GET_IN_CAR, WARMUP, RACING, CHECKERED, COOL_DOWN = 1, 2, 4, 5, 6
#: PlayerTrackSurface values (irsdk_TrkLoc).
NOT_IN_WORLD, IN_PIT_STALL, ON_TRACK = -1, 1, 3
OIL_PRESSURE, STALLED = 0x04, 0x08

Script = Callable[[float, dict], None]


def replay(script: Script) -> RaceStateEngine:
    """Replay the synthetic race with ``script(fraction_done, values)`` editing each frame."""
    catalog = scenario_catalog()
    frames = list(scenario_frames())
    engine = RaceStateEngine(source="replay")
    engine.bind_catalog(catalog, session_id="engine-off")
    engine.set_session_info(scenario_session_info())
    for i, frame in enumerate(frames):
        script(i / len(frames), frame.values)
        engine.on_frame(frame, catalog)
    return engine


def run(script: Script) -> list[dict]:
    """The car-health calls the scripted race raises."""
    return [
        e.payload
        for e in replay(script).bus.history()
        if e.event_type is EventType.CAR_HEALTH_WARNING
    ]


def engine_off(values: dict) -> None:
    values["EngineWarnings"] = ENGINE_OFF
    values["RPM"] = 300.0  # what iRacing reports for an engine that is off, never 0
    values["Speed"] = 0.0


def test_getting_in_the_car_before_start_up_is_not_a_stall():
    def script(t: float, v: dict) -> None:
        if t < 0.05:
            v["SessionState"] = GET_IN_CAR
            engine_off(v)
        elif t < 0.10:
            v["SessionState"] = WARMUP

    assert run(script) == []


def test_parked_after_the_flag_is_not_a_stall():
    def script(t: float, v: dict) -> None:
        if t > 0.95:
            v["SessionState"] = COOL_DOWN
            engine_off(v)

    assert run(script) == []


def test_switched_off_in_the_pit_stall_is_not_a_stall():
    def script(t: float, v: dict) -> None:
        if 0.50 < t < 0.55:
            v["PlayerTrackSurface"] = IN_PIT_STALL
            engine_off(v)

    assert run(script) == []


def test_a_stall_on_track_while_racing_is_still_called():
    def script(t: float, v: dict) -> None:
        if 0.50 < t < 0.55:
            v["SessionState"] = RACING
            v["PlayerTrackSurface"] = ON_TRACK
            engine_off(v)

    warnings = run(script)
    assert len(warnings) == 1
    assert warnings[0]["measure"] == "engine_warning"
    assert "engine_stalled" in warnings[0]["warnings"]
    assert warnings[0]["critical"] is True


def test_a_stall_on_the_grid_after_start_up_is_still_called():
    def script(t: float, v: dict) -> None:
        if t < 0.02:
            v["SessionState"] = GET_IN_CAR
            engine_off(v)
        elif t < 0.05:
            v["SessionState"] = WARMUP  # engine started: running normally
        elif t < 0.07:
            v["SessionState"] = WARMUP
            engine_off(v)  # ...then stalled on the grid

    warnings = run(script)
    assert len(warnings) == 1
    assert "engine_stalled" in warnings[0]["warnings"]


def test_a_stall_after_the_leaders_flag_but_before_ours_is_still_called():
    def script(t: float, v: dict) -> None:
        if 0.90 < t < 0.92:
            v["SessionState"] = CHECKERED
        elif 0.92 <= t < 0.94:
            v["SessionState"] = CHECKERED
            engine_off(v)

    assert len(run(script)) == 1


def test_getting_back_in_the_car_before_the_start_is_not_a_stall():
    def script(t: float, v: dict) -> None:
        if t < 0.10:
            v["SessionState"] = WARMUP
        if 0.03 < t < 0.05:
            v["PlayerTrackSurface"] = NOT_IN_WORLD  # out to the garage, then back in
            engine_off(v)
        elif 0.05 <= t < 0.08:
            engine_off(v)

    assert run(script) == []


def dying(values: dict, step: int) -> None:
    """An engine dying in gear: revs hunting, oil bit first, then both bits flickering."""
    values["RPM"] = (640.0, 450.0, 300.0, 300.0)[step % 4]
    stalled = step >= 8 and step % 4 == 2
    values["EngineWarnings"] = OIL_PRESSURE | (STALLED if stalled else 0)


def test_a_dying_engine_is_one_call_that_says_stalled():
    steps = iter(range(10_000))

    def script(t: float, v: dict) -> None:
        if 0.50 < t < 0.56:
            v["SessionState"] = RACING
            v["PlayerTrackSurface"] = ON_TRACK
            dying(v, next(steps))

    warnings = run(script)
    assert [w["warnings"] for w in warnings] == [["engine_stalled"]]


def test_a_rev_dip_in_a_spin_is_not_called():
    steps = iter(range(30))  # half a second at 60 Hz

    def script(t: float, v: dict) -> None:
        if t > 0.50 and (step := next(steps, None)) is not None:
            dying(v, step)

    assert run(script) == []


def test_oil_pressure_lost_with_the_engine_running_is_called_even_on_the_cool_down_lap():
    def script(t: float, v: dict) -> None:
        if t > 0.90:
            v["SessionState"] = COOL_DOWN
            v["EngineWarnings"] = OIL_PRESSURE
            v["RPM"] = 5000.0

    assert [w["warnings"] for w in run(script)] == [["oil_pressure_warning"]]


def test_a_stall_is_called_while_an_older_warning_is_still_on():
    def script(t: float, v: dict) -> None:
        if 0.50 < t < 0.56:
            v["PlayerTrackSurface"] = ON_TRACK
            v["EngineWarnings"] = 0x01  # water temperature
            if t > 0.52:
                engine_off(v)
                v["EngineWarnings"] = ENGINE_OFF | 0x01

    assert [w["warnings"] for w in run(script)] == [
        ["water_temp_warning"],
        ["water_temp_warning", "engine_stalled"],
    ]


def test_the_car_state_after_the_flag_shows_an_engine_off_and_no_warning():
    """The Car card and the engineer's tool read this state, not the event."""

    def script(t: float, v: dict) -> None:
        if t > 0.95:
            v["SessionState"] = COOL_DOWN
            engine_off(v)

    health = replay(script).snapshot().car_health
    assert health.engine_running is False
    assert health.engine_warnings == []


def test_engine_off_still_reports_the_other_warnings():
    monitor = EngineWarningMonitor(idle_rpm=1200.0)
    raw = ["water_temp_warning", "oil_pressure_warning", "engine_stalled"]
    for now in (0.0, 5.0):
        believed = monitor.observe(raw, rpm=300.0, now=now, off_is_normal=True)
    assert believed == ["water_temp_warning"]


def test_without_an_rpm_channel_the_stalled_bit_still_decides():
    monitor = EngineWarningMonitor()
    assert monitor.observe([], rpm=None, now=0.0) == []
    assert monitor.running is True
    raw = ["oil_pressure_warning", "engine_stalled"]
    monitor.observe(raw, rpm=None, now=1.0)
    assert monitor.observe(raw, rpm=None, now=2.5) == ["engine_stalled"]
    assert monitor.observe([], rpm=None, now=3.0) == []


def test_the_running_threshold_follows_the_cars_own_idle():
    slow_idle = EngineWarningMonitor(idle_rpm=700.0)
    slow_idle.observe([], rpm=700.0, now=0.0)
    assert slow_idle.running is True
    fast_idle = EngineWarningMonitor(idle_rpm=2000.0)
    fast_idle.observe([], rpm=700.0, now=0.0)
    assert fast_idle.running is False


def test_an_overheat_is_reported_with_the_engine_off():
    finding = det.detect_car_health(CarHealthState(oil_temp=140.0, engine_running=False))
    assert finding is not None
    assert finding["measure"] == "oil_temp"
