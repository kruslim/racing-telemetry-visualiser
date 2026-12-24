"""The Race screen, the call screen and the window round them, offscreen (no server)."""

from __future__ import annotations

import copy
import json
import os
from pathlib import Path

import pytest

pytest.importorskip("PySide6.QtWidgets")
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication, QLabel  # noqa: E402

from rtv.desktop.model import calls as cm  # noqa: E402

FIXTURES = Path(__file__).parent / "fixtures"


def _lines(name):
    text = (FIXTURES / "journals" / name).read_text(encoding="utf-8")
    return [json.loads(line) for line in text.splitlines() if line]


class StubApi:
    """Answers only the journal request; everything else stays unanswered."""

    base_url = "http://127.0.0.1:9"

    def __init__(self):
        self.asked: list[tuple[str, dict]] = []
        self.posted: list[tuple[str, dict]] = []

    def get(self, path, params=None, ok=None, err=None, key=None):
        self.asked.append((path, params or {}))
        if path.endswith("/pitwall-log"):
            ok({"records": _lines("spa-final-two-calls.jsonl")})

    def post(self, path, body=None, params=None, ok=None, err=None, key=None):
        self.posted.append((path, body))


@pytest.fixture()
def window():
    from rtv.desktop.client.api import Api
    from rtv.desktop.views.hub import Hub
    from rtv.desktop.views.main_window import MainWindow

    app = QApplication.instance() or QApplication([])
    raw = json.loads((FIXTURES / "race/spa-final-state-lap12.json").read_text(encoding="utf-8"))
    sheet = json.loads((FIXTURES / "journals/spa-final-sheet.json").read_text(encoding="utf-8"))
    hub = Hub(Api("http://127.0.0.1:9"), speak=False)
    stub = StubApi()
    hub.api.get, hub.api.post, hub.stub = stub.get, stub.post, stub
    win = MainWindow(hub, embedded=True, reduced_motion=True)
    win.resize(1440, 1000)
    win.show()

    def race(lap: int = 12, into: float = 60.0) -> None:
        start = next(r["start_s"] for r in sheet["laps"] if r["lap"] == lap)
        state = copy.deepcopy(raw.get("data", raw))
        state["session_time"] = start + into
        hub.state = state
        hub.sheet_data = {
            **sheet, "run_id": "r1", "laps": [r for r in sheet["laps"] if r["lap"] < lap],
        }
        hub._calls = cm.build(_lines("spa-final-calls.jsonl"), up_to=start + into)
        hub.status = {"available": True, "agents": []}
        hub.sheet_changed.emit()
        win.race.render_now()
        app.processEvents()

    win.show_race = race
    yield win
    win.close()


def _shown(widget):
    return [w.text() for w in widget.findChildren(QLabel) if w.isVisible()]


def test_the_empty_screen_offers_to_start_a_race(window):
    race = window.race
    assert "No race yet" in _shown(race)
    assert not race.body.isVisible() and not race.facts.isVisible()
    race.live_button.click()
    assert window.hub.stub.posted == [("/live/start", None)]
    window.hub.live = {"running": True}
    race.render_now()
    assert "Waiting for iRacing" in _shown(race)
    race.live_button.click()
    assert window.hub.stub.posted[-1][0] == "/live/stop"


def test_one_instruction_and_the_row_it_is_about(window):
    window.show_race()
    race = window.race
    shown = _shown(race)
    assert "Box this lap" in shown and "P4" in shown
    assert race.board.objectName() == "act"
    assert race.sheet.selected == "fuel" and race.story.title.text() == "Fuel and stop"
    assert not race.start_row.isVisible()
    window.grab()


def test_the_row_a_driver_picked_stays_for_the_lap(window):
    window.show_race()
    race = window.race
    row = next(r["id"] for r in race.sheet.sheet["rows"] if r["kind"] == "corner")
    race.sheet.choose(row)
    race._topic = None  # the board changes
    race.render_now()
    assert race.sheet.selected == row


def test_from_the_board_to_how_it_was_made_and_back(window):
    window.show_race()
    window.race.board.how.click()
    loop = window.loop
    assert window.pages.currentWidget() is loop
    shown = _shown(loop)
    assert "How \u201cBox this lap\u201d was made" in shown
    assert any("lap&nbsp;14" in s and "<span" in s for s in shown)
    path, params = next(a for a in window.hub.stub.asked if a[0].endswith("/pitwall-log"))
    assert params["run"] == "r1" and "run_start" not in params["kinds"]
    assert params["from"] < loop.call.session_time < params["to"]
    window.grab()
    loop.details_button.click()
    assert window.diagnostics.isVisible()
    loop.back_button.click()
    assert window.pages.currentWidget() is window.race


def test_server_text_on_the_call_screen_is_never_markup(window):
    from rtv.desktop.widgets.loop import marked

    widget = marked({"text": "<b>lap 14</b>", "tone": "text", "marks": ["lap 14"]})
    assert "&lt;b&gt;" in widget.text() and "<b>" not in widget.text()


def test_back_goes_to_the_list_it_was_opened_from(window):
    window.show_race()
    window.show_screen("pitwall")  # its old name
    window.pitwall.call_opened.emit(window.hub.calls()[-1])
    window.loop.back_button.click()
    assert window.pages.currentWidget() is window._page_of["calls"]


def test_replay_asks_first_when_it_would_use_quota(window, monkeypatch):
    from rtv.desktop.views import main_window

    answers = []
    monkeypatch.setattr(main_window.QuotaDialog, "exec", lambda self: answers.pop())
    window.hub.sessions = [{"session_id": "s1", "track_name": "Spa"}]
    window.race.replay_button.click()
    dialog = window.start_dialog
    assert dialog.isVisible() and dialog.speed() == 2.0
    window.hub.status = {"available": True}
    answers.append(0)
    dialog.replay.click()
    assert window.hub.stub.posted == [] and dialog.isVisible()
    answers.append(1)
    dialog.replay.click()
    assert window.hub.stub.posted == [("/replay/start", {"session_id": "s1", "speed": 2.0})]
    assert not dialog.isVisible()


def test_a_running_replay_can_be_stopped_and_blocks_going_live(window):
    window.hub.sessions = [{"session_id": "s1", "track_name": "Spa"}]
    window.open_start()
    window.hub.replay = {"running": True, "frames": 10, "total": 100}
    window.hub.status_changed.emit()
    dialog = window.start_dialog
    assert dialog.replay.text() == "Stop the replay" and not dialog.live.isEnabled()
    dialog.replay.click()
    assert window.hub.stub.posted[-1][0] == "/replay/stop"


def test_the_camera_asks_the_server_only_while_its_window_is_open(window):
    window.open_onboard()
    panel = window.onboard_window.panel
    assert panel._status_timer.isActive()
    window.onboard_window.hide()
    assert not panel._status_timer.isActive() and not panel._frame_timer.isActive()


def test_a_lost_connection_and_an_unheard_question_are_said(window):
    window.show_race()
    hub, race = window.hub, window.race
    hub.feed_changed.emit("reconnecting")
    assert any(s.startswith("Connection lost") for s in _shown(race))
    hub.feed_changed.emit("open")
    assert not any(s.startswith("Connection lost") for s in _shown(race))
    race._unheard("fuel?")
    race.render_now()
    assert any(s.startswith("Nobody heard") for s in _shown(race))
