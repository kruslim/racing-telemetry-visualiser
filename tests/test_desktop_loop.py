"""How a call was made: the six steps, from recorded calls of the Spa race (offline).

``spa-final-two-calls.jsonl`` holds the whole journal records of two of them (the drafts,
the checker's words, the looked-up numbers, cut to the keys the page reads).
"""

from __future__ import annotations

import copy
import json
from pathlib import Path

import pytest

from rtv.desktop.model import calls as cm
from rtv.desktop.model import loop as lm

JOURNALS = Path(__file__).parent / "fixtures" / "journals"


def _lines(name):
    text = (JOURNALS / name).read_text(encoding="utf-8")
    return [json.loads(line) for line in text.splitlines() if line]


@pytest.fixture(scope="module")
def calls():
    return cm.build(_lines("spa-final-calls.jsonl"))


@pytest.fixture(scope="module")
def full():
    return _lines("spa-final-two-calls.jsonl")


@pytest.fixture(scope="module")
def data():
    return json.loads((JOURNALS / "spa-final-sheet.json").read_text(encoding="utf-8"))


def _find(calls, event_type, lap):
    return next(c for c in calls if c.event_type == event_type and c.lap == lap)


def _texts(page, key):
    return [item["text"] for s in page["steps"] if s["key"] == key for item in s["lines"]]


def test_box_this_lap_the_whole_way_round(data, calls, full):
    page = lm.build(data, calls, _find(calls, "pit_window_closing", 12), full)
    assert page["title"] == "How \u201cBox this lap\u201d was made"
    assert page["sub"] == (
        "20 seconds from the car noticing to the words in your ear. One draft was sent back."
    )
    assert _texts(page, "car")[0] == "Fuel for 2.1 laps left."
    who = next(s for s in page["steps"] if s["key"] == "who")["lines"]
    assert [item["text"] for item in who if item["tone"] == "said"] == ["Strategist"]
    assert "8.4 litres on board, 3.98 a lap. A stop on lap 12 needs 17.4 litres and costs 25 " \
        "seconds." in _texts(page, "write")
    assert _texts(page, "write")[-1] == "First draft in 11 seconds, second in 9."
    check = next(s for s in page["steps"] if s["key"] == "check")["lines"]
    assert check[0] == {"text": "Draft 1, sent back", "tone": "problem", "marks": []}
    assert check[1]["marks"] == ["lap 14"] and "lap 14" in check[1]["text"]
    assert check[2]["text"] == "Lap 14 is in none of the data it looked up."
    assert check[3]["text"] == "Draft 2, passed"
    assert "Late: 41 seconds into the lap" in _texts(page, "radio")
    assert _texts(page, "did") == [
        "Pitted at the end of lap 12.",
        "21 litres went in. You left with 25, enough to finish.",
    ]
    assert [p["name"] for p in page["spent"]["parts"]] == ["First draft", "Second draft"]
    assert "double speed" in page["spent_text"]
    assert page["reason"]["title"] == "The strategist's full reason"


def test_a_refused_number_that_was_only_in_the_notes_says_so(data, calls, full):
    page = lm.build(data, calls, _find(calls, "offtrack", 11), full)
    check = _texts(page, "check")
    assert "12 is the strategist's number, not one it looked up itself." in check
    assert "That was in the notes for the screen, not in the words for you." in check
    assert _texts(page, "did")[0] == "Lap 12: ran wide there again."


def test_the_same_page_without_the_whole_journal(data, calls):
    page = lm.build(data, calls, _find(calls, "pit_window_closing", 12))
    assert page["title"].startswith("How ") and page["sent_back"] == 1
    assert "Draft 1, sent back" in _texts(page, "check")
    assert page["spent"] is None and page["reason"] is None


def test_fixed_words_need_no_ai(data, calls):
    page = lm.build(data, calls, _find(calls, "flag_change", 3))
    assert _texts(page, "write")[0] == "Nothing to write"
    assert _texts(page, "check")[0] == "Nothing to check"


def test_while_the_next_lap_is_still_being_driven(data, calls, full):
    call = _find(calls, "pit_window_closing", 12)
    assert _texts(lm.build(data, calls, call, full, lap=12), "did") == ["The lap is not over yet."]


def test_a_call_waiting_for_the_straight(data, calls, full):
    call = copy.deepcopy(_find(calls, "offtrack", 11))
    call.status = "working"
    call.radio[0].update(status="held", held_reason="braking", air_time=None)
    page = lm.build(data, calls, call, full, lap=11)
    assert "Waiting for the straight" in _texts(page, "radio")
    assert page["sub"].startswith("It has not been said yet.")


def test_every_call_of_the_race_makes_a_page_without_checker_jargon(data, calls):
    for call in calls:
        for lap in (None, call.lap):
            page = lm.build(data, calls, call, None, lap)
            assert page["title"] and [s["key"] for s in page["steps"]] == [
                "car", "who", "write", "check", "radio", "did",
            ]
            for step in page["steps"]:
                assert step["lines"], (call.event_type, step["key"])
                for item in step["lines"]:
                    if "\u201c" not in item["text"]:
                        assert "_" not in item["text"] and "None" not in item["text"]


def test_the_examples_are_moments_of_this_race(data, calls):
    call = _find(calls, "pit_window_closing", 12)
    titles = [o["title"] for o in lm.others(data, calls, call)]
    assert titles == ["Held back", "Answered with no AI", "Fixed words, no AI",
                      "Nobody was asked"]
    assert lm.others(None, [call], call) == []


@pytest.mark.parametrize(
    ("detail", "words"),
    [
        ("14 (lap number) (no lap figure in the data matches)",
         "Lap 14 is in none of the data it looked up."),
        ("12 (that is the strategist's figure from the radio, not in your data: x)",
         "12 is the strategist's number, not one it looked up itself."),
        ("spoken_text: names 'MG Corner', which is T10, but this is about T4",
         "It names MG Corner, but this was about another corner."),
        ("something new", "Something in it did not match the data."),
    ],
)
def test_the_checkers_reasons_in_plain_words(detail, words):
    assert lm.reason(detail) == words


def test_an_agents_own_reason_loses_its_payload_keys():
    text = "stop later with fuel_to_add_l 13.1; get_fuel_projection agrees at T7 Campus"
    assert lm.plain(text) == (
        f"Stop later with fuel to add 13.1; {cm.tool_label('get_fuel_projection')} agrees at Campus"
    )


def test_an_agents_own_reason_has_no_raw_figures():
    text = ("Four lockups in five laps (mean slip 0.1742, worst 0.2133), 0.3057 s lost, 0.046 s of "
            "it there; margin -15.447 L (-3.886 laps) at 0.981 L/lap, lap 1:32.617, 2.4 kPa.")
    assert lm.plain(text) == (
        "Four lockups in five laps (mean slip 17%, worst 21%), 0.3 s lost, 0.05 s of "
        "it there; margin -15.4 L (-3.9 laps) at 0.98 L/lap, lap 1:32.617, 2.4 kPa."
    )
