"""The Cockpit: what the big-text screen shows, and the window around it."""

from __future__ import annotations

import os

import pytest

from rtv.desktop.model import cockpit
from rtv.desktop.model.calls import Call

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

BOX = "Box this lap, fuel only, 17.4 litres. Rejoin traffic unknown, no gaps data."


def lap_row(n, time, pit=False) -> dict:
    return {"lap": n, "lap_time": time, "pit": pit, "green": True}


def driving(lap=10, **over) -> dict:
    """Spa's final run on ``lap``: one stop planned for lap 12, no other cars."""
    state = {
        "session_time": 1500.0,
        "stale": False,
        "capabilities": {"session": True},
        "session": {"time_remaining": 900.0, "laps_remaining": None},
        "flags": {"phase": "green"},
        "lifecycle": {"state": "green", "session_type": "race", "player_finished": None},
        "standings": {"cars": []},
        "player": {"lap": lap, "position": 5, "last_lap_time": 140.999, "incidents": 4},
        "fuel": {"laps_remaining": 4.182, "laps_to_finish": 8.0, "margin_laps": -3.818},
        "laps": [
            lap_row(0, None),
            lap_row(1, 145.867),
            lap_row(2, 143.967),
            lap_row(6, 140.617),
            lap_row(9, 141.0),
        ],
        "plan": {
            "stop_count": {"value": 1},
            "next_stop_lap": {"value": 12},
            "fuel_to_add_l": {"value": 17.297},
        },
    }
    for key, value in over.items():
        state[key] = {**state[key], **value} if isinstance(value, dict) else value
    return state


def box_call(status="late", air_time=1495.0) -> Call:
    entry = {"message_id": "m1", "agent": "strategist", "text": BOX, "status": status,
             "air_time": air_time}
    return Call(
        id="c1", seq=1, session_time=1490.0, lap=12, event_type="pit_window_closing",
        event_key=None, severity=None, title="", detail="", radio=[entry],
    )  # fmt: skip


def cars(ahead=1.8, behind=0.7) -> dict:
    """The player between two cars."""
    me = {"is_player": True, "gap_ahead": ahead, "gap_behind": behind}
    return {"cars": [{"is_player": False}, me, {"is_player": False}]}


def facts(view) -> list[tuple]:
    return [(f["label"], f["value"]) for f in view["facts"]]


# --- nothing to do --------------------------------------------------------------------


def test_nothing_to_do_shows_the_last_lap_as_in_the_mockup():
    view = cockpit.view(driving())
    assert (view["tone"], view["head"], view["sub"]) == ("plain", "2:21.0", "0.4 off your best")
    assert facts(view) == [("Fuel left", "4.2 laps"), ("Stop in", "2 laps"), ("Position", "P5")]
    assert not any(f["problem"] for f in view["facts"])


def test_the_last_lap_does_not_wait_for_iracing_nor_show_the_lap_before():
    # Over the line iRacing still reports the lap before for about two seconds.
    state = driving(player={"last_lap_time": 143.4})
    assert cockpit.last_lap(state)[0] == 141.0


def test_what_a_lap_is_compared_with():
    def after(*rows, own=None):
        return cockpit.last_lap({"laps": list(rows), "player": {"last_lap_time": own}})

    assert after(lap_row(1, 145.9)) is None  # timed from the line: not the real lap 1
    assert after(lap_row(1, 145.9), own=149.2) == (149.2, "Your first lap")
    first = lap_row(2, 143.9)
    assert after(lap_row(1, 140.0), first)[1] == "Your first lap at full speed"
    assert after(first, lap_row(3, 141.7))[1] == "Your best lap"
    assert after(first, lap_row(3, 143.92))[1] == "Level with your best"
    assert after(first, lap_row(3, 146.3, pit=True))[1] == "With the pit stop"
    # A lap through the pits is no best to compare with, however short it was.
    assert after(first, lap_row(3, 100.0, pit=True), lap_row(4, 144.9))[1] == "1.0 off your best"


def test_short_time_carries():
    assert cockpit.short_time(140.96) == "2:21.0"
    assert cockpit.short_time(119.97) == "2:00.0"
    assert cockpit.short_time(59.4) == "59.4"


def test_after_the_stop_the_laps_to_go_take_its_place():
    plan = {"stop_count": {"value": 0}, "next_stop_lap": None}
    view = cockpit.view(driving(plan=plan, fuel={"laps_to_finish": 3.99, "margin_laps": 1.3}))
    assert facts(view)[1] == ("To go", "4 laps")
    timed = driving(plan=plan, fuel={"laps_to_finish": None})
    assert facts(cockpit.view(timed))[1] == ("To go", "15:00")


def test_too_little_fuel_and_no_stop_planned_is_a_problem():
    view = cockpit.view(driving(plan={"stop_count": {"value": 0}, "next_stop_lap": None}))
    assert view["facts"][0]["problem"]


# --- other cars -----------------------------------------------------------------------


def test_a_recording_without_other_cars_leaves_them_out():
    assert cockpit.cars(driving()) == []
    unknown = {"cars": [{"is_player": False}, {"is_player": True}]}
    assert cockpit.cars(driving(standings=unknown)) == []  # cars, but no gaps


def test_gaps_when_the_session_has_them():
    view = cockpit.view(driving(standings=cars()))
    assert facts(view) == [("Car ahead", "1.8 s"), ("Car behind", "0.7 s"), ("Stop in", "2 laps")]
    assert [f["problem"] for f in view["facts"]] == [False, True, False]


def test_the_leader_has_nobody_ahead():
    order = cars(ahead=None, behind=12.34)
    order["cars"].pop(0)
    assert facts({"facts": cockpit.cars(driving(standings=order))}) == [
        ("Car ahead", "None"), ("Car behind", "12 s"),
    ]  # fmt: skip


def test_no_gaps_outside_a_race():
    practice = driving(standings=cars(), lifecycle={"session_type": "practice"})
    assert cockpit.cars(practice) == []


# --- something to do ------------------------------------------------------------------


def test_the_stop_call_as_in_the_mockup():
    fuel = {"laps_remaining": 2.113, "laps_to_finish": 5.99}
    state = driving(12, fuel=fuel, player={"position": 4}, standings=cars())
    view = cockpit.view(state, [box_call(air_time=1400.0)])
    assert (view["tone"], view["head"], view["sub"]) == (
        "act", "Box this lap", "Fuel only, 17.4 litres",
    )  # fmt: skip
    assert view["line"] == "Rejoin traffic unknown, no gaps data"
    assert facts(view) == [("Fuel left", "2.1 laps"), ("To go", "6 laps"), ("Position", "P4")]


def test_the_radio_state_shows_while_it_matters():
    state = driving(12)
    assert cockpit.view(state, [box_call()])["line"] == "On the radio now"
    held = box_call("held", None)
    assert cockpit.view(state, [held])["line"] == "Radio is waiting for the straight"
    state["flags"] = {"phase": "yellow"}
    assert cockpit.view(state, [box_call()])["line"] == "Also: Box this lap"


# --- before, after and without data ---------------------------------------------------


def test_the_other_states():
    assert cockpit.view(None)["head"] == "No race yet"
    assert cockpit.view(driving(0, laps=[]))["head"] == "Not started"
    first = cockpit.view(driving(1, laps=[lap_row(0, None)]))
    assert (first["head"], first["sub"]) == ("Lap 1", "No lap time yet")
    over = cockpit.view(driving(18, lifecycle={"player_finished": True}))
    assert over["head"] == "Finished P5"
    assert facts(over) == [("Best lap", "2:20.6"), ("Incident points", "4")]


def test_lost_data_is_never_shown_as_current():
    view = cockpit.view(driving(12, stale=True), [box_call()])
    assert (view["tone"], view["head"]) == ("old", "No signal")


# --- the screen and its window --------------------------------------------------------


@pytest.fixture(scope="module")
def qapp():
    pytest.importorskip("PySide6")
    from PySide6.QtWidgets import QApplication

    from rtv.desktop.theme.look import load_fonts

    app = QApplication.instance() or QApplication([])
    load_fonts()
    return app


@pytest.fixture()
def window(qapp):
    from rtv.desktop.client.api import Api
    from rtv.desktop.views.hub import Hub
    from rtv.desktop.views.main_window import MainWindow

    hub = Hub(Api("http://127.0.0.1:9"), speak=False)
    window = MainWindow(hub, embedded=True, reduced_motion=True)
    yield window
    window.close()


def test_the_screen_follows_the_race_and_turns_blue_for_a_call(window):
    from rtv.desktop.theme.palette import DAY, NIGHT

    window.resize(1280, 780)
    window.show()
    window.show_screen("cockpit")
    screen = window.cockpit
    window.hub.state = driving()
    window.hub.state_changed.emit()
    assert screen.view["head"] == "2:21.0"
    assert "Fuel left 4.2 laps" in screen.accessibleDescription()
    assert screen.grab().toImage().pixelColor(5, 5).name().upper() == NIGHT.bg
    window.hub.state = driving(12)
    window.hub.state_changed.emit()
    assert screen.view["head"] == "Box this lap"
    assert screen.grab().toImage().pixelColor(5, 5).name().upper() == DAY.act


def test_long_text_shrinks_to_the_width(qapp):
    from PySide6.QtGui import QFontMetricsF

    from rtv.desktop.views.cockpit_view import SIZE_HEAD, _fit

    for text in ("Box this lap", "Cars both sides", "In the pit lane", "Penalty warning"):
        font = _fit(text, SIZE_HEAD, 700, 1152, narrow=True)
        assert QFontMetricsF(font).horizontalAdvance(text) <= 1152
        assert font.pixelSize() > 130  # still readable from the seat


def test_full_screen_hides_the_header_and_gives_it_back(window):
    window.show()
    assert not window.full_button.isVisible()  # only on the Cockpit
    window.toggle_full()  # F11 goes to the Cockpit from any screen
    assert window.full and window.isFullScreen()
    assert window.pages.currentWidget() is window.cockpit
    window.set_full(False)
    assert window.bar.isVisible() and window.full_button.isVisible()
    window.toggle_full()
    window.show_screen("race")
    assert not window.full and not window.full_button.isVisible()
