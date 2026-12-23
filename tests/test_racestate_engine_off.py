"""An engine that is simply switched off is not a stall (fully offline).

iRacing raises ``engine_stalled`` and the oil/fuel pressure warning bits whenever
the engine is not running: in the car before it is started, parked after the flag,
in the pit stall. Two real races (Spa, Phillip Island) aired "the engine's stalled"
for exactly that. A stall once the engine has run is still a critical call.
"""

from __future__ import annotations

from collections.abc import Callable

from evals.synthetic_race import scenario_catalog, scenario_frames, scenario_session_info

from rtv.racestate import RaceStateEngine
from rtv.racestate import detectors as det
from rtv.racestate.models import CarHealthState, EventType

#: EngineWarnings with the engine off: oil pressure (0x4) and engine stalled (0x8).
ENGINE_OFF = 0x0C
#: SessionState values (irsdk_SessionState).
GET_IN_CAR, WARMUP, RACING, CHECKERED, COOL_DOWN = 1, 2, 4, 5, 6
#: PlayerTrackSurface values (irsdk_TrkLoc).
IN_PIT_STALL, ON_TRACK = 1, 3

Script = Callable[[float, dict], None]


def run(script: Script) -> list[dict]:
    """Replay the synthetic race with ``script(fraction_done, values)`` editing each frame."""
    catalog = scenario_catalog()
    frames = list(scenario_frames())
    engine = RaceStateEngine(source="replay")
    engine.bind_catalog(catalog, session_id="engine-off")
    engine.set_session_info(scenario_session_info())
    for i, frame in enumerate(frames):
        script(i / len(frames), frame.values)
        engine.on_frame(frame, catalog)
    return [
        e.payload
        for e in engine.bus.history()
        if e.event_type is EventType.CAR_HEALTH_WARNING
    ]


def engine_off(values: dict) -> None:
    values["EngineWarnings"] = ENGINE_OFF
    values["RPM"] = 0.0
    values["Speed"] = 0.0


def test_getting_in_the_car_before_start_up_is_not_a_stall():
    def script(t: float, v: dict) -> None:
        if t < 0.05:
            v["SessionState"] = GET_IN_CAR
            engine_off(v)
            v["RPM"] = 300.0  # the starter cranking, as in the Phillip Island race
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


def test_engine_off_hides_only_the_bits_a_stopped_engine_raises():
    health = CarHealthState(
        oil_temp=90.0,
        engine_warnings=["engine_stalled", "oil_pressure_warning", "water_temp_warning"],
    )
    finding = det.detect_car_health(health, engine_off_expected=True)
    assert finding is not None
    assert finding["warnings"] == ["water_temp_warning"]


def test_engine_off_still_reports_an_overheat():
    health = CarHealthState(oil_temp=140.0, engine_warnings=["engine_stalled"])
    finding = det.detect_car_health(health, engine_off_expected=True)
    assert finding is not None
    assert finding["measure"] == "oil_temp"
