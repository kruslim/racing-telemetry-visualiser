"""The shell and the race sheet widgets, offscreen, on the real Spa run's sheet and calls."""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
pytest.importorskip("PySide6")

from PySide6.QtCore import QPointF, Qt, Signal  # noqa: E402
from PySide6.QtGui import QFontMetricsF  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import QApplication, QLabel, QPushButton, QWidget  # noqa: E402

from rtv.desktop.model import calls, shell  # noqa: E402
from rtv.desktop.model import sheet as model  # noqa: E402

JOURNALS = Path(__file__).parent / "fixtures" / "journals"
DATA = json.loads((JOURNALS / "spa-final-sheet.json").read_text("utf-8"))
RECORDS = [
    json.loads(line)
    for line in (JOURNALS / "spa-final-calls.jsonl").read_text("utf-8").splitlines()
]


@pytest.fixture(scope="module")
def qapp():
    app = QApplication.instance() or QApplication([])
    from rtv.desktop.theme.look import load_fonts

    load_fonts()
    yield app


@pytest.fixture()
def day(qapp):
    from rtv.desktop.theme.look import look

    look().set_night(False)
    yield look()
    look().set_night(False)


def _luminance(colour: str) -> float:
    def channel(c: float) -> float:
        return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4

    r, g, b = (channel(int(colour[i : i + 2], 16) / 255) for i in (1, 3, 5))
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def _contrast(a: str, b: str) -> float:
    hi, lo = sorted((_luminance(a), _luminance(b)), reverse=True)
    return (hi + 0.05) / (lo + 0.05)


def test_every_text_colour_is_readable_day_and_night():
    from rtv.desktop.theme.palette import DAY, NIGHT

    for p in (DAY, NIGHT):
        pairs = [(p.ink, p.bg), (p.ink, p.sheet), (p.ink, p.soft), (p.mute, p.bg),
                 (p.mute, p.sheet), (p.mute, p.soft), (p.say, p.sheet), (p.bad, p.sheet),
                 (p.onbad, p.bad), (p.onsay, p.say), (p.onact, p.act), (p.bg, p.ink)]
        for text, behind in pairs:
            assert _contrast(text, behind) >= 4.5, (p.name, text, behind)


def test_the_bundled_font_is_used_and_its_digits_line_up(qapp):
    from rtv.desktop.theme.look import font

    for narrow, family in ((False, "Archivo"), (True, "Archivo Condensed")):
        for weight in (500, 600, 700):
            f = font(40, weight, narrow=narrow)
            assert f.families()[0] == family
            metrics = QFontMetricsF(f)
            assert metrics.horizontalAdvance("111") == metrics.horizontalAdvance("888")
    wide = QFontMetricsF(font(40, 700)).horizontalAdvance("Box this lap")
    assert QFontMetricsF(font(40, 700, narrow=True)).horizontalAdvance("Box this lap") < wide


def _sheet(lap: int | None = None, up_to: float | None = None) -> dict:
    return model.build(DATA, calls.build(RECORDS, up_to), lap)


def _widget(lap=None, up_to=None, width=1000):
    from rtv.desktop.widgets.race_sheet import RaceSheet

    widget = RaceSheet()
    widget.resize(width, 760)
    widget.show()
    widget.set_sheet(_sheet(lap, up_to))
    QApplication.processEvents()
    return widget


def _centre(widget, row: str, lap: int):
    from rtv.desktop.widgets.race_sheet import ROW_H

    table = widget.table
    i = [r["id"] for r in widget.sheet["rows"]].index(row)
    n = [c["lap"] for c in widget.sheet["laps"]].index(lap)
    x = table.lap_x(n) + table.lap_w() / 2
    return QPointF(x, table.rows_y() + (i + 0.5) * ROW_H).toPoint()


def test_clicking_a_cell_chooses_its_row_and_a_lap_number_its_lap(day):
    widget = _widget()
    rows, cells, laps = [], [], []
    widget.row_selected.connect(rows.append)
    widget.cell_clicked.connect(lambda r, n: cells.append((r, n)))
    widget.lap_clicked.connect(laps.append)
    assert widget.selected == "fuel"
    QTest.mouseClick(widget.table, Qt.MouseButton.LeftButton, pos=_centre(widget, "T7", 8))
    assert rows == ["T7"] and cells == [("T7", 8)] and widget.row()["name"] == "Campus"
    head = _centre(widget, "fuel", 12)
    head.setY(10)
    QTest.mouseClick(widget.table, Qt.MouseButton.LeftButton, pos=head)
    assert laps == [12] and rows == ["T7"]
    QTest.keyClick(widget.table, Qt.Key.Key_Down)
    QTest.keyClick(widget.table, Qt.Key.Key_Up)
    QTest.keyClick(widget.table, Qt.Key.Key_Up)
    assert rows[1:] == [widget.sheet["rows"][2]["id"], "T7", "fuel"]
    widget.close()


def test_a_cell_is_drawn_in_its_colour(day):
    widget = _widget()
    image = widget.table.grab().toImage()

    def at(row: str, lap: int) -> str:
        p = _centre(widget, row, lap)
        return image.pixelColor(p.x() - 14, p.y() - 12).name().upper()  # clear of the text

    assert at("T7", 8) == day.p.bad  # 2.1 s lost there
    assert at("T7", 9) not in (day.p.bad, day.p.band, day.p.ink)  # nothing
    assert at("fuel", 5) == day.p.band  # a lap to stop on
    assert at("fuel", 12) == day.p.ink  # the stop
    widget.close()


def test_the_words_behind_the_picture(day):
    widget = _widget()
    assert widget.tip("T7", 8) == "Campus, lap 8: lost 2.1 s"
    assert widget.tip("T4", 5) == (
        "Speaker's Corner, lap 5: off the track, little or no time lost, the pit wall spoke once"
    )
    assert widget.tip("fuel", 5) == "Fuel and stop, lap 5: you can stop on this lap"
    assert widget.tip("fuel", 12).startswith("Fuel and stop, lap 12: pit stop, the pit wall")
    assert widget.tip("T3", None) == "Bruxelles: 2.9 s lost, never told"
    assert widget.tip(None, 3) == ""
    assert "Campus: 3.8 s lost" in widget.table.accessibleDescription()
    assert "Double Gauche 0.7 s" in widget.quiet.text()
    widget.close()


def test_a_long_race_scrolls_its_laps_and_follows_the_current_one(day):
    """Sixty made-up even laps: the names and costs stay, the laps move."""
    laps = [
        {"lap": n, "kind": "clean", "time_s": 90.0, "start_s": 90.0 * n, "split": [90.0]}
        for n in range(2, 60)
    ]
    data = {"segments": [{"id": "T1", "kind": "corner", "label": "T1", "name": None,
                          "from": 0.0, "to": 1.0}], "laps": laps}
    widget = _widget()
    assert widget.table.overflow() == 0 and widget.bar.isHidden()
    widget.set_sheet(model.build(data, None, 50))
    assert not widget.bar.isHidden() and widget.bar.value() > 0
    x = _centre(widget, "fuel", 50).x()
    assert widget.table.laps_rect().left() < x < widget.table.laps_rect().right()
    before = widget.bar.value()
    widget.set_sheet(model.build(data, None, 50))  # a new call on the same lap
    widget.bar.setValue(0)
    widget.set_sheet(model.build(data, None, 50))
    assert before > 0 and widget.bar.value() == 0  # does not pull the reader back
    widget.close()


def test_the_story_of_a_row(day):
    from rtv.desktop.widgets.race_sheet import RowStory

    story = RowStory()
    built = calls.build(RECORDS)
    row = next(r for r in _sheet()["rows"] if r["id"] == "T7")
    opened = []
    story.call_opened.connect(opened.append)
    story.set_story(row, model.rounds(DATA, built, "T7"))
    texts = [w.text() for w in story.findChildren(QLabel)]
    assert texts[0] == "Campus"
    assert "Lost 2.1 s" in texts and "Ran wide" in texts
    assert "No rule was watching for this, so no engineer was asked." in texts
    assert any(t.startswith("Coach (said late): \u201c") for t in texts)
    how = [b for b in story.findChildren(QPushButton)]
    how[-1].click()
    assert next(c for c in built if c.id == opened[0]).lap == 16
    story.set_story(None, [])
    QApplication.processEvents()
    assert "Nothing has gone wrong here yet." in [w.text() for w in story.findChildren(QLabel)]
    story.close()


def _state(lap: int, **more) -> dict:
    return {"session": {"session_id": "s1", "source": "replay", "track_name": "Spa"},
            "lifecycle": {"session_type": "race"}, "player": {"lap": lap}, **more}


def test_the_header_says_where_and_when():
    assert shell.header(None) == ("RTV", "No session yet")
    assert shell.header(_state(0)) == ("Spa", "Race replay")
    assert shell.header(_state(12), DATA) == (
        "Circuit de Spa-Francorchamps", "Audi R8 LMS EVO II GT3, race replay, lap 12 of 17",
    )
    over = _state(18, lifecycle={"session_type": "race", "player_finished": True})
    assert shell.header(over, DATA)[1].endswith("race replay, finished")
    assert shell.current_lap(over) is None and shell.current_lap(None) == 0


class _Api:
    """Stands in for the REST client: keeps what was asked, answers by hand."""

    base_url = "http://test"

    def __init__(self):
        self.asked = []

    def get(self, path, params=None, ok=None, err=None, key=None):
        self.asked.append((path, ok, err))


@pytest.fixture()
def hub(qapp):
    from rtv.desktop.client.api import Api
    from rtv.desktop.views.hub import Hub

    out = Hub(Api("http://127.0.0.1:9"), speak=False)
    out.api = _Api()
    yield out
    out.stop()


def test_the_hub_fetches_a_sheet_per_lap_and_waits_for_a_late_one(hub):
    changed = []
    hub.sheet_changed.connect(lambda: changed.append(hub.sheet()["lap"]))

    def drive(lap: int) -> None:
        hub._on_pitwall({"type": "state", "state": _state(lap)})
        QTest.qWait(5)

    drive(5)
    drive(5)
    assert [a[0] for a in hub.api.asked] == ["/sessions/s1/race-sheet"]
    # The answer was made before lap 4 reached the store: shown, and asked for again.
    early = {**DATA, "laps": [r for r in DATA["laps"] if r["lap"] < 4]}
    hub.api.asked[0][1](early)
    assert hub.sheet()["lap"] == 5 and hub._sheet_timer.isActive()
    hub.load_sheet()
    hub._sheet_timer.stop()
    hub.api.asked[1][1]({**DATA, "laps": [r for r in DATA["laps"] if r["lap"] < 5]})
    assert not hub._sheet_timer.isActive()
    assert [x["known"] for x in hub.sheet()["laps"][:5]] == [True] * 4 + [False]
    drive(6)
    drive(7)  # the next lap starts before the answer is here: no second request yet
    assert len(hub.api.asked) == 3
    hub.api.asked[2][1]({**DATA, "laps": [r for r in DATA["laps"] if r["lap"] < 6]})
    assert [x["known"] for x in hub.sheet()["laps"][:7]] == [True] * 5 + [False] * 2
    QTest.qWait(5)
    assert len(hub.api.asked) == 4  # and now lap 7 is asked for
    hub.api.asked[3][2]("offline")
    assert hub._sheet_timer.isActive()
    hub._sheet_timer.stop()
    assert changed and changed[-1] == 7
    hub._on_pitwall({"type": "event", "event": {"event_type": "pit_entry", "key": "p"}})
    assert hub._sheet_timer.isActive()  # the fuel row changed


def test_the_window_takes_screens_and_opens_calls_and_corners_on_them(hub, day):
    from rtv.desktop.views.main_window import MainWindow

    class Screen(QWidget):
        call_opened = Signal(object)
        corner_opened = Signal(str, object)

        def __init__(self):
            super().__init__()
            self.shown = []

        def open_call(self, call, source=None):
            self.shown.append(call)

        def open_corner(self, segment, lap, source):
            assert source["calls"] == []  # nothing on air: the live race's source
            self.shown.append((segment, lap))

    window = MainWindow(hub, reduced_motion=True)
    try:
        tabs = [b.text() for b in window.tabs.buttons()]
        assert tabs == ["Race", "After the race", "Cockpit"]
        race, corner, loop = Screen(), Screen(), Screen()
        call = calls.build(RECORDS)[0]
        window.show_screen("debrief")  # the name the old screens use
        assert window.pages.currentWidget() is window.after
        assert window.tabs.checkedButton().text() == "After the race"

        window.add_screen("race", race)
        window.add_screen("corner", corner)
        window.add_screen("extra", Screen(), tab="Extra")
        assert [b.text() for b in window.tabs.buttons()][-1] == "Extra"
        window.show_screen("race")
        assert window.pages.currentWidget() is race and window.screen("race") is race
        window.add_screen("loop", loop)
        race.call_opened.emit(call)
        assert loop.shown == [call] and window.pages.currentWidget() is loop
        assert window.tabs.checkedButton() is None
        assert not window.diagnostics_action.isChecked()
        race.corner_opened.emit("T7", 8)
        assert corner.shown == [("T7", 8)] and window.pages.currentWidget() is corner

        assert window.night_button.text() == "Night"
        day.set_night(True)
        assert window.night_button.text() == "Day"
    finally:
        window.close()


def test_a_new_replay_forgets_the_race_before_it(hub):
    off = {"event_type": "offtrack", "key": "offtrack", "lap": 2, "session_time": 200.0,
           "payload": {}}
    posted = []
    hub.api.post = lambda path, body=None, ok=None, err=None: posted.append((path, ok, err))
    hub._on_pitwall({"type": "event", "event": off})
    hub.start_replay("s1", 2.0)
    assert hub.calls() == [] and hub.events == []
    hub._on_pitwall({"type": "event", "event": off})  # faster than the server's answer
    posted[0][1]({"running": True})
    assert len(hub.calls()) == 1 and len(hub.events) == 1
    hub.start_replay("s1", 2.0)
    posted[1][2](409, "A replay is already running")  # refused: the race on air is read again
    assert "/racestate/events" in [a[0] for a in hub.api.asked]
