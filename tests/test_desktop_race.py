"""The Race screen: what matters right now, from the real final Spa run.

The state snapshot (``fixtures/race/spa-final-state-lap12.json``) is the race-state
engine's frame at 27:34 of that run, lap 12, the lap the plan says to box; the calls
come from the same run's journal excerpt (``fixtures/journals/spa-final-calls.jsonl``).
"""

from __future__ import annotations

import copy
import json
import os
from pathlib import Path

import pytest

from rtv.desktop.model import calls as cm
from rtv.desktop.model import race

FIXTURES = Path(__file__).parent / "fixtures"
STATE = FIXTURES / "race" / "spa-final-state-lap12.json"
JOURNAL = FIXTURES / "journals" / "spa-final-calls.jsonl"
NOW = 1654.4


@pytest.fixture(scope="module")
def state() -> dict:
    return json.loads(STATE.read_text("utf-8"))


@pytest.fixture(scope="module")
def records() -> list[dict]:
    return [json.loads(line) for line in JOURNAL.read_text("utf-8").splitlines() if line]


@pytest.fixture(scope="module")
def calls(records) -> list[cm.Call]:
    return cm.build(records, up_to=NOW)


@pytest.fixture(scope="module")
def events(records) -> list[dict]:
    out = [
        r["data"] for r in records if r["kind"] == "race_event" and (r["session_time"] or 0) <= NOW
    ]
    return list(reversed(out))  # the hub keeps them newest first


def test_the_header_reads_like_the_board(state):
    view = race.header(state)
    assert (view["lap"], view["position"]) == ("12", "P4")
    assert view["remaining_label"] == "TIME LEFT"
    assert view["remaining"] == "13:43"
    assert view["remaining_note"] == "≈ 6 laps"
    assert (view["last"], view["last_delta"]) == ("2:21.030", "+0.41")
    assert (view["best"], view["best_note"]) == ("2:20.618", "lap 6")
    assert (view["flag"], view["flag_tone"]) == ("GREEN FLAG", "good")


def test_box_this_lap_comes_from_the_plan_with_its_numbers(state, calls):
    action = race.next_action(state, calls, NOW)
    assert action["headline"] == "Box this lap"
    assert action["tone"] == "bad"
    assert action["source"] == "from the race plan (rule-based, v8 since lap 11)"
    assert action["detail"] == (
        "Add 17.3 L. You have 8.2 L, enough for 2.1 laps, and about 6 to the flag."
    )
    assert action["confirming"] == (
        "Strategist has a call on pit window closing queued for the radio"
    )


def test_the_plan_counts_down_to_the_stop(state):
    early = copy.deepcopy(state)
    early["player"]["lap"] = 9
    assert race.next_action(early)["headline"] == "Box on lap 12"
    assert race.next_action(early)["detail"].startswith("3 laps from now. Add 17.3 L.")
    early["player"]["lap"] = 11
    assert race.next_action(early)["headline"] == "Box next lap"


def test_after_the_stop_the_plan_says_race_to_the_flag(state):
    after = copy.deepcopy(state)
    after["plan"]["stop_count"]["value"] = 0
    after["fuel"]["margin_laps"] = 1.3
    action = race.next_action(after)
    assert action["headline"] == "No stop: race to the flag"
    assert action["detail"] == "Fuel to the flag with 1.3 laps in hand. Pace target 2:20.797."


def test_flags_penalties_and_the_pit_lane_beat_the_plan(state):
    s = copy.deepcopy(state)
    s["flags"]["phase"] = "yellow"
    assert race.next_action(s)["headline"] == "Yellow flag"
    s["player"]["on_pit_road"] = True
    assert race.next_action(s)["headline"] == "In the pit lane"
    s["race_control"]["penalty"] = ["black"]
    s["race_control"]["serve_in_pit"] = True
    assert race.next_action(s)["detail"] == "Black flag showing: serve it in the pit lane."
    s["lifecycle"]["state"] = "checkered"
    assert race.next_action(s)["headline"] == "Race over"


def test_no_telemetry_and_no_plan_say_why(state):
    assert race.next_action(None)["headline"] == "Waiting for telemetry"
    s = copy.deepcopy(state)
    del s["plan"]
    assert race.next_action(s)["headline"] == "No plan yet"


def test_the_three_cards(state):
    fuel = race.fuel_card(state)
    assert (fuel["status"], fuel["tone"], fuel["value"]) == ("Stop needed", "bad", "−3.9 laps")
    assert fuel["detail"] == "Short to the flag without a stop. 3.98 L a lap."
    tyres = race.tyre_card(state)
    assert (tyres["status"], tyres["value"]) == ("Even", "55 °C · 186 kPa")
    assert tyres["detail"] == (
        "All four within 1 °C. 9 laps on this set. Pressures rising 1.9 kPa a lap."
    )
    car = race.car_card(state)
    assert (car["status"], car["value"], car["detail"]) == (
        "Healthy",
        "No warnings",
        "Oil 94 °C, water 90 °C.",
    )
    broken = copy.deepcopy(state)
    broken["car_health"]["engine_warnings"] = ["oil_pressure_warning"]
    assert race.car_card(broken)["value"] == "Oil pressure warning"


def test_missing_data_reads_na_with_a_reason(state):
    s = copy.deepcopy(state)
    s["capabilities"]["fuel"] = False
    s["capabilities"]["tyres"] = False
    assert race.fuel_card(s)["value"] == "n/a"
    assert race.tyre_card(s)["detail"] == "No tyre data in this session."


def test_watch_names_the_corner_and_what_the_coach_said(state, events, calls):
    items = race.watch(state, events, calls)
    first = items[0]
    assert first["title"] == "Speaker's Corner: 3 offs and 1 incident this race"
    assert first["detail"].startswith("Coach and engineer have called it ")
    assert "Speaker's Corner" in first["detail"]
    limits = next(i for i in items if i["title"].startswith("Track limits"))
    assert limits["title"] == "Track limits: 1 off in the last 3 laps"
    assert limits["detail"] == "Race control warns at 3. Incidents so far: 1x."


def _repeat(issue: str, occurrences: int) -> dict:
    place = {"label": "T2", "name": "Honda corner", "lap_dist_pct": 0.42, "provisional": False}
    return {
        "event_type": "recurring_issue",
        "payload": {
            "issue": issue,
            "occurrences": occurrences,
            "window_laps": 5,
            "place": place,
        },
    }


def test_watch_shows_a_repeated_lockup_without_any_offs():
    """Phillip Island: T2 locked up every lap and the card still said nothing to watch."""
    events = [_repeat("lockup", 3), _repeat("wheelspin", 3), _repeat("lockup", 5)]
    items = race.watch(None, events)
    assert items == [
        {
            "title": "Honda corner: lockups 5x in 5 laps, wheelspin 3x in 5 laps",
            "detail": "No radio call about it yet.",
            "tone": "warn",
        }
    ]


def _single(issue: str, lap: int, label: str = "T2", name: str = "Honda corner") -> dict:
    place = {"label": label, "name": name, "provisional": False}
    return {"event_type": issue, "lap": lap, "payload": {"place": place}}


def _pattern(issue: str, laps: list[int]) -> dict:
    event = _repeat(issue, len(laps))
    event["payload"] |= {"laps": laps, "last_lap": laps[-1]}
    return event


def test_watch_counts_a_repeat_up_to_now_whichever_way_the_events_run():
    """Phillip Island: the feed is newest first and the card kept the oldest count, 3x."""
    events = [_pattern("lockup", [2, 3, 4]), _pattern("lockup", [4, 5, 6, 7]),
              _single("lockup", 8), _single("lockup", 9)]  # fmt: skip
    state = {"player": {"lap": 10}}
    for order in (events, events[::-1]):
        (item,) = race.watch(state, order)
        assert item["title"] == "Honda corner: lockups on 4 of the last 5 laps"


def test_a_cured_habit_leaves_the_watch_list():
    events = [_pattern("wheelspin", [2, 3, 4]), _single("wheelspin", 8)]
    assert race.watch({"player": {"lap": 5}}, events)
    assert race.watch({"player": {"lap": 10}}, events) == []


def test_an_answer_that_names_the_corner_is_not_a_call_about_it():
    from rtv.desktop.model import calls as cm

    def call(event_type: str, text: str) -> cm.Call:
        out = cm.Call(id=event_type, seq=1, session_time=None, lap=6, event_type=event_type,
                      event_key=None, severity=None, title="", detail="", payload={})  # fmt: skip
        out.radio.append({"agent": "coach", "status": "on_time", "text": text})
        return out

    tip = call("stint_lap_milestone", "Honda corner: brake earlier.")
    answer = call("driver_question", "Most time at Honda corner.")
    (item,) = race.watch(None, [_repeat("lockup", 3)], [tip, answer])
    assert item["detail"] == 'Coach has called it once, last: "Honda corner: brake earlier."'


def test_a_repeated_off_is_counted_from_the_offs_not_twice():
    assert race.watch(None, [_repeat("offtrack", 3)]) == []


def test_the_pitwall_column(state, calls):
    chips = {c["agent"]: c["state"] for c in race.agent_chips(calls, {"available": True}, NOW)}
    assert chips["strategist"] == "working" and chips["coach"] == "idle"
    off = race.agent_chips([], {"available": False}, NOW)
    assert {c["state"] for c in off} == {"off"}
    assert race.agents_off_note({"available": False, "reason": "no key."}) == (
        "Agents off: no key. Instant calls and the plan still run."
    )
    busy = race.working(calls, NOW)
    assert any(w["because"] == "Because: pit window closing, lap 12" for w in busy)
    aired = race.on_air(calls)
    assert aired[0]["name"] == "Coach"
    assert aired[0]["timing"] == "39 s late"
    assert aired[0]["because"] == "off track at Speaker's Corner"
    instant = next(a for a in aired if a["timing"] == "instant")
    assert instant["name"] == "Spotter"
    assert race.field_note(state).startswith("No field data in this recording")


# ---- the screen, offscreen ---------------------------------------------------------


@pytest.fixture(scope="module")
def qapp():
    pytest.importorskip("PySide6.QtWidgets")
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication

    from rtv.desktop.theme.qss import stylesheet

    app = QApplication.instance() or QApplication([])
    app.setStyleSheet(stylesheet())
    yield app
    import gc

    from PySide6.QtCore import QCoreApplication, QEvent

    for widget in app.topLevelWidgets():
        widget.deleteLater()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    gc.collect()


def test_the_race_screen_paints_the_board(qapp, state, records, events):
    from PySide6.QtWidgets import QLabel

    from rtv.desktop.client.api import Api
    from rtv.desktop.views.hub import Hub
    from rtv.desktop.views.live_view import LiveView

    hub = Hub(Api("http://127.0.0.1:9"), speak=False)
    hub.state = state
    hub.events = events
    hub._calls = cm.build(records, up_to=NOW)
    hub.status = {"available": True, "agents": []}
    view = LiveView(hub, reduced_motion=True)
    opened = []
    view.call_opened.connect(opened.append)
    view.resize(1440, 900)
    view._render()
    shown = [w.text() for w in view.findChildren(QLabel)]
    assert "Box this lap" in shown
    assert "P4" in shown and "2:20.618" in shown
    assert "Stop needed" in shown
    assert "Speaker's Corner: 3 offs and 1 incident this race" in shown
    assert "● Strategist working" in shown
    assert any(s.startswith("Speaker's Corner again") for s in shown)
    # the engineering panels are not on the Race screen
    assert view.flow_panel.isHidden() or not view.flow_panel.isVisibleTo(view)
    view.radio.call_clicked.emit(hub._calls[-1].id)
    assert opened and opened[0].id == hub._calls[-1].id
    view.grab()
    view.close()


def test_in_the_window_the_engineering_panels_go_to_diagnostics(qapp):
    from rtv.desktop.client.api import Api
    from rtv.desktop.views.hub import Hub
    from rtv.desktop.views.main_window import MainWindow

    hub = Hub(Api("http://127.0.0.1:9"), speak=False)
    window = MainWindow(hub, embedded=True, reduced_motion=True)
    try:
        assert window.live.attach_diagnostics()
        for key in ("race-feed", "race-agents", "race-plan", "race-events"):
            assert key in window.diagnostics.sections
        assert window.live.flow_panel.window() is window
    finally:
        window.close()


def test_an_unnamed_corner_is_placed_by_its_named_neighbour():
    """Phillip Island's T4 is officially Turn 9, and the real Turn 4 is Honda corner."""
    from rtv.desktop.model import calls as cm
    from rtv.desktop.model import debrief, review
    from rtv.desktop.model.view_model import place_title

    place = {"label": "T4", "name": None, "near": "before MG Corner", "lap_dist_pct": 0.7}
    call = cm.Call(
        id="c1", seq=1, session_time=None, lap=6, event_type="recurring_issue",
        event_key=None, severity=None, title="", detail="", payload={"place": place},
    )
    assert race._because(call)[0].endswith("at the corner before MG Corner, lap 6")
    assert place_title({"place": place}) == "the corner before MG Corner"
    assert review.corner_title(place) == "Before MG Corner"
    assert debrief.corner_rows({"corners": [place]})[0]["title"] == "Before MG Corner"
    # A written debrief's corner link is titled the same way; the label stays the key.
    doc = {
        "references": {"laps": [3], "corners": {"T2": "Honda corner"}},
        "inputs": {"findings": {"corners": [place]}},
        "sections": [{"name": "time_lost", "status": "ok", "items": [
            {"text": "Slow here.", "corner": "T4", "laps": [3]},
            {"text": "And here.", "corner": "T2", "laps": []},
        ]}],
    }
    links = [r for i in debrief.section_rows(doc)[0]["items"] for r in i["refs"]]
    assert [(r["corner"], r["text"]) for r in links if r["kind"] == "corner"] == [
        ("T4", "Before MG Corner"), ("T2", "Honda corner"),
    ]


def test_a_call_reason_names_the_corner_not_its_label():
    """Phillip Island re-run: the trigger said "recurring issue at T2", the radio Honda."""
    from rtv.desktop.model import calls as cm

    payload = {"issue": "lockup", "occurrences": 5,
               "place": {"label": "T2", "name": "Honda corner", "lap_dist_pct": 0.2}}
    call = cm.Call(
        id="c1", seq=1, session_time=None, lap=6, event_type="recurring_issue",
        event_key=None, severity=None, title="", detail="", payload=payload,
    )
    long, short = race._because(call)
    assert "Honda corner" in long and "T2" not in long and "T2" not in short
