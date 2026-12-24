"""After the race: where the time went, what to work on, and whether the pit wall helped.

They draw what ``rtv.desktop.model.after`` returns and decide nothing.

* :class:`WhereBar` the race's lost time as one bar, a block per part.
* :class:`WorkCard` one place to work on, with the way to the corner's own screen.
* :class:`HelpedTable` one line per subject the pit wall talked about.
* :class:`WrittenDebrief` the prose debrief of the run, folded away until asked for.
"""

from __future__ import annotations

from PySide6.QtCore import QEvent, QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QFontMetricsF, QPainter
from PySide6.QtWidgets import (
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QMessageBox,
    QPushButton,
    QSizePolicy,
    QToolTip,
    QVBoxLayout,
    QWidget,
)

from ..model import debrief as model
from ..theme import palette as pl
from ..theme.look import font, look
from .common import clear_layout, label

BAR_H = 68
BAR_GAP = 3
#: A block narrower than this shows no text, only its colour and a tooltip.
TEXT_W = 40


def more_button(text: str) -> QPushButton:
    """A text link, tall enough to hit."""
    b = QPushButton(text)
    b.setProperty("role", "more")
    b.setCursor(Qt.CursorShape.PointingHandCursor)
    b.setMinimumHeight(pl.HIT)
    b.setSizePolicy(QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Fixed)
    return b


class WhereBar(QWidget):
    """The lost seconds, each part as wide as what it cost."""

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.parts: list[dict] = []
        self.setFixedHeight(BAR_H)
        self.setMouseTracking(True)
        look().changed.connect(self.update)

    def set_parts(self, parts: list[dict]) -> None:
        self.parts = parts
        self.setAccessibleName("Where the time went")
        self.setAccessibleDescription(
            ", ".join(f"{p['name']} {p['value']} seconds" for p in parts)
        )
        self.update()

    def boxes(self) -> list[tuple[dict, QRectF]]:
        total = sum(p["seconds"] for p in self.parts)
        room = self.width() - BAR_GAP * (len(self.parts) - 1)
        x, out = 0.0, []
        for p in self.parts:
            w = room * p["seconds"] / total
            out.append((p, QRectF(x, 0, w, BAR_H)))
            x += w + BAR_GAP
        return out

    def paintEvent(self, _event) -> None:  # noqa: N802 - Qt API
        p = look().p
        tones = {"stop": (p.ink, p.bg), "start": (p.mute, p.bg), "bad": (p.bad, p.onbad)}
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        for part, box in self.boxes():
            fill, ink = tones[part["tone"]]
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(fill))
            painter.drawRoundedRect(box, 4, 4)
            if box.width() < TEXT_W:
                continue
            inside = box.adjusted(8, 0, -4, 0)
            name_font = font(13, 500, narrow=True)
            lines = self._wrap(part["name"], QFontMetricsF(name_font), inside.width())
            y = box.center().y() - (len(lines) * 15 + 20) / 2
            painter.setPen(QColor(ink))
            painter.setFont(name_font)
            left = Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter
            for line in lines:
                painter.drawText(QRectF(inside.x(), y, inside.width(), 15), left, line)
                y += 15
            painter.setFont(font(17, 700))
            painter.drawText(QRectF(inside.x(), y, inside.width(), 20), left, part["value"])
        painter.end()

    @staticmethod
    def _wrap(text: str, metrics: QFontMetricsF, width: float) -> list[str]:
        """The name on one line, or on two; what still does not fit is cut."""
        if metrics.horizontalAdvance(text) <= width:
            return [text]
        words = text.split()
        first = words.pop(0)
        while words and metrics.horizontalAdvance(f"{first} {words[0]}") <= width:
            first += f" {words.pop(0)}"
        lines = [first, " ".join(words)] if words else [first]
        return [metrics.elidedText(x, Qt.TextElideMode.ElideRight, width) for x in lines]

    def event(self, event) -> bool:
        if event.type() == QEvent.Type.ToolTip:
            hit = next((p for p, b in self.boxes() if b.contains(QPointF(event.pos()))), None)
            QToolTip.showText(
                event.globalPos(), f"{hit['name']}: {hit['value']} s" if hit else "", self
            )
            return True
        return super().event(event)


class WorkCard(QFrame):
    """One place to work on: its name, what it cost and what kind of loss it was."""

    opened = Signal(str)  # the segment id

    def __init__(self, card: dict, parent: QWidget | None = None):
        super().__init__(parent)
        self.setObjectName("sheet")
        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 18, 20, 10)
        layout.setSpacing(6)
        top = QHBoxLayout()
        top.setSpacing(12)
        self.name = label(card["name"], "title", wrap=True)
        self.cost = label(card["cost"], "cost")
        top.addWidget(self.name, 1)
        top.addWidget(self.cost, 0, Qt.AlignmentFlag.AlignTop)
        layout.addLayout(top)
        self.text = label(card["text"], wrap=True)
        layout.addWidget(self.text)
        layout.addStretch(1)
        self.link = more_button("See what happened there")
        self.link.setAccessibleName(f"See what happened at {card['name']}")
        self.link.clicked.connect(lambda: self.opened.emit(card["id"]))
        layout.addWidget(self.link)


class HelpedTable(QWidget):
    """Subject, how often it was told, what happened next, verdict."""

    COLUMNS = (("Subject", 20), ("Told", 14), ("What happened next", 42), ("Verdict", 24))

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.grid = QGridLayout(self)
        self.grid.setContentsMargins(0, 0, 0, 0)
        self.grid.setHorizontalSpacing(12)
        self.grid.setVerticalSpacing(0)
        for i, (_name, stretch) in enumerate(self.COLUMNS):
            self.grid.setColumnStretch(i, stretch)

    def set_rows(self, rows: list[dict]) -> None:
        clear_layout(self.grid)
        self.setVisible(bool(rows))
        if not rows:
            return
        for i, (name, _stretch) in enumerate(self.COLUMNS):
            self.grid.addWidget(label(name, "quiet"), 0, i)
        for n, row in enumerate(rows):
            line = QFrame()
            line.setObjectName("rule")
            self.grid.addWidget(line, 2 * n + 1, 0, 1, len(self.COLUMNS))
            what = row["what"] + ("" if row["what"].endswith(".") else ".")
            cells = (
                label(row["name"], "strong", wrap=True),
                label(row["told_text"]),
                label(what, wrap=True),
                label(row["verdict"], "problem" if row["tone"] == "bad" else
                      "quiet" if row["tone"] == "muted" else "strong"),
            )
            for i, cell in enumerate(cells):
                cell.setContentsMargins(0, 11, 0, 11)
                self.grid.addWidget(cell, 2 * n + 2, i, Qt.AlignmentFlag.AlignTop)


class WrittenDebrief(QFrame):
    """The written debrief of the run (``GET /sessions/{id}/debrief``), checked section by
    section. Each lap or corner it names is a link; writing it again asks first, because it
    calls Kimi."""

    ref_clicked = Signal(dict)  # {kind: lap | corner, lap, corner}
    regenerate_clicked = Signal()

    def __init__(self, parent: QWidget | None = None, *, confirm=None):
        super().__init__(parent)
        self.setObjectName("sheet")
        #: () -> bool; the confirmation dialog, replaceable in tests.
        self.confirm = confirm or self._confirm
        self.names: dict[str, str] = {}
        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 18, 20, 18)
        layout.setSpacing(8)
        top = QHBoxLayout()
        top.addWidget(label("The written debrief", "title"))
        top.addStretch(1)
        self.regen = QPushButton("Write it again")
        self.regen.setToolTip(model.REGENERATE_TEXT)
        self.regen.setAccessibleName("Write the debrief again (calls Kimi)")
        self.regen.clicked.connect(lambda: self.confirm() and self.regenerate_clicked.emit())
        top.addWidget(self.regen)
        layout.addLayout(top)
        self.note = label("", "quiet", wrap=True)
        layout.addWidget(self.note)
        self.sections = QVBoxLayout()
        self.sections.setSpacing(16)
        layout.addLayout(self.sections)
        self.set_debrief(None, None)

    def _confirm(self) -> bool:
        box = QMessageBox(self)
        box.setWindowTitle("Write the debrief again?")
        box.setText(model.REGENERATE_TEXT)
        go = box.addButton("Write it again", QMessageBox.ButtonRole.AcceptRole)
        box.setDefaultButton(box.addButton(QMessageBox.StandardButton.Cancel))
        box.exec()
        return box.clickedButton() is go

    def set_busy(self, text: str) -> None:
        self.note.setText(text)
        self.note.show()
        self.regen.setEnabled(False)

    def set_debrief(
        self, doc: dict | None, run_id: str | None, names: dict[str, str] | None = None
    ) -> None:
        """``names`` turns a corner label into the name a driver knows."""
        self.names = names or {}
        self.regen.setEnabled(bool(run_id))
        self.regen.setText("Write it again" if doc else "Write it now")
        clear_layout(self.sections)
        if not doc:
            text = (
                "None for this race yet. One is written when a race with the pit wall on ends."
                if run_id else "The pit wall has not been on for this race, so there is none."
            )
        else:
            text = model.header(doc)["note"]
        self.note.setText(text)
        self.note.setVisible(bool(text))
        for sec in model.section_rows(doc):
            self.sections.addLayout(self._section(sec))

    def _section(self, sec: dict) -> QVBoxLayout:
        box = QVBoxLayout()
        box.setSpacing(4)
        box.addWidget(label(sec["title"], "strong"))
        kept = sec["status"] in ("ok", "repaired")
        if sec["body"]:
            box.addWidget(label(sec["body"], None if kept else "quiet", wrap=True))
        self._refs(box, sec["refs"])
        for item in sec["items"]:
            box.addWidget(label(item["text"], wrap=True))
            self._refs(box, item["refs"])
        return box

    def _refs(self, box: QVBoxLayout, refs: list[dict]) -> None:
        if not refs:
            return
        row = QHBoxLayout()
        row.setSpacing(16)
        for ref in refs:
            corner = ref["kind"] == "corner"
            text = self.names.get(ref["corner"], ref["text"]) if corner else ref["text"]
            b = more_button(text)
            b.setAccessibleName(f"Open {text}")
            b.clicked.connect(lambda _=False, r=ref: self.ref_clicked.emit(r))
            row.addWidget(b)
        row.addStretch(1)
        box.addLayout(row)
