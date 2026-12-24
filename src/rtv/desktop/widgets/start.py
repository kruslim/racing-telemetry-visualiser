"""Replay a race or go live: the controls that start a session, in one window.

They are needed once, before the race, so they are not on the Race screen: its empty state
and the "More" menu open this. Starting a replay with the AI voices on goes through the
Kimi quota question first; the screen that opens this does that.
"""

from __future__ import annotations

from PySide6.QtCore import Signal
from PySide6.QtWidgets import (
    QButtonGroup,
    QComboBox,
    QDialog,
    QFrame,
    QHBoxLayout,
    QProgressBar,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from ..model.format import thousands
from ..theme import palette as pl
from .common import label

SPEEDS = ((1.0, "1x"), (2.0, "2x"), (4.0, "4x"), (8.0, "8x"), (0.0, "Fastest"))
NO_SESSIONS = "No recorded races yet"


class StartDialog(QDialog):
    start_replay = Signal(str, float)
    stop_replay = Signal()
    start_live = Signal()
    stop_live = Signal()

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.setWindowTitle("Replay or go live")
        self.setMinimumWidth(560)
        self._live_running = False
        self._running = False
        layout = QVBoxLayout(self)
        layout.setContentsMargins(pl.EDGE, 20, pl.EDGE, 20)
        layout.setSpacing(10)

        layout.addWidget(label("Replay a race", "title"))
        self.about = label("The pit wall works as it would in the race.", "quiet", wrap=True)
        layout.addWidget(self.about)
        self.sessions = QComboBox()
        self.sessions.setAccessibleName("Race to replay")
        self.sessions.setSizeAdjustPolicy(
            QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon
        )
        layout.addWidget(self.sessions)
        row = QHBoxLayout()
        row.setSpacing(4)
        row.addWidget(label("Speed", "quiet"))
        row.addSpacing(8)
        self.speed_group = QButtonGroup(self)
        for i, (value, text) in enumerate(SPEEDS):
            button = QPushButton(text)
            button.setCheckable(True)
            button.setProperty("role", "tab")
            button.setProperty("speed", value)
            button.setAccessibleName(f"Replay speed {text}")
            self.speed_group.addButton(button, i)
            row.addWidget(button)
        self.speed_group.button(1).setChecked(True)
        row.addStretch(1)
        self.replay = QPushButton("Start the replay")
        row.addWidget(self.replay)
        layout.addLayout(row)
        self.progress = QProgressBar()
        self.progress.setTextVisible(False)
        self.progress.setRange(0, 1000)
        self.progress.hide()
        layout.addWidget(self.progress)
        self.progress_text = label("", "small", wrap=True)
        self.progress_text.hide()
        layout.addWidget(self.progress_text)

        layout.addSpacing(8)
        rule = QFrame()
        rule.setObjectName("rule")
        layout.addWidget(rule)
        layout.addSpacing(8)
        layout.addWidget(label("Go live", "title"))
        row = QHBoxLayout()
        self.live_text = label("", "quiet", wrap=True)
        row.addWidget(self.live_text, 1)
        self.live = QPushButton()
        row.addWidget(self.live)
        layout.addLayout(row)

        self.replay.clicked.connect(self._replay)
        self.live.clicked.connect(self._live)
        self.set_sessions([])
        self.set_status(None, None)

    def set_sessions(self, sessions: list[dict]) -> None:
        current = self.sessions.currentData()
        self.sessions.clear()
        for s in sessions:
            name = s.get("track_name") or s.get("label") or s.get("kind") or "Unknown track"
            when = (s.get("started_at") or "")[:16].replace("T", " ")
            self.sessions.addItem(", ".join(p for p in (name, when) if p), s.get("session_id"))
        if not sessions:
            self.sessions.addItem(NO_SESSIONS, None)
        elif current:
            self.sessions.setCurrentIndex(max(0, self.sessions.findData(current)))
        self._enable()

    def speed(self) -> float:
        button = self.speed_group.checkedButton()
        return float(button.property("speed")) if button else 1.0

    def _replay(self) -> None:
        if self._running:
            self.stop_replay.emit()
        elif self.sessions.currentData():
            self.start_replay.emit(self.sessions.currentData(), self.speed())

    def _live(self) -> None:
        (self.stop_live if self._live_running else self.start_live).emit()

    def _enable(self) -> None:
        ready = self.sessions.currentData() is not None and not self._live_running
        self.replay.setEnabled(self._running or ready)
        self.sessions.setEnabled(ready and not self._running)
        for button in self.speed_group.buttons():
            button.setEnabled(ready and not self._running)
        self.live.setEnabled(not self._running)

    def set_status(self, replay: dict | None, live: dict | None) -> None:
        """``GET /replay/status`` and ``GET /live/status``."""
        replay, live = replay or {}, live or {}
        self._running = bool(replay.get("running"))
        self._live_running = bool(live.get("running"))
        total, frames = replay.get("total") or 0, replay.get("frames") or 0
        self.progress.setVisible(self._running)
        self.progress.setValue(int(frames / total * 1000) if total else 0)
        text = ""
        if self._running and total:
            text = f"{thousands(frames)} of {thousands(total)} frames replayed"
        elif replay.get("error"):
            text = f"The replay failed: {replay['error']}"
        elif replay.get("finished"):
            text = "The replay is finished."
        self.progress_text.setText(text)
        self.progress_text.setVisible(bool(text))
        self.replay.setText("Stop the replay" if self._running else "Start the replay")
        self.live.setText("Stop" if self._live_running else "Go live")
        self.live.setAccessibleName(
            "Stop reading from iRacing" if self._live_running else "Start reading from iRacing"
        )
        if self._live_running:
            state = live.get("state")
            self.live_text.setText(
                f"Reading from iRacing ({state})." if state else "Waiting for iRacing."
            )
        elif self._running:
            self.live_text.setText("Stop the replay first.")
        else:
            self.live_text.setText("Reads from iRacing while you drive on this computer.")
        self._enable()
