"""The one thing to do now, shared by the Race screen and the Cockpit."""

from __future__ import annotations

import pytest

from rtv.desktop.model import now
from rtv.desktop.model.calls import Call


def race_state(lap=10, stop_lap=12, **over) -> dict:
    """A race on ``lap`` of Spa's shape: one stop planned, flags green."""
    state = {
        "session_time": 1500.0,
        "stale": False,
        "flags": {"phase": "green", "since_session_time": 600.0},
        "lifecycle": {"state": "green", "session_type": "race", "player_finished": None},
        "player": {"lap": lap, "position": 5, "on_pit_road": False},
        "fuel": {"laps_remaining": 4.2, "laps_to_finish": 8.0, "margin_laps": -3.8},
        "car_health": {"engine_warnings": []},
        "race_control": {"penalty": []},
        "plan": {
            "stop_count": {"value": 1},
            "next_stop_lap": {"value": stop_lap},
            "fuel_to_add_l": {"value": 17.297},
        },
    }
    for key, value in over.items():
        state[key] = {**state[key], **value} if isinstance(value, dict) else value
    return state


def call(event_type="pit_window_closing", text="", *, lap=12, t=1490.0, status="late", **payload):
    radio = []
    if text:
        radio = [{"message_id": "m1", "agent": "strategist", "text": text, "status": status}]
    return Call(
        id="c1", seq=1, session_time=t, lap=lap, event_type=event_type, event_key=event_type,
        severity=None, title="", detail="", payload=payload, radio=radio,
    )  # fmt: skip


BOX = "Box this lap, fuel only, 17.4 litres. Rejoin traffic unknown, no gaps data."


def test_nothing_to_do_until_the_stop_lap():
    assert now.instruction(race_state(lap=11)) is None
    assert now.laps_to_stop(race_state(lap=10)) == 2


def test_a_stop_is_due_from_the_plan_with_the_agents_off():
    item = now.instruction(race_state(lap=12))
    assert (item["kind"], item["head"], item["sub"]) == (
        "stop", "Box this lap", "Take 17.3 litres of fuel",
    )  # fmt: skip
    assert item["call_id"] is None
    assert now.instruction(race_state(lap=13))["head"] == "Box this lap"  # overdue


def test_an_agents_words_alone_do_not_make_a_stop_due():
    assert now.instruction(race_state(lap=11), [call(text=BOX, lap=11)]) is None


def test_the_call_lends_its_words_and_its_warning():
    item = now.instruction(race_state(lap=12), [call(text=BOX)])
    assert item["sub"] == "Fuel only, 17.4 litres"
    assert item["note"] == "Rejoin traffic unknown, no gaps data"
    assert (item["call_id"], item["message_id"]) == ("c1", "m1")


@pytest.mark.parametrize("status", ["dropped", "superseded", "withheld"])
def test_a_call_that_was_not_said_lends_nothing(status):
    item = now.instruction(race_state(lap=12), [call(text=BOX, status=status)])
    assert item["sub"] == "Take 17.3 litres of fuel"


def test_stop_words():
    assert now.stop_words("Box this lap, box this lap. Fuel only, 17.4 litres.") == (
        "Fuel only, 17.4 litres", "",
    )  # fmt: skip
    assert now.stop_words("Plan stands: one stop, lap 12.") == ("", "")
    assert now.stop_words("Box on lap 13, 17 litres.") == ("", "")
    assert now.stop_words("Box, box, box this lap. Fuel only.") == ("Fuel only", "")
    assert now.stop_words("Box this lap.") == ("", "")


def test_an_empty_tank_does_not_wait_for_the_planned_lap():
    state = race_state(lap=11, fuel={"laps_remaining": 0.8})
    assert now.instruction(state)["head"] == "Box this lap"


def test_in_the_pit_lane_until_the_fuel_is_in():
    state = race_state(lap=13, player={"lap": 13, "on_pit_road": True})
    item = now.instruction(state, [call(text=BOX)])
    assert (item["head"], item["sub"]) == ("In the pit lane", "Fuel only, 17.4 litres")
    state["fuel"]["margin_laps"] = 1.3
    assert now.instruction(state)["sub"] == "Enough fuel to finish"


@pytest.mark.parametrize("phase", ["yellow", "red"])
def test_a_flag_comes_before_the_stop_and_the_stop_is_not_lost(phase):
    item = now.instruction(race_state(lap=12, flags={"phase": phase}))
    assert item["kind"] == "safety" and item["head"] == f"{phase.capitalize()} flag"
    assert item["also"] == "Box this lap"


def test_a_car_alongside_comes_first_and_ends():
    state = race_state(lap=5, flags={"phase": "yellow"})
    beside = call("car_alongside", t=1499.0, side="car_left")
    item = now.instruction(state, [beside])
    assert (item["head"], item["also"]) == ("Car left", "Yellow flag")
    clear = call("car_alongside", t=1499.5, side="clear")
    assert now.instruction(state, [beside, clear])["head"] == "Yellow flag"
    assert now.instruction(state, [beside], now=1530.0)["head"] == "Yellow flag"


def test_penalty_and_engine():
    state = race_state(race_control={"penalty": ["furled", "black"]})
    assert now.instruction(state)["head"] == "Black flag"
    state = race_state(car_health={"engine_warnings": ["engine_stalled"]})
    assert now.instruction(state)["head"] == "Engine stopped"
    # A limiter light is not a fault, and before the start an engine may be off.
    state = race_state(car_health={"engine_warnings": ["pit_speed_limiter"]})
    assert now.instruction(state) is None
    state = race_state(lap=0, car_health={"engine_warnings": ["engine_stalled"]})
    assert now.instruction(state) is None


def test_nothing_without_current_data_or_after_the_race():
    assert now.instruction(None) is None
    assert now.instruction({}) is None
    assert now.instruction(race_state(lap=12, stale=True)) is None
    assert now.instruction(race_state(lap=12, lifecycle={"player_finished": True})) is None
