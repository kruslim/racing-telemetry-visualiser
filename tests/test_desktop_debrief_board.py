"""The Debrief screen's board in RTV Desktop (December 2026 redesign).

The board itself comes from ``GET /sessions/{id}/debrief/board`` (``rtv.debrief.board``,
tested in ``tests/test_debrief_board.py``); here its view helpers are checked against the
real final Spa run's calls (``fixtures/journals/spa-final-calls.jsonl``), and the screen
against a fake API: header, the three cards, the lap bars driving the corner table, the
pitwall card and the detail sections.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from rtv.desktop.model import calls as cm
from rtv.desktop.model import debrief as model
from rtv.desktop.model.format import NA

JOURNAL = Path(__file__).parent / "fixtures" / "journals" / "spa-final-calls.jsonl"


@pytest.fixture(scope="module")
def records() -> list[dict]:
    return [json.loads(line) for line in JOURNAL.read_text("utf-8").splitlines() if line]


@pytest.fixture(scope="module")
def calls(records):
    return cm.build(records)


#: The Spa board as the server built it, trimmed to what the screen reads.
BOARD = {
    "schema": 1,
    "session_type": "race",
    "result": {
        "start_position": 10,
        "finish_position": 5,
        "laps": 17,
        "clean_laps": 15,
        "best_lap": 6,
        "best_time": 140.6179,
        "median_time": 141.0302,
        "pit_stops": 1,
        "incidents": 4,
        "offs": 13,
        "stop": {"count": 1, "laps": [12], "fuel_added_l": 21.0},
    },
    "focus": [
        {
            "kind": "most_repeated",
            "label": "Most repeated",
            "corner": "T4",
            "name": "Speaker's Corner",
            "title": "Speaker's Corner (T4)",
            "meta": "5 offs · 1 incident",
            "body": "You went off here 5 times.",
            "source": "From the race events.",
            "lap": 5,
        },
        {
            "kind": "time_loss",
            "label": "Biggest time loss",
            "corner": "T7",
            "name": "Campus",
            "title": "Campus (T7)",
            "meta": "5.0 s over the race",
            "body": "You lost time.",
            "source": "From the lap comparison against your best lap (rule-based, no AI).",
            "lap": 8,
        },
        {
            "kind": "keep_doing",
            "label": "Keep doing",
            "corner": None,
            "name": None,
            "title": "Stint 2 was twice as steady",
            "meta": "after the stop",
            "body": "Spread fell.",
            "source": "Stint 1: laps 1–12 · stint 2: laps 13–17.",
            "lap": None,
        },
    ],
    "laps": [
        {
            "lap": 1,
            "lap_time_s": 149.213,
            "delta_s": 8.595,
            "clean": True,
            "tag": "start",
            "offs": 0,
            "incidents": 0,
        },
        {
            "lap": 6,
            "lap_time_s": 140.618,
            "delta_s": 0.0,
            "clean": True,
            "tag": "best",
            "offs": 2,
            "incidents": 0,
        },
        {
            "lap": 8,
            "lap_time_s": 143.436,
            "delta_s": 2.819,
            "clean": True,
            "tag": None,
            "offs": 0,
            "incidents": 0,
        },
        {
            "lap": 11,
            "lap_time_s": 141.03,
            "delta_s": 0.412,
            "clean": True,
            "tag": None,
            "offs": 1,
            "incidents": 1,
        },
        {
            "lap": 12,
            "lap_time_s": 146.258,
            "delta_s": 5.641,
            "clean": False,
            "tag": "in",
            "offs": 2,
            "incidents": 1,
        },
    ],
    "reference_lap": 6,
    "compare_lap": 8,
}


def _findings(main, ref):
    return {
        "main_lap": main,
        "ref_lap": ref,
        "lap_length_m": 6929.0,
        "chief": {"net_lap": 2.8186, "lost": 2.37, "losing_n": 2, "total": 3, "top3": []},
        "corners": [
            {
                "label": "T1",
                "name": "La Source",
                "net_dt": -0.198,
                "distance": 390.0,
                "entry_m": 242.0,
                "exit_m": 561.0,
                "diags": [
                    {"text": "Full throttle 19 m earlier than ref", "good": True, "time_loss": 0},
                    {"text": "Min speed -4 km/h vs reference", "good": False, "time_loss": 0},
                ],
            },
            {
                "label": "T7",
                "name": "Campus",
                "net_dt": 1.839,
                "distance": 4900.0,
                "entry_m": 4829.0,
                "exit_m": 4977.0,
                "diags": [
                    {
                        "text": "Lock-up - 44 km/h scrubbed at entry",
                        "good": False,
                        "time_loss": 0.2,
                    },
                    {"text": "Min speed -44 km/h vs reference", "good": False, "time_loss": 1.5},
                    {"text": "Wobbly", "good": False, "variance": True, "time_loss": 9},
                ],
            },
            {"label": "T9", "name": None, "net_dt": 5.0, "off_map": True, "diags": []},
        ],
        "sectors": [],
        "kpis": {},
        "notes": [],
    }


# ---- the view helpers --------------------------------------------------------------


def test_the_header_reads_like_the_mockup():
    h = model.board_header(BOARD, "Circuit de Spa-Francorchamps")
    assert h["result"] == "P10 → P5"
    assert (h["best"], h["best_lap"], h["typical"]) == ("2:20.618", "lap 6", "2:21.030")
    assert (h["stop"], h["stop_fuel"]) == ("Lap 12", "+21.0 L")
    assert (h["incidents"], h["offs"]) == ("4x", "13 offs")
    assert h["laps"] == "17 laps · 15 clean"
    assert h["where"] == "Circuit de Spa-Francorchamps, race session"
    empty = model.board_header(None)
    assert empty["result"] == NA and empty["best"] == NA and empty["stop"] == "None"


def test_the_coach_named_speakers_corner_seven_times_on_air(calls):
    assert model.mentions(calls, "T4", "Speaker's Corner") == 7
    assert model.mentions(calls, None, None) == 0
    cards = model.focus_cards(BOARD, calls)
    assert [c["rank"] for c in cards] == [
        "1 · MOST REPEATED",
        "2 · BIGGEST TIME LOSS",
        "3 · KEEP DOING",
    ]
    assert cards[0]["foot"] == "The coach called this 7 times on the radio."
    assert cards[1]["foot"].startswith("From the lap comparison")
    assert cards[0]["ref"] == {"kind": "corner", "corner": "T4", "lap": 5, "text": "Open lap 5"}
    assert cards[2]["ref"] is None and cards[2]["tone"] == "good"


def test_the_pitwall_card_counts_the_final_spa_run(calls):
    stats = model.pitwall_stats(calls, BOARD)
    tiles = {key: (value, text) for key, value, text, _tone in stats["tiles"]}
    assert tiles["on_air"] == ("39", "calls on air")
    assert tiles["late"] == ("15", "aired late, worst by 82 s")
    assert tiles["fixed"][0] == "4"
    assert tiles["questions"] == ("10", "of your questions answered, 6 instantly")
    assert stats["stop"] == "One stop, on lap 12, 21.0 L of fuel added."
    assert model.pitwall_stats([], None)["has_calls"] is False


def test_lap_bars_and_the_corner_table():
    bars = model.lap_bars(BOARD)
    assert [b["text"] for b in bars] == ["start", "best", "+2.8", "+0.4", "in"]
    assert [b["off"] for b in bars] == [False, True, False, True, True]
    rows = model.corner_rows(_findings(8, 6))
    # Worst first, off-map corners left out, variance notes ignored, ref = your best lap.
    assert [r["title"] for r in rows] == ["Campus", "La Source"]
    assert rows[0]["time"] == "+1.839" and rows[0]["tone"] == "bad"
    assert rows[0]["text"] == (
        "Min speed -44 km/h vs your best lap; Lock-up - 44 km/h scrubbed at entry"
    )
    assert rows[1]["text"].startswith("Full throttle 19 m earlier than on your best lap")
    assert model.corner_head(_findings(8, 6), 6) == (
        "Corners: lap 8 vs your best (lap 6)",
        "+2.819 s over the lap · worst first",
    )
    assert model.corner_head(_findings(8, 7), 6)[0] == "Corners: lap 8 vs lap 7"
