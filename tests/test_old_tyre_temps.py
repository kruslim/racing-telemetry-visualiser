"""Tyre temperatures the sim refreshed only in the pits are never treated as current.

In both real races replayed so far the carcass temperatures hold one value from the green
flag to the stop. The engineer read the zero trend as "temps flat, so they're holding", and
a spread left over from before the race raised a tyre alarm on lap 1. Offline, no model.
"""

from __future__ import annotations

import dataclasses

import pytest
from evals.synthetic_race import (
    ScenarioSpec,
    replay_scenario,
    scenario_catalog,
    scenario_frames,
    scenario_session_info,
)

from rtv.debrief.inputs import _tyre_row
from rtv.pitwall.agents.vehicle_engineer import VEHICLE_ENGINEER_PROMPT, vehicle_engineer_slice
from rtv.pitwall.questions import answer_lookup
from rtv.racestate import RaceStateEngine
from rtv.racestate.detectors import DetectorConfig, detect_tyre_condition
from rtv.racestate.models import EventType, TyreState
from rtv.racestate.strategy_math import tyre_trend

SPEC = ScenarioSpec(session_num=0, sessions=("Race",))
BEFORE = {"LF": 86.9, "RF": 106.7, "LR": 90.3, "RR": 103.9}  # Phillip Island, all race
AT_STOP = {"LF": 82.3, "RF": 81.0, "LR": 80.4, "RR": 81.2}


def _run(
    *,
    pit_reading: bool = False,
    laps: int | None = None,
    engine: RaceStateEngine | None = None,
) -> RaceStateEngine:
    """The scripted race with carcass temperatures frozen, or refreshed only at the stop."""
    spec = dataclasses.replace(SPEC, laps=laps, end_pct=0.5) if laps else SPEC
    engine = engine or RaceStateEngine(source="replay")
    catalog = scenario_catalog(spec)
    engine.bind_catalog(catalog)
    engine.set_session_info(scenario_session_info(spec))
    temps = BEFORE
    for frame in scenario_frames(spec):
        if pit_reading and frame.values["OnPitRoad"]:
            temps = AT_STOP
        frame.values.update({f"{c}tempCM": v for c, v in temps.items()})
        engine.on_frame(frame, catalog)
    return engine


@pytest.fixture(scope="module")
def frozen() -> RaceStateEngine:
    return _run(laps=3)


def test_a_reading_that_never_moves_is_marked_old(frozen):
    tyres = frozen.snapshot().tyres
    assert tyres.temps_live is False
    assert tyres.temps_read_lap is None
    assert "before this session" in tyres.temps_note
    assert tyres.temps == BEFORE  # still shown, with its date


def test_an_old_reading_has_no_trend_but_pressures_keep_theirs(frozen):
    tyres = frozen.snapshot().tyres
    assert tyres.temp_trend == {}
    assert tyres.temp_change_since_stint_start == tyres.temp_change_vs_previous_lap == {}
    assert tyres.pressure_trend and tyres.stint_laps == 2


def test_the_agents_get_the_note_and_no_figure_that_says_steady(frozen):
    state = frozen.snapshot()
    trend = tyre_trend(state)
    assert trend["temps_note"] == state.tyres.temps_note
    assert "temp_trend_c_per_lap" not in trend
    assert "temps" not in trend["axles"] and "pressures" in trend["axles"]
    assert "temp_change_c" not in trend["since_stint_start"]
    assert "temp_change_c" not in trend["vs_previous_lap"]
    assert "unavailable" not in trend  # the pressure trend is still there
    assert vehicle_engineer_slice(state)["tyres"]["temps_note"]
    assert "temps_note" in VEHICLE_ENGINEER_PROMPT


def test_an_old_spread_raises_no_tyre_alarm(frozen):
    fired = [e for e in frozen.bus.history() if e.event_type is EventType.TYRE_OUT_OF_BAND]
    assert not [e for e in fired if e.payload["measure"] == "tyre_axle_imbalance"]
    # The same spread, measured live, is a finding.
    live = detect_tyre_condition(TyreState(temps=BEFORE, temps_live=True))
    assert live["measure"] == "tyre_axle_imbalance"


def test_no_alarm_before_it_is_known_whether_the_reading_is_live():
    """The start line at Phillip Island came seconds after the grid."""
    engine = RaceStateEngine(source="replay", config=DetectorConfig(tyre_temp_hold_s=1e9))
    _run(laps=3, engine=engine)
    tyres = engine.snapshot().tyres
    assert tyres.temps_live is None and "Not yet known" in tyres.temps_note
    assert not [e for e in engine.bus.history() if e.event_type is EventType.TYRE_OUT_OF_BAND]


def test_without_pressures_there_is_simply_no_live_tyre_data(frozen):
    state = frozen.snapshot()
    state.tyres.pressures, state.tyres.pressure_trend = {}, {}
    assert tyre_trend(state)["unavailable"] == "No live tyre data, so no trend."


def test_a_reading_taken_at_the_stop_carries_its_lap():
    state = _run(pit_reading=True).snapshot()
    tyres = state.tyres
    assert tyres.temps == AT_STOP
    assert tyres.temps_live is False
    assert tyres.temps_read_lap == SPEC.pit_entry_lap
    assert f"in the pits on lap {SPEC.pit_entry_lap}" in tyres.temps_note


def test_the_instant_answer_says_the_reading_is_old(frozen):
    call = answer_lookup("tyre_temps", frozen.snapshot())
    assert call.spoken_text == (
        "Old reading, from before this session: fronts 87 and 107, rears 90 and 104."
    )
    state = frozen.snapshot()
    state.tyres.temps_read_lap = 13
    assert answer_lookup("tyre_temps", state).spoken_text.startswith(
        "Old reading, from the pits, lap 13: fronts"
    )


def test_a_moving_reading_is_live_and_keeps_its_trend():
    engine = RaceStateEngine(source="replay")
    spec = dataclasses.replace(SPEC, laps=3, end_pct=0.5)
    replay_scenario(engine, spec)
    tyres = engine.snapshot().tyres
    assert tyres.temps_live is True and tyres.temps_note is None
    assert tyres.temp_trend["LF"] == pytest.approx(2.0, abs=0.2)
    assert "temps" in tyre_trend(engine.snapshot())["axles"]


def test_the_debrief_table_carries_the_note(frozen):
    row = _tyre_row(3, frozen.snapshot().model_dump(mode="json"))
    assert row["temps_note"]
