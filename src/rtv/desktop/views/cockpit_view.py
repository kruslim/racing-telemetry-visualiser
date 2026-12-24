"""The Cockpit screen: one thing in big text, to read at a glance while driving.

What it says is decided in :mod:`rtv.desktop.model.cockpit`; this paints it, scaled to the
window. It is always dark, day or night, because it is read in front of the race. Blue is an
instruction from the pit wall, orange a problem, as everywhere in the app.
"""

from __future__ import annotations

from PySide6.QtCore import QRectF, QSize, Qt
from PySide6.QtGui import QColor, QFont, QFontMetricsF, QPainter
from PySide6.QtWidgets import QSizePolicy, QWidget

from ..model import cockpit
from ..theme.look import font
from ..theme.palette import DAY, NIGHT
from .hub import Hub

#: The size the screen was drawn at; everything below is in its pixels.
WIDTH, HEIGHT = 1280, 720
EDGE_X, EDGE_Y = 64, 56
SIZE_HEAD = 210
SIZE_SUB = 48
SIZE_LINE = 34
SIZE_LABEL = 26
SIZE_VALUE = 84
GAP = 48
RULE = 3

#: (background, text) per tone. The day blue: white on it is easier to read than on the
#: lighter night one.
COLOURS = {
    "act": (DAY.act, DAY.onact),
    "plain": (NIGHT.bg, NIGHT.ink),
    "old": (NIGHT.bg, NIGHT.mute),
}


def _fit(text: str, size: float, weight: int, width: float, *, narrow: bool) -> QFont:
    """The font for one line of ``text``: ``size``, or smaller when it would not fit."""
    wanted = font(max(int(size), 1), weight, narrow=narrow)
    wide = QFontMetricsF(wanted).horizontalAdvance(text)
    if wide > width:
        wanted.setPixelSize(max(int(size * width / wide), 1))
    return wanted


class Cockpit(QWidget):
    """The painted display. ``set_view`` takes ``model.cockpit.view``."""

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.view: dict = {}
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.setMinimumSize(320, 180)
        self.setAccessibleName("Cockpit")

    def sizeHint(self) -> QSize:  # noqa: N802 - Qt API
        return QSize(WIDTH, HEIGHT)

    def set_view(self, view: dict) -> None:
        if view == self.view:
            return
        self.view = view
        words = [view["head"], view["sub"], view["line"]]
        words += [f"{f['label']} {f['value']}" for f in view["facts"]]
        self.setAccessibleDescription(". ".join(w for w in words if w))
        self.update()

    def paintEvent(self, _event) -> None:  # noqa: N802 - Qt API
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.TextAntialiasing)
        view = self.view
        back, ink = COLOURS[view["tone"] if view else "plain"]
        painter.fillRect(self.rect(), QColor(back))
        if not view:
            return
        k = min(self.width() / WIDTH, self.height() / HEIGHT)
        left, top = EDGE_X * k, EDGE_Y * k
        width = self.width() - 2 * left
        painter.setPen(QColor(ink))

        def line(text: str, y: float, x: float, w: float, f: QFont, room: float) -> None:
            painter.setFont(f)
            flags = Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter
            painter.drawText(QRectF(x, y, w, room), flags | Qt.TextFlag.TextDontClip, text)

        room = SIZE_HEAD * 0.95 * k
        head = _fit(view["head"], SIZE_HEAD * k, 700, width, narrow=True)
        line(view["head"], top, left, width, head, room)
        y = top + room + 18 * k
        for text, size, weight in ((view["sub"], SIZE_SUB, 500), (view["line"], SIZE_LINE, 400)):
            if text:
                room = size * 1.2 * k
                line(text, y, left, width, _fit(text, size * k, weight, width, narrow=False), room)
                y += room + 8 * k

        facts = view["facts"]
        if not facts:
            return
        # Always a third of the width each, however many there are.
        column = (width - 2 * GAP * k) / 3
        values = self.height() - top - SIZE_VALUE * k
        labels = values - SIZE_LABEL * 1.4 * k
        rule = max(RULE * k, 1)
        painter.fillRect(QRectF(left, labels - 24 * k - rule, width, rule), QColor(ink))
        for i, fact in enumerate(facts):
            problem = fact["problem"] and view["tone"] == "plain"
            painter.setPen(QColor(NIGHT.bad if problem else ink))
            x = left + i * (column + GAP * k)
            f = _fit(fact["label"], SIZE_LABEL * k, 400, column, narrow=False)
            line(fact["label"], labels, x, column, f, SIZE_LABEL * 1.4 * k)
            f = _fit(fact["value"], SIZE_VALUE * k, 700, column, narrow=True)
            line(fact["value"], values, x, column, f, SIZE_VALUE * k)


class CockpitView(Cockpit):
    """The Cockpit of the live session."""

    def __init__(self, hub: Hub, parent: QWidget | None = None):
        super().__init__(parent)
        self.hub = hub
        hub.state_changed.connect(self.refresh)
        hub.calls_changed.connect(self.refresh)
        self.refresh()

    def refresh(self) -> None:
        if self.isVisible() or not self.view:
            self.set_view(cockpit.view(self.hub.state, self.hub.calls(), self.hub.now()))

    def showEvent(self, event) -> None:  # noqa: N802 - Qt API
        super().showEvent(event)
        self.refresh()
