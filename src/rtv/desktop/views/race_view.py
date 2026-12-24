"""The Race screen: what do I do now, and where has the race cost me time so far.

On top one instruction with its radio status (``model.board``), beside it the few facts it
rests on. Under it the race sheet (``model.sheet``) and the story of the chosen row, with
the question box at its foot. The chosen row follows the instruction on the board, until
the driver picks one; that choice holds for the lap.

What starts or watches a session is not here: "Replay or go live", the camera and the AI
controls are in the window's "More" menu, and the engineering panels in Diagnostics. The
empty screen offers to start a race. Socket frames only mark what changed; the painting is
throttled.
"""

from __future__ import annotations

from PySide6.QtCore import QTimer, Signal
from PySide6.QtWidgets import (
    QHBoxLayout,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from ..model import board as bm
from ..model import sheet as sm
from ..model.calls import Call
from ..theme import palette as pl
from ..widgets.ask import AskBox
from ..widgets.board import Board, Facts, Notice
from ..widgets.race_sheet import RaceSheet, RowStory
from .hub import Hub, bind_voice

RENDER_MS = 100
STORY_W = 380


class RaceView(QWidget):
    call_opened = Signal(object)  # a model.calls.Call
    corner_opened = Signal(str, object)  # a segment id, a lap or None
    replay_wanted = Signal()
    live_wanted = Signal()
    live_stopped = Signal()

    def __init__(self, hub: Hub, parent: QWidget | None = None):
        super().__init__(parent)
        self.hub = hub
        self._dirty = True
        self._sheet_dirty = True
        self._speaking: str | None = None
        self._topic: tuple | None = None  # what the board was about, last time it changed
        self._picked_lap: object = ()  # the lap the driver last picked a row on
        self._cell: tuple[str, int] | None = None

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        page = QWidget()
        self.page = QVBoxLayout(page)
        self.page.setContentsMargins(pl.EDGE, 0, pl.EDGE, pl.EDGE)
        self.page.setSpacing(pl.GAP)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setWidget(page)
        outer.addWidget(scroll)

        self.notice = Notice()
        self.connection = Notice()
        self.page.addWidget(self.notice)
        self.page.addWidget(self.connection)

        now = QHBoxLayout()
        now.setSpacing(32)
        self.board = Board()
        self.facts = Facts()
        now.addWidget(self.board, 3)
        now.addWidget(self.facts, 2)
        self.page.addLayout(now)

        self.start_row = QWidget()
        row = QHBoxLayout(self.start_row)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(12)
        self.replay_button = QPushButton("Replay a race")
        self.live_button = QPushButton("Go live")
        self.replay_button.clicked.connect(self.replay_wanted)
        self.live_button.clicked.connect(self._live)
        row.addWidget(self.replay_button)
        row.addWidget(self.live_button)
        row.addStretch(1)
        self.page.addWidget(self.start_row)

        self.body = QWidget()
        body = QHBoxLayout(self.body)
        body.setContentsMargins(0, 0, 0, 0)
        body.setSpacing(pl.GAP)
        self.sheet = RaceSheet()
        self.story = RowStory()
        self.story.setFixedWidth(STORY_W)
        # The story scrolls inside itself, so the sheet decides how tall the row is.
        self.story.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Ignored)
        self.corner_button = QPushButton("Look at this part of the track")
        self.corner_button.setProperty("role", "more")
        self.corner_button.clicked.connect(self._open_corner)
        self.corner_button.hide()
        self.story.foot.addWidget(self.corner_button)
        self.ask = AskBox()
        self.story.foot.addWidget(self.ask)
        body.addWidget(self.sheet, 1)
        body.addWidget(self.story)
        self.page.addWidget(self.body, 1)
        self.page.addStretch(0)

        for signal in (hub.state_changed, hub.calls_changed, hub.status_changed):
            signal.connect(self._mark)
        hub.sheet_changed.connect(self._mark_sheet)
        hub.on_air_changed.connect(self._on_air)
        hub.feed_changed.connect(self._on_feed)
        hub.notice.connect(self.notice.show_message)
        self.sheet.row_selected.connect(self._pick)
        self.sheet.cell_clicked.connect(self._pick_cell)
        self.story.call_opened.connect(self._open_call)
        self.board.how_clicked.connect(self._open_call)
        self.ask.send_text.connect(self._send)
        bind_voice(hub, self.ask, self._unheard)
        self._unheard_text = ""

        self._timer = QTimer(self)
        self._timer.setInterval(RENDER_MS)
        self._timer.timeout.connect(self._tick)
        self._timer.start()
        self._on_feed(hub.feed_state)
        self.render_now()

    # ---- inputs --------------------------------------------------------
    def _mark(self) -> None:
        self._dirty = True

    def _mark_sheet(self) -> None:
        self._dirty = self._sheet_dirty = True

    def _on_air(self, snapshot: dict) -> None:
        speaking = snapshot.get("speaking") or {}
        self._speaking = speaking.get("message_id")
        self._dirty = True

    def _on_feed(self, state: str) -> None:
        if state == "reconnecting":
            self.connection.show_message(
                "Connection lost, trying again. The numbers are the last ones received.",
                dismissable=False,
            )
        else:
            self.connection.hide()

    def _send(self, text: str) -> None:
        self._unheard_text = ""
        self._dirty = True
        self.hub.send_driver(text, self._unheard)

    def _unheard(self, text: str) -> None:
        """A question the server could not take, because no pit wall is running."""
        self._unheard_text = f"Nobody heard \u201c{text}\u201d: the pit wall is not running."
        self._dirty = True

    def _pick(self, _row: str) -> None:
        self._picked_lap = self.hub.lap()
        self._cell = None
        self._show_story()

    def _pick_cell(self, row: str, lap: int) -> None:
        self._picked_lap = self.hub.lap()
        self._cell = (row, lap)

    def _live(self) -> None:
        running = bool((self.hub.live or {}).get("running"))
        (self.live_stopped if running else self.live_wanted).emit()

    def _open_call(self, call_id: str) -> None:
        call = next((c for c in self.hub.calls() if c.id == call_id), None)
        if call is not None:
            self.call_opened.emit(call)

    def _open_corner(self) -> None:
        row = self.sheet.selected
        if row:
            lap = self._cell[1] if self._cell and self._cell[0] == row else None
            self.corner_opened.emit(row, lap)

    def call_source(self) -> dict:
        """Where this screen's calls come from (``MainWindow.open_call``)."""
        return self.hub.call_source()

    # ---- painting ------------------------------------------------------
    def _tick(self) -> None:
        if self._dirty and self.isVisible():
            self.render_now()

    def showEvent(self, event) -> None:  # noqa: N802 - Qt API
        super().showEvent(event)
        self._mark_sheet()

    def render_now(self) -> None:
        self._dirty = False
        hub = self.hub
        calls = hub.calls()
        if self._sheet_dirty:
            self._sheet_dirty = False
            self.sheet.set_sheet(hub.sheet())
        view = bm.board(
            hub.sheet_data, hub.state, calls, self.sheet.sheet,
            now=hub.now(), speaking_id=self._speaking,
        )
        empty = view["kind"] == "empty"
        if empty:
            self._starting(view)
        self.board.set_view(view)
        self.start_row.setVisible(empty)
        self.facts.setVisible(not empty)
        self.body.setVisible(not empty)
        self.page.setStretch(self.page.count() - 1, 1 if empty else 0)
        if empty:
            return
        self.facts.set_view(
            bm.facts(hub.sheet_data, hub.state), bm.cars(hub.state, hub.gaps.trend)
        )
        self.ask.set_note(self._unheard_text or bm.off_note(hub.status))
        self._follow(view, calls)
        self._show_story()

    def _starting(self, view: dict) -> None:
        """The empty screen while something is already on its way."""
        live = bool((self.hub.live or {}).get("running"))
        replay = bool((self.hub.replay or {}).get("running"))
        if live:
            view["head"] = "Waiting for iRacing"
            view["sub"] = "The race shows up here once you are in the car."
        elif replay:
            view["head"], view["sub"] = "Starting the replay", ""
        self.live_button.setText("Stop waiting" if live else "Go live")
        self.live_button.setEnabled(not replay)
        self.replay_button.setEnabled(not live and not replay)

    def _follow(self, view: dict, calls: list[Call]) -> None:
        """Choose the row the instruction is about, unless the driver chose one this lap."""
        topic = (view["kind"], view["head"])
        if topic == self._topic:
            return
        self._topic = topic
        if self.hub.lap() == self._picked_lap:
            return
        subject = sm.FUEL if view["kind"] == "stop" else None
        if view["kind"] == "driving":
            found = next(
                (t for t in sm.topics(self.hub.sheet_data, calls)
                 if t["call"].id == view["call_id"]), None,
            )
            subject = found["subject"] if found else None
        if subject and self.sheet.row(subject) is not None:
            self.sheet.set_selected(subject)
            self._cell = None

    def _show_story(self) -> None:
        row = self.sheet.row()
        self.story.set_story(row, self.hub.rounds(row["id"]) if row else [])
        screens = getattr(self.window(), "screens", {})
        self.corner_button.setVisible(
            bool(row) and row["kind"] in ("corner", "run") and "corner" in screens
        )
