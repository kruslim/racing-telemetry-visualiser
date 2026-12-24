"""One corner: what did I do there, and what do I do next time?

It opens on one part of the track and one lap (``open_corner``) and draws the server's study
of it (``GET /sessions/{id}/corner-study``): the cause in the headline, both laps' speed,
brake and throttle on one axis, the advice, where it is on the track, and the slowest speed
on every lap. Any corner or run of the race sheet works, and any lap of the race.

The onboard video, when the session has one, shows the frame at the chart's cursor and plays
through the corner in step with it.
"""

from __future__ import annotations

import os
import time

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import (
    QDialog,
    QDoubleSpinBox,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QMenu,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from ..model import corner as model
from ..model import sheet as race_sheet
from ..model import vision
from ..model.after import lap_to_open
from ..theme import palette as pl
from ..widgets.common import label
from ..widgets.corner import CornerChart, LapStrip, TrackOutline
from .hub import Hub

MAX_WIDTH = 1440
FRAME_WIDTH = 640
PLAY_MS = 60
VIDEO_FILTER = "Video (*.mp4 *.mkv *.mov *.webm *.avi *.m4v)"
READING_HINT = "Move over the chart to read both laps."


def add_video(api, session_id: str, path: str, embedded: bool, ok, err, progress=None) -> None:
    """Register an onboard video: by path on the server's own machine, else uploaded."""
    if embedded:
        api.post(f"/sessions/{session_id}/videos", {"path": path}, ok=ok, err=err)
    else:
        api.upload(
            f"/sessions/{session_id}/videos/upload",
            path,
            {"filename": os.path.basename(path)},
            ok=ok,
            err=err,
            progress=progress,
        )


class FrameLabel(QLabel):
    """A 16:9 picture as wide as its column."""

    def __init__(self) -> None:
        super().__init__()
        self._pixmap: QPixmap | None = None
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        policy = QSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self.setSizePolicy(policy)
        self.setAccessibleName("Onboard frame")

    def set_jpeg(self, jpeg: bytes) -> bool:
        pixmap = QPixmap()
        if not pixmap.loadFromData(jpeg):
            return False
        self._pixmap = pixmap
        self._fit()
        return True

    def _fit(self) -> None:
        self.setFixedHeight(round(self.width() * 9 / 16))
        if self._pixmap is not None:
            self.setPixmap(self._pixmap.scaled(
                self.size(), Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.SmoothTransformation,
            ))

    def resizeEvent(self, event) -> None:  # noqa: N802 - Qt API
        super().resizeEvent(event)
        if event.size().width() != event.oldSize().width():
            self._fit()


class LineUpDialog(QDialog):
    """Say at which second of the video one lap starts; everything else follows from it."""

    def __init__(self, api, session_id: str, video: dict, lap: int, parent: QWidget | None = None):
        super().__init__(parent)
        self.api, self.session_id, self.video = api, session_id, video
        self.setWindowTitle("Line up the video")
        self.setMinimumWidth(560)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 20, 24, 20)
        layout.setSpacing(12)
        layout.addWidget(label("Find the frame where you cross the line", "title"))
        layout.addWidget(label("Pick a lap, then change the time until the picture shows the car "
                               "crossing the start and finish line at the start of it.",
                               "quiet", wrap=True))
        self.frame = FrameLabel()
        layout.addWidget(self.frame)
        row = QHBoxLayout()
        row.setSpacing(10)
        self.lap = QSpinBox()
        self.lap.setRange(1, 999)
        self.lap.setValue(lap)
        self.lap.setAccessibleName("Lap that starts here")
        self.time = QDoubleSpinBox()
        self.time.setRange(0.0, float(video.get("duration_s") or 36000.0))
        self.time.setDecimals(2)
        self.time.setSingleStep(0.1)
        self.time.setSuffix(" s")
        self.time.setAccessibleName("Time in the video")
        for text, box in (("Lap", self.lap), ("starts at", self.time)):
            row.addWidget(label(text))
            row.addWidget(box)
        row.addStretch(1)
        layout.addLayout(row)
        self.problem = label("", "problem", wrap=True)
        self.problem.hide()
        layout.addWidget(self.problem)
        buttons = QHBoxLayout()
        buttons.addStretch(1)
        cancel = QPushButton("Cancel")
        cancel.clicked.connect(self.reject)
        done = QPushButton("This is the start of the lap")
        done.setProperty("role", "say")
        done.setDefault(True)
        done.clicked.connect(self.accept)
        buttons.addWidget(cancel)
        buttons.addWidget(done)
        layout.addLayout(buttons)
        self._wait = QTimer(self)
        self._wait.setSingleShot(True)
        self._wait.setInterval(200)
        self._wait.timeout.connect(self._preview)
        self.time.valueChanged.connect(lambda _v: self._wait.start())
        self._preview()

    def _preview(self) -> None:
        self.api.get_bytes(
            f"/sessions/{self.session_id}/videos/{self.video['video_id']}/frame",
            {"video_time": round(self.time.value(), 3), "width": FRAME_WIDTH},
            ok=lambda jpeg: (self.frame.set_jpeg(jpeg), self.problem.hide()),
            err=lambda _s, d: (self.problem.setText(f"No picture: {d}"), self.problem.show()),
            key="corner-line-up",
        )

    def answer(self) -> dict:
        return {"lap_starts": [{"lap": self.lap.value(), "video_time": self.time.value()}]}


class VideoCard(QFrame):
    """The onboard video of the lap shown: one frame, Play, or how to get one."""

    def __init__(self, view: CornerView):
        super().__init__()
        self.view = view
        self.api = view.api
        self.setObjectName("sheet")
        self.session_id: str | None = None
        self.video: dict | None = None
        self.state = "none"
        self._asking = False
        self._next: float | None = None
        self._started = 0.0
        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 16, 20, 16)
        layout.setSpacing(8)
        layout.addWidget(label("Onboard video", "strong"))
        self.frame = FrameLabel()
        layout.addWidget(self.frame)
        self.text = label("", "quiet", wrap=True)
        layout.addWidget(self.text)
        self.button = QPushButton()
        self.button.clicked.connect(self._press)
        layout.addWidget(self.button, 0, Qt.AlignmentFlag.AlignLeft)
        self._timer = QTimer(self)
        self._timer.setInterval(PLAY_MS)
        self._timer.timeout.connect(self._tick)

    def load(self, session_id: str, prefer: str | None = None) -> None:
        if session_id == self.session_id and prefer is None:
            return
        self.session_id = session_id
        self.video = None

        def ok(data) -> None:
            if session_id == self.session_id:
                self.video = vision.pick_video((data or {}).get("videos") or [], prefer)
                self.render()

        self.api.get(f"/sessions/{session_id}/videos", ok=ok, err=lambda *_: self.render(),
                     key="corner-videos")

    # ---- drawing ---------------------------------------------------------------
    def render(self) -> None:
        self.stop()
        study = self.view.study
        self.state, text = model.video_state(self.video, study)
        ready = self.state == "ready"
        self.frame.setVisible(ready)
        self.text.setText(text)
        self.text.setVisible(bool(text))
        self.button.setText(
            {"none": "Add a video", "unsynced": "Line it up", "ready": "Play"}.get(self.state, "")
        )
        self.button.setVisible(self.state != "outside")
        if ready:
            xs = study["x_m"]
            self.show_index(min(range(len(xs)), key=lambda i: abs(xs[i])))

    def show_index(self, index: int | None) -> None:
        clock_ = (self.view.study or {}).get("clock") or []
        if self.state == "ready" and index is not None and index < len(clock_):
            self._show(clock_[index])

    def _show(self, session_time: float) -> None:
        """Ask for one frame at a time; while waiting, only the newest wish is kept."""
        if self._asking:
            self._next = session_time
            return
        at = vision.to_video(self.video, session_time)
        if at is None:
            return
        self._asking = True

        def done() -> None:
            self._asking = False
            wish, self._next = self._next, None
            if wish is not None and self.state == "ready":
                self._show(wish)

        def ok(jpeg: bytes) -> None:
            self.frame.set_jpeg(jpeg)
            self.text.hide()
            done()

        def err(_status, detail) -> None:
            self.text.setText(f"No picture: {detail}")
            self.text.show()
            done()

        self.api.get_bytes(
            f"/sessions/{self.session_id}/videos/{self.video['video_id']}/frame",
            {"video_time": round(at, 3), "width": FRAME_WIDTH}, ok=ok, err=err,
        )

    # ---- playing ---------------------------------------------------------------
    @property
    def playing(self) -> bool:
        return self._timer.isActive()

    def stop(self) -> None:
        self._timer.stop()
        if self.state == "ready":
            self.button.setText("Play")

    def _tick(self) -> None:
        study = self.view.study
        now = study["clock"][0] + time.monotonic() - self._started
        index = model.index_at(study, now)
        if index is None:
            self.stop()
            return
        self.view.chart.set_cursor(index)

    # ---- the button --------------------------------------------------------------
    def _press(self) -> None:
        if self.state == "none":
            self._add()
        elif self.state == "unsynced":
            self._line_up()
        elif self.playing:
            self.stop()
        else:
            self._started = time.monotonic()
            self._timer.start()
            self.button.setText("Stop")

    def _add(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self, "Add an onboard video of this race", os.path.expanduser("~/Videos"),
            VIDEO_FILTER,
        )
        if not path:
            return
        session_id = self.session_id
        self.text.setText(f"Adding {os.path.basename(path)}")

        def ok(video) -> None:
            if session_id == self.session_id:
                self.load(session_id, (video or {}).get("video_id") or "")

        add_video(
            self.api, session_id, path, self.view.embedded, ok,
            lambda _s, d: self.text.setText(f"Could not add the video: {d}"),
            lambda sent, total: self.text.setText(
                f"Uploading the video: {round(100 * sent / total) if total else 0}%"
            ),
        )

    def _line_up(self) -> None:
        dialog = LineUpDialog(self.api, self.session_id, self.video, self.view.study["lap"], self)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return

        def ok(video) -> None:
            self.video = video
            self.render()

        self.api.put(
            f"/sessions/{self.session_id}/videos/{self.video['video_id']}/sync", dialog.answer(),
            ok=ok, err=lambda _s, d: self.text.setText(f"Could not line it up: {d}"),
        )


class CornerView(QWidget):
    back = Signal()

    def __init__(self, hub: Hub, parent: QWidget | None = None, *, embedded: bool = True):
        super().__init__(parent)
        self.hub = hub
        self.api = hub.api
        self.embedded = embedded
        self.source: dict = {}
        self.segment_id: str | None = None
        self.study: dict | None = None
        self.sheet: dict | None = None

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        outer.addWidget(scroll)
        page = QWidget()
        page.setMaximumWidth(MAX_WIDTH)
        wrap = QWidget()
        centre = QHBoxLayout(wrap)
        centre.setContentsMargins(0, 0, 0, 0)
        centre.addStretch(1)
        centre.addWidget(page, 1000)
        centre.addStretch(1)
        scroll.setWidget(wrap)
        body = QVBoxLayout(page)
        body.setContentsMargins(pl.EDGE, 14, pl.EDGE, pl.EDGE)
        body.setSpacing(20)

        top = QHBoxLayout()
        top.setSpacing(12)
        words = QVBoxLayout()
        words.setSpacing(4)
        self.title = label("", "headline", wrap=True)
        self.what = label("", "lead", wrap=True)
        words.addWidget(self.title)
        words.addWidget(self.what)
        top.addLayout(words, 1)
        self.other = QPushButton("Another corner")
        self.menu = QMenu(self.other)
        self.menu.aboutToShow.connect(self._fill_menu)
        self.other.setMenu(self.menu)
        self.back_button = QPushButton("Back")
        self.back_button.clicked.connect(self.back)
        top.addWidget(self.other, 0, Qt.AlignmentFlag.AlignTop)
        top.addWidget(self.back_button, 0, Qt.AlignmentFlag.AlignTop)
        body.addLayout(top)

        self.content = QWidget()
        content = QVBoxLayout(self.content)
        content.setContentsMargins(0, 0, 0, 0)
        content.setSpacing(pl.GAP)
        body.addWidget(self.content)
        body.addStretch(1)
        columns = QHBoxLayout()
        columns.setSpacing(pl.GAP)
        content.addLayout(columns)

        card, inside = _card("Speed, km/h, with brake and throttle below")
        self.chart = CornerChart()
        inside.addWidget(self.chart)
        self.reading = label(READING_HINT, "quiet", wrap=True)
        inside.addWidget(self.reading)
        inside.addStretch(1)
        columns.addWidget(card, 3)

        side = QVBoxLayout()
        side.setSpacing(pl.GAP)
        card, inside = _card("")
        self.map = TrackOutline()
        inside.addWidget(self.map, 1)
        side.addWidget(card, 1)
        self.advice = QFrame()
        self.advice.setObjectName("note")
        inside = QVBoxLayout(self.advice)
        inside.setContentsMargins(20, 16, 20, 16)
        inside.setSpacing(4)
        inside.addWidget(label("Next time", "strong"))
        self.next = label("", "lead", wrap=True)
        inside.addWidget(self.next)
        side.addWidget(self.advice)
        self.video = VideoCard(self)
        side.addWidget(self.video)
        columns.addLayout(side, 1)

        card, inside = _card("Slowest speed on each lap, km/h")
        self.strip = LapStrip()
        inside.addWidget(self.strip)
        content.addWidget(card)

        self.chart.cursor_moved.connect(self._cursor)
        self.strip.lap_picked.connect(self._pick_lap)
        self._message("No corner chosen", "Open one from the race sheet.")

    # ---- opening -----------------------------------------------------------------
    def call_source(self) -> dict:
        """The race this corner is from: what the opening screen's ``call_source()`` said."""
        return self.source

    def open_corner(self, segment_id: str, lap: int | None = None, source: dict | None = None
                    ) -> None:
        """Show one part of the track. ``source`` is the opening screen's ``call_source()``."""
        if source is not None:
            self.source = source
            self.sheet = race_sheet.build(source.get("sheet"), source.get("calls"))
        self.segment_id = segment_id
        session_id = self.source.get("session_id")
        if not session_id:
            self._message("No race to look at yet", "")
            return
        same = (self.study or {}).get("segment", {}).get("id") == segment_id
        if not same or source is not None:
            self._message("Looking at the corner", "")
        self.video.load(session_id)

        def ok(study) -> None:
            self.study = study
            self.render()

        self.api.get(
            f"/sessions/{session_id}/corner-study",
            {"segment": segment_id, "lap": lap, "run": self.source.get("run_id")},
            ok=ok,
            err=lambda _s, d: self._message("Nothing to show for this corner", str(d)),
            key="corner-study",
        )

    def _message(self, title: str, text: str) -> None:
        self.video.stop()
        self.study = None
        self.title.setText(title)
        self.what.setText(text)
        self.content.hide()

    def _segments(self) -> list[dict]:
        return (self.source.get("sheet") or {}).get("segments") or []

    def _row(self) -> dict | None:
        rows = (self.sheet or {}).get("rows") or []
        return next((r for r in rows if r["id"] == self.segment_id), None)

    def _fill_menu(self) -> None:
        self.menu.clear()
        for s in self._segments():
            action = self.menu.addAction(race_sheet.segment_name(s))
            action.setCheckable(True)
            action.setChecked(s["id"] == self.segment_id)
            action.triggered.connect(lambda _=False, i=s["id"]: self._pick_segment(i))

    def _pick_segment(self, segment_id: str) -> None:
        self.open_corner(segment_id, lap_to_open(
            self.source.get("sheet"), self.source.get("calls"), segment_id
        ))

    def _pick_lap(self, lap: int) -> None:
        if self.segment_id is not None:
            self.open_corner(self.segment_id, lap)

    # ---- drawing -----------------------------------------------------------------
    def render(self) -> None:
        study = self.study
        self.content.show()
        title, what = model.words(study, self._row())
        self.title.setText(title)
        self.what.setText(what)
        self.next.setText(study["next"])
        self.chart.set_study(study)
        self.reading.setText(READING_HINT)
        self.map.set_track(study["map"], study["segment"], study["name"])
        self.strip.set_bars(model.lap_bars(study, self._row()))
        self.video.render()

    def _cursor(self, index: int | None) -> None:
        if self.study is None or index is None:
            self.reading.setText(READING_HINT)
            self.map.set_car(None)
            return
        self.reading.setText(model.reading(self.study, index))
        self.map.set_car(self.study["lap_pct"][index])
        self.video.show_index(index)

    def hideEvent(self, event) -> None:  # noqa: N802 - Qt API
        super().hideEvent(event)
        self.video.stop()


def _card(title: str) -> tuple[QFrame, QVBoxLayout]:
    card = QFrame()
    card.setObjectName("sheet")
    inside = QVBoxLayout(card)
    inside.setContentsMargins(20, 16, 20, 16)
    inside.setSpacing(8)
    if title:
        inside.addWidget(label(title, "strong"))
    return card, inside
