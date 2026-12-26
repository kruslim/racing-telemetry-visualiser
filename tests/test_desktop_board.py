"""The Race board: one instruction, its radio status, the facts beside it (offline).

The race is the recorded Spa run: its calls, its race sheet and the state on lap 12. States
that run does not have (other cars, a held call) are made up here, for tests only.
"""

from __future__ import annotations

import copy
import json
from pathlib import Path

import pytest

from rtv.desktop.model import board as bm
from rtv.desktop.model import calls as cm
from rtv.desktop.model import sheet as sm

FIXTURES = Path(__file__).parent / "fixtures"


@pytest.fixture(scope="module")
def records():
    path = FIXTURES / "journals/spa-final-calls.jsonl"
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line]


@pytest.fixture(scope="module")
def data():
    return json.loads((FIXTURES / "journals/spa-final-sheet.json").read_text(encoding="utf-8"))


@pytest.fixture()
def state():
    raw = json.loads((FIXTURES / "race/spa-final-state-lap12.json").read_text(encoding="utf-8"))
    return copy.deepcopy(raw.get("data", raw))


def _board(data, state, calls, **kw):
    return bm.board(data, state, calls, sm.build(data, calls, 12), **kw)


def test_box_this_lap_with_the_fuel_and_how_late_it_was_said(data, records, state):
    lap12 = next(r["start_s"] for r in data["laps"] if r["lap"] == 12)
    state["session_time"] = lap12 + 60
    calls = cm.build(records, up_to=lap12 + 60)
    view = _board(data, state, calls)
    assert (view["kind"], view["head"], view["act"]) == ("stop", "Box this lap", True)
    assert "17.4 litres" in view["sub"] and "6 to go" in view["sub"]
    assert view["air"].startswith("Strategist, said late, 41 seconds into the lap")
    assert next(c for c in calls if c.id == view["call_id"]).event_type == "pit_window_closing"


def test_before_any_session_it_offers_to_start_one(data):
    view = bm.board(None, None)
    assert view["kind"] == "empty" and not view["act"]


@pytest.mark.parametrize(
    ("status", "reason", "words"),
    [
        ("held", "braking", "Coach, waiting for the straight. You are braking."),
        ("held", "straight", "Coach, waiting for the straight. This one is too short."),
        ("queued", None, "Coach, next on the radio"),
        ("withheld", None, "Coach: the words failed the fact check, so they were not said"),
    ],
)
def test_where_the_words_of_a_call_are(data, records, status, reason, words):
    call = next(c for c in cm.build(records) if c.event_type == "offtrack" and c.radio)
    entry = {**call.radio[0], "status": status, "held_reason": reason}
    assert bm.radio_line(call, entry) == words


def test_the_words_being_spoken_are_on_the_radio_now(records):
    call = next(c for c in cm.build(records) if c.event_type == "offtrack" and c.radio)
    entry = call.radio[0]
    assert bm.radio_line(call, entry, speaking_id=entry["message_id"]) == "On the radio now"
    assert bm.radio_line(call, entry, now=entry["air_time"] + 1) == "On the radio now"
    assert "said" in bm.radio_line(call, entry, now=entry["air_time"] + 100)


@pytest.mark.parametrize(
    ("text", "asks"),
    [
        ("Brake a touch earlier into there.", "brake earlier"),
        ("Don't brake earlier, carry the speed.", "carry more speed"),
        ("No need to brake earlier.", ""),
        ("Get to full throttle sooner, then brake earlier.", "throttle sooner"),
        ("Tyres are fine.", ""),
    ],
)
def test_the_headline_only_repeats_what_the_call_asks_for(text, asks):
    assert bm.cue(text) == asks


def test_a_driving_call_stands_until_the_corner_has_been_driven_again(data, records, state):
    call = next(c for c in cm.build(records) if c.event_type == "offtrack" and c.lap == 11)
    lap = {r["lap"]: r["start_s"] for r in data["laps"]}
    calls = cm.build(records, up_to=lap[12] - 1)
    state["player"].update(lap=11, lap_dist_pct=0.95)
    view = bm.driving(data, state, calls, sm.build(data, calls, 11))
    assert view["head"] == "Speaker's Corner: brake earlier"
    assert view["sub"] == "You ran wide there this lap. Fourth time off there."
    assert view["call_id"] == call.id
    state["player"].update(lap=12, lap_dist_pct=0.95)  # through it again
    assert bm.driving(data, state, calls, None) is None


def test_the_facts_say_what_is_not_known(data, state):
    position, fuel, last = bm.facts(data, state)
    assert (position["value"], position["note"]) == ("P4", "P10 on lap 1")
    assert fuel["value"].endswith("laps") and fuel["note"] == "6 to go"
    assert last["value"] == "2:20.6" or last["value"].startswith("2:2")
    unknown = bm.facts(None, {"player": {"position": 0}})
    assert [f["value"] for f in unknown] == ["Unknown", "Unknown", "None yet"]


def test_no_gaps_in_a_recording_is_said_not_shown_as_zero(state):
    slot = bm.cars(state)
    assert not slot["known"]
    assert slot["text"] == "No gaps in this recording, so where you rejoin is unknown."


def test_a_car_close_behind_is_the_only_gap_that_is_a_problem(state):
    state["capabilities"]["standings"] = True
    state["standings"] = {
        "gap_basis": "est_time",
        "cars": [
            {"idx": 1, "position": 3},
            {"idx": 0, "position": 4, "is_player": True, "gap_ahead": 4.2, "gap_behind": 0.7},
            {"idx": 2, "position": 5},
        ],
    }
    slot = bm.cars(state, {1: "steady", 2: "closing"}.get)
    assert (slot["ahead"]["value"], slot["ahead"]["note"]) == ("4.2 s", "P3, steady")
    assert not slot["ahead"]["bad"]
    assert slot["behind"]["bad"] and slot["behind"]["note"] == "P5, getting closer"
    assert slot["text"] == "The car behind is close enough to attack."


def test_one_line_when_the_voices_are_off():
    assert bm.off_note(None) == "" and bm.off_note({"available": True}) == ""
    assert "not running" in bm.off_note({"available": False})
    assert "turned off" in bm.off_note({"available": True, "enabled": False})


def test_a_call_about_something_else_is_no_news_under_box_this_lap(data, records, state):
    at = next(r["start_s"] for r in data["laps"] if r["lap"] == 12) + 5
    state["session_time"] = at
    base = {"session_time": at, "agent": None, "data": {}}

    def working(kind, agent):
        return cm.build([
            {**base, "seq": 1, "kind": "race_event", "event_key": kind,
             "data": {"event_type": kind, "key": kind, "lap": 12}},
            {**base, "seq": 2, "kind": "dispatch", "event_key": kind,
             "data": {"accepted": [agent], "skipped": {}}},
        ])

    view = _board(data, state, working("driver_question", "spotter"))
    assert view["head"] == "Box this lap"
    assert view["air"] == "From the race plan. Not said on the radio."
    view = _board(data, state, working("pit_window_closing", "strategist"))
    assert view["air"].startswith("Strategist is working on a call about fuel and the stop")


def test_the_last_lap_has_no_zero_to_go(data, state):
    for left, words in ((3.2, "4 to go"), (1.0, "last lap"), (0.0, "last lap")):
        state["fuel"]["laps_to_finish"] = left
        fuel = next(f for f in bm.facts(data, state) if f["key"] == "fuel")
        assert fuel["note"] == words
