"""The parts of the "How a call was made" screen: step cards, arrows, the time bar.

They paint what :func:`rtv.desktop.model.loop.build` returns and decide nothing themselves.
"""

from __future__ import annotations

from html import escape

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QFontMetricsF, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import QFrame, QLabel, QSizePolicy, QVBoxLayout, QWidget

from ..theme.look import font, look
from .common import clear_layout, label

ROLES = {"text": "", "strong": "strong", "quiet": "quiet", "said": "said", "problem": "problem"}
AGAIN = "Then the car is watched again, and the next lap shows whether the call worked"


def whole(text: str) -> str:
    """``km/h`` is one word: Qt would break the line after the slash."""
    return text.replace("km/h", "km/\u2060h")


def marked(line: dict) -> QLabel:
    """A model line; the parts the check refused stand out, on ``bad``."""
    widget = label(whole(line["text"]), ROLES[line["tone"]] or None, wrap=True)
    if line.get("bold"):
        widget.setProperty("role", "saidstrong")
    if line["marks"]:
        p = look().p
        text = escape(whole(line["text"]))
        for mark in line["marks"]:
            text = text.replace(
                escape(mark),
                f'<span style="background:{p.bad};color:{p.onbad}">&nbsp;'
                f'{escape(mark).replace(" ", "&nbsp;")}&nbsp;'
                "</span>",
                1,
            )
        # Rich text only here, and every part of it is escaped above.
        widget.setTextFormat(Qt.TextFormat.RichText)
        widget.setText(text)
    return widget


class StepCard(QFrame):
    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.setObjectName("sheet")
        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 16, 14, 16)
        layout.setSpacing(8)
        self.title = label("", "place", wrap=True)
        layout.addWidget(self.title)
        self.lines = QVBoxLayout()
        self.lines.setSpacing(8)
        layout.addLayout(self.lines)
        layout.addStretch(1)
        self._step: dict | None = None

    def set_step(self, step: dict, *, force: bool = False) -> None:
        if step == self._step and not force:
            return
        self._step = step
        self.title.setText(step["title"])
        self.setAccessibleName(step["title"])
        clear_layout(self.lines)
        for item in step["lines"]:
            self.lines.addWidget(marked(item))


class Arrow(QWidget):
    """The line back over the cards: a draft sent back (above), the next lap (below)."""

    def __init__(self, *, above: bool, parent: QWidget | None = None):
        super().__init__(parent)
        self.above = above
        self.text = "" if above else AGAIN
        self.setFixedHeight(58 if above else 52)
        look().changed.connect(self.update)

    def set_text(self, text: str) -> None:
        self.text = text
        self.setAccessibleName(text)
        self.update()

    def paintEvent(self, _event) -> None:  # noqa: N802 - Qt API
        if not self.text:
            return
        p = look().p
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        ink = QColor(p.bad if self.above else p.ink)
        card = self.width() / 6
        # From the middle of one card to the middle of another.
        left, right = (2.5 * card, 3.5 * card) if self.above else (0.5 * card, 5.5 * card)
        far, near = (28.0, self.height() - 8.0) if self.above else (24.0, 8.0)
        path = QPainterPath(QPointF(right, self.height() if self.above else 0))
        path.lineTo(right, far + (10 if self.above else -10))
        path.quadTo(right, far, right - 10, far)
        path.lineTo(left + 10, far)
        path.quadTo(left, far, left, far + (10 if self.above else -10))
        path.lineTo(left, near)
        painter.setPen(QPen(ink, 3))
        painter.drawPath(path)
        tip = self.height() if self.above else 0
        head = QPainterPath(QPointF(left, tip))
        back = tip - 10 if self.above else tip + 10
        head.lineTo(left - 7, back)
        head.lineTo(left + 7, back)
        head.closeSubpath()
        painter.fillPath(head, ink)
        painter.setFont(font(15, 600))
        painter.setPen(ink)
        middle = (left + right) / 2
        box = QRectF(middle - 500, 0 if self.above else 28, 1000, 22)
        painter.drawText(box, Qt.AlignmentFlag.AlignCenter, self.text)
        painter.end()


class TimeBar(QWidget):
    """Where the seconds went, one block for each part."""

    H = 44
    GAP = 3

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.parts: list[dict] = []
        self.setFixedHeight(self.H)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        look().changed.connect(self.update)

    def set_parts(self, parts: list[dict]) -> None:
        self.parts = parts
        words = ". ".join(self._text(p) for p in parts)
        self.setAccessibleName("Where the time went")
        self.setAccessibleDescription(words)
        self.setToolTip(words)
        self.update()

    @staticmethod
    def _text(part: dict) -> str:
        return f"{part['name']}, {part['seconds']:.1f} s"

    def paintEvent(self, _event) -> None:  # noqa: N802 - Qt API
        total = sum(p["seconds"] for p in self.parts)
        if not total:
            return
        p = look().p
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setFont(font(15, 600))
        metrics = QFontMetricsF(painter.font())
        room = self.width() - self.GAP * (len(self.parts) - 1)
        x = 0.0
        for part in self.parts:
            box = QRectF(x, 0, room * part["seconds"] / total, self.H)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(p.bad if part["bad"] else p.soft))
            painter.drawRoundedRect(box, 4, 4)
            painter.setPen(QColor(p.onbad if part["bad"] else p.ink))
            inside = box.adjusted(12, 0, -8, 0)
            text = self._text(part)
            if metrics.horizontalAdvance(text) > inside.width():
                text = f"{part['seconds']:.1f} s"
            if metrics.horizontalAdvance(text) <= inside.width():
                left = Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter
                painter.drawText(inside, left, text)
            x += box.width() + self.GAP
        painter.end()


class Example(QWidget):
    """One moment of the race that stopped earlier in the loop."""

    def __init__(self, item: dict, parent: QWidget | None = None):
        super().__init__(parent)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(4)
        rule = QFrame()
        rule.setObjectName("inkrule")
        layout.addWidget(rule)
        layout.addSpacing(8)
        layout.addWidget(label(item["where"], "small", wrap=True))
        layout.addWidget(label(item["title"], "place", wrap=True))
        layout.addWidget(label(item["text"], wrap=True))
        layout.addStretch(1)
