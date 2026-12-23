"""The Debrief screen's board in RTV Desktop (December 2026 redesign).

The board itself comes from ``GET /sessions/{id}/debrief/board`` (``rtv.debrief.board``,
tested in ``tests/test_debrief_board.py``); here its view helpers are checked against the
real final Spa run's calls (``fixtures/journals/spa-final-calls.jsonl``), and the screen
against a fake API: header, the three cards, the lap bars driving the corner table, the
pitwall card and the detail sections.
"""

from __future__ import annotations

import json
import os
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
    assert [r["title"] for r in rows] == ["T7 Campus", "T1 La Source"]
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


# ---- the screen against a fake API -------------------------------------------------


@pytest.fixture(scope="module")
def qapp():
    pytest.importorskip("PySide6.QtWidgets")
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication

    from rtv.desktop.theme.qss import stylesheet

    app = QApplication.instance() or QApplication([])
    app.setStyleSheet(stylesheet())
    return app


class FakeApi:
    def __init__(self, routes):
        self.routes = routes
        self.calls: list[tuple] = []

    def _answer(self, method, path, params, ok, err):
        self.calls.append((method, path, params))
        if (method, path) in self.routes:
            reply = self.routes[(method, path)]
            reply = reply(params) if callable(reply) else reply
            if ok:
                ok(reply)
        elif err:
            err(404, "not found")

    def get(self, path, params=None, ok=None, err=None, key=None):
        self._answer("GET", path, params, ok, err)

    def get_bytes(self, path, params=None, ok=None, err=None, key=None):
        self._answer("BYTES", path, params, ok, err)

    def post(self, path, body=None, params=None, ok=None, err=None, key=None):
        self._answer("POST", path, params, ok, err)


def _hub(api):
    from PySide6.QtCore import QObject, Signal

    class FakeHub(QObject):
        sessions_changed = Signal()

        def __init__(self):
            super().__init__()
            self.api = api
            self.sessions = [{"session_id": "S", "track_name": "Circuit de Spa-Francorchamps"}]
            self.status = {}
            self.state = {}

        def load_sessions(self):
            pass

    return FakeHub()


def _laps():
    out, t = [], 0.0
    for lap in BOARD["laps"]:
        out.append(
            {
                "lap": lap["lap"],
                "lap_time": lap["lap_time_s"],
                "is_valid": True,
                "start_session_time": t,
                "is_in_lap": lap["tag"] == "in",
            }
        )
        t += lap["lap_time_s"]
    return out


@pytest.fixture()
def view(qapp, records):
    from rtv.desktop.views.review_view import ReviewView

    S = "/sessions/S"
    routes = {
        ("GET", f"{S}/laps"): {"laps": _laps()},
        ("GET", f"{S}/pitwall-runs"): {
            "runs": [{"run_id": "R", "has_agents": True}],
            "default_run": "R",
        },
        ("GET", f"{S}/pitwall-log"): {"records": records},
        ("GET", f"{S}/debrief/board"): BOARD,
        ("GET", f"{S}/videos"): {"videos": []},
        ("GET", "/coaching/lap-findings"): lambda p: _findings(p["main_lap"], p["ref_lap"]),
        ("GET", "/coaching/agents"): {"agents": []},
    }
    api = FakeApi(routes)
    v = ReviewView(_hub(api), embedded=True)
    v.api_log = api.calls
    return v


def _texts(widget):
    from PySide6.QtWidgets import QAbstractButton, QLabel

    return [w.text() for w in widget.findChildren(QLabel)] + [
        w.text() for w in widget.findChildren(QAbstractButton)
    ]


def test_the_screen_leads_with_the_board(view):
    assert view.board == BOARD and len(view.calls) == 99
    assert view.header.result.text() == "P10 → P5"
    assert [c.title.text() for c in view.focus_cards] == [
        "Speaker's Corner (T4)",
        "Campus (T7)",
        "Stint 2 was twice as steady",
    ]
    assert view.focus_cards[0].foot.text() == "The coach called this 7 times on the radio."
    assert "aired late, worst by 82 s" in _texts(view.pitwall_card)
    # The corner table opens on the board's pair: lap 8 against the best lap.
    assert (view.main_lap, view.ref_lap) == (8, 6)
    assert view.corner_table.title.text() == "Corners: lap 8 vs your best (lap 6)"
    assert "T7 Campus" in _texts(view.corner_table)
    # Detail is folded away until asked for; the video row says there is none.
    assert all(widget.isHidden() for _b, widget in view.sections.values())
    assert view.sections["video"][0].note == "none for this session"


def test_a_lap_bar_or_a_card_link_changes_the_corner_table(view):
    view.lap_bars.lap_picked.emit(11)
    assert view.main_lap == 11 and view.lap_bars.selected == 11
    assert view.corner_table.title.text() == "Corners: lap 11 vs your best (lap 6)"
    asked = [c[2] for c in view.api_log if c[1] == "/coaching/lap-findings"]
    assert asked[-1]["main_lap"] == 11
    view.focus_cards[1].link.click()
    assert view.main_lap == 8


def test_a_corner_opens_the_traces_and_sections_toggle(view):
    button, panel = view.sections["traces"]
    view.corner_table.corner_picked.emit(_findings(8, 6)["corners"][1])
    assert button.isChecked() and not panel.isHidden()
    button.click()
    assert panel.isHidden()
    view.sections["debrief"][0].click()
    assert not view.sections["debrief"][1].isHidden()


def test_the_board_draws_offscreen(view):
    if os.environ.get("QT_QPA_PLATFORM") not in (None, "offscreen"):
        pytest.skip("drawing check runs offscreen")
    view.resize(1400, 1200)
    assert not view.grab().isNull()
