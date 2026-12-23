"""The Debrief screen's widgets: the board (December 2026 redesign) and the written debrief.

The board answers "what do I work on?": ``ResultHeader`` (P10 → P5, best and typical lap,
the stop, incidents), three ``FocusCard`` s, ``LapBars`` (seconds off your best per lap,
a dot for a lap with an off; click a lap to compare it), ``PitwallCard`` and
``CornerTable`` (the lap pair on screen, worst corner first). They paint
``rtv.desktop.model.debrief``'s board helpers and decide nothing.

``DebriefPanel`` is the written debrief (stage 09 part B) of the selected run.

Paints ``rtv.desktop.model.debrief``; it decides nothing. Each lap or corner the debrief
names is a link button: ``ref_clicked`` carries ``{kind, lap, corner}`` and the review opens
that lap in its lap analysis (and highlights the corner's window). ``regenerate_clicked``
fires only after the operator confirmed the dialog that says Kimi will be called.
"""

from __future__ import annotations

from PySide6.QtCore import QRectF, QSize, Qt, Signal
from PySide6.QtGui import QColor, QFont, QPainter, QPen
from PySide6.QtWidgets import (
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QPushButton,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from ..model import debrief as model
from ..theme import tokens as t
from .common import KeyValue, Panel, clear_layout, label, mono_font

TONE = {"good": t.GOOD, "warn": t.SEVERITY["advisory"], "muted": t.MUTED}


def _ref_button(ref: dict, emit) -> QPushButton:
    b = QPushButton(ref["text"])
    b.setFlat(True)
    b.setProperty("role", "link")
    b.setAccessibleName(f"Open {ref['text']} in the lap analysis")
    b.setToolTip("Open in the lap analysis")
    b.clicked.connect(lambda _c=False, r=ref: emit(r))
    return b


class DebriefPanel(Panel):
    ref_clicked = Signal(dict)
    regenerate_clicked = Signal()

    def __init__(self, parent: QWidget | None = None, *, confirm=None):
        super().__init__("Debrief", parent)
        #: () -> bool; the confirmation dialog, replaceable in tests.
        self.confirm = confirm or self._confirm
        self.regen = QPushButton("Regenerate…")
        self.regen.setAccessibleName("Regenerate the debrief (calls Kimi)")
        self.regen.setToolTip(model.REGENERATE_TEXT)
        self.regen.clicked.connect(self._regenerate)
        self.header.addWidget(self.regen)
        self.note = label("", "muted", wrap=True)
        self.body.addWidget(self.note)
        self.result_box = QFrame()
        self.result_box.setObjectName("inset")
        self.result_grid = QGridLayout(self.result_box)
        self.body.addWidget(self.result_box)
        self.losses = QVBoxLayout()
        self.losses.setSpacing(4)
        self.body.addLayout(self.losses)
        self.sections = QVBoxLayout()
        self.sections.setSpacing(10)
        self.body.addLayout(self.sections)
        self.doc: dict | None = None
        self.set_debrief(None, None)

    def _confirm(self) -> bool:
        box = QMessageBox(self)
        box.setWindowTitle("Regenerate the debrief?")
        box.setText("Regenerate the debrief? This calls Kimi.")
        box.setInformativeText(model.REGENERATE_TEXT)
        box.setStandardButtons(QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel)
        return box.exec() == QMessageBox.StandardButton.Yes

    def _regenerate(self) -> None:
        if self.confirm():
            self.regenerate_clicked.emit()

    def set_busy(self, text: str) -> None:
        self.meta.setText(text)
        self.regen.setEnabled(False)

    def set_debrief(self, doc: dict | None, run_id: str | None) -> None:
        self.doc = doc
        self.regen.setEnabled(bool(run_id))
        clear_layout(self.result_grid)
        clear_layout(self.losses)
        clear_layout(self.sections)
        if not doc:
            self.meta.setText("")
            self.note.setText(model.empty_text(run_id))
            self.result_box.hide()
            return
        head = model.header(doc)
        self.meta.setText(head["meta"])
        self.note.setText(head["note"])
        self.note.setVisible(bool(head["note"]))
        self.result_box.show()
        for i, (key, value) in enumerate(model.result_rows(doc)):
            kv = KeyValue(key)
            kv.set(value)
            self.result_grid.addWidget(kv, i // 5, i % 5)
        rows = model.loss_rows(doc)
        if rows:
            self.losses.addWidget(label("RECURRING LOSSES (LAYER 1)", "label"))
        for row in rows:
            line = QHBoxLayout()
            ref = {"kind": "corner", "corner": row["corner"], "lap": row["lap"],
                   "text": row["title"]}
            line.addWidget(_ref_button(ref, self.ref_clicked.emit))
            line.addWidget(label(row["text"], "soft"), 1)
            if row["why"]:
                line.addWidget(label(row["why"], "muted"))
            self.losses.addLayout(line)
        for sec in model.section_rows(doc):
            box = QVBoxLayout()
            top = QHBoxLayout()
            top.addWidget(label(sec["title"].upper(), "label"))
            top.addWidget(label(sec["badge"], color=TONE.get(sec["tone"])))
            top.addStretch(1)
            box.addLayout(top)
            if sec["body"]:
                box.addWidget(label(sec["body"], "soft" if sec["status"] in {"ok", "repaired"}
                                    else "muted", wrap=True))
            self._refs(box, sec["refs"])
            for item in sec["items"]:
                box.addWidget(label("• " + item["text"], wrap=True))
                self._refs(box, item["refs"])
            self.sections.addLayout(box)

    def _refs(self, box: QVBoxLayout, refs: list[dict]) -> None:
        if not refs:
            return
        line = QHBoxLayout()
        line.setSpacing(4)
        for ref in refs:
            line.addWidget(_ref_button(ref, self.ref_clicked.emit))
        line.addStretch(1)
        box.addLayout(line)


# --- the Debrief board --------------------------------------------------------------


def _figure(key: str, value_role_size: int = 30) -> tuple[QWidget, QLabel, QLabel]:
    """A header figure: small caps key over a big mono value and a small note."""
    box = QWidget()
    col = QVBoxLayout(box)
    col.setContentsMargins(0, 0, 0, 0)
    col.setSpacing(2)
    col.addWidget(label(key.upper(), "label"))
    row = QHBoxLayout()
    row.setSpacing(10)
    value = label("", size=value_role_size, bold=True, mono=True)
    note = label("", "muted", mono=True, size=13)
    row.addWidget(value)
    row.addWidget(note, 0, Qt.AlignmentFlag.AlignBottom)
    row.addStretch(1)
    col.addLayout(row)
    return box, value, note


class ResultHeader(QWidget):
    """RESULT · BEST LAP · TYPICAL LAP · STOP · INCIDENTS, and laps / track on the right."""

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        row = QHBoxLayout(self)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(40)
        box, self.result, _ = _figure("Result", 38)
        row.addWidget(box)
        box, self.best, self.best_lap = _figure("Best lap")
        self.best.setStyleSheet(self.best.styleSheet() + f" color: {t.AGENT['strategist']};")
        row.addWidget(box)
        box, self.typical, _ = _figure("Typical lap")
        box.setToolTip("Your median clean lap")
        row.addWidget(box)
        box, self.stop, self.fuel = _figure("Stop")
        row.addWidget(box)
        box, self.incidents, self.offs = _figure("Incidents")
        self.incidents.setStyleSheet(self.incidents.styleSheet() + f" color: {t.WARN};")
        row.addWidget(box)
        row.addStretch(1)
        right = QVBoxLayout()
        right.setSpacing(2)
        self.laps = label("", "soft")
        self.where = label("", "muted")
        for w in (self.laps, self.where):
            w.setAlignment(Qt.AlignmentFlag.AlignRight)
            right.addWidget(w)
        row.addLayout(right)

    def set_header(self, h: dict) -> None:
        self.result.setText(h["result"])
        self.best.setText(h["best"])
        self.best_lap.setText(h["best_lap"])
        self.typical.setText(h["typical"])
        self.stop.setText(h["stop"])
        self.fuel.setText(h["stop_fuel"])
        self.incidents.setText(h["incidents"])
        self.offs.setText(h["offs"])
        self.laps.setText(h["laps"])
        self.where.setText(h["where"])


class FocusCard(QFrame):
    """One of the three things to work on."""

    ref_clicked = Signal(dict)

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.setObjectName("panel")
        col = QVBoxLayout(self)
        col.setContentsMargins(18, 16, 18, 16)
        col.setSpacing(8)
        top = QHBoxLayout()
        self.rank = label("", bold=True, size=11)
        self.meta = label("", "muted")
        top.addWidget(self.rank)
        top.addStretch(1)
        top.addWidget(self.meta)
        col.addLayout(top)
        self.title = label("", size=19, bold=True, wrap=True)
        self.body = label("", "soft", wrap=True)
        self.body.setStyleSheet("font-size: 14px; line-height: 140%;")
        col.addWidget(self.title)
        col.addWidget(self.body)
        col.addStretch(1)
        foot = QHBoxLayout()
        self.foot = label("", "muted", wrap=True)
        foot.addWidget(self.foot, 1)
        self.link = QPushButton("")
        self.link.setProperty("role", "link")
        self.link.clicked.connect(lambda: self._ref and self.ref_clicked.emit(self._ref))
        foot.addWidget(self.link, 0, Qt.AlignmentFlag.AlignBottom)
        col.addLayout(foot)
        self._ref: dict | None = None

    def set_card(self, card: dict) -> None:
        tone = {"warn": t.WARN, "good": t.GOOD}.get(card["tone"], t.MUTED)
        self.rank.setText(card["rank"])
        self.rank.setStyleSheet(f"color: {tone}; font-weight: 700; letter-spacing: 1px;")
        self.meta.setText(card["meta"])
        self.title.setText(card["title"])
        self.body.setText(card["body"])
        self.foot.setText(card["foot"])
        self._ref = card["ref"]
        self.link.setVisible(bool(card["ref"]))
        if card["ref"]:
            self.link.setText(card["ref"]["text"] + " →")
            self.link.setAccessibleName(f"{card['ref']['text']} in the corner table")
        self.setAccessibleName(f"{card['rank']}: {card['title']}")


class LapBars(QWidget):
    """Seconds off your best per lap; a yellow dot under a lap with an off. Click a lap."""

    lap_picked = Signal(int)

    PAD_TOP = 22
    PAD_BOTTOM = 40

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.bars: list[dict] = []
        self.selected: int | None = None
        self.reference: int | None = None
        self._hover: int | None = None
        self.setMouseTracking(True)
        self.setMinimumHeight(230)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setAccessibleName("Lap times: seconds off your best lap; click a lap to compare it")

    def sizeHint(self) -> QSize:  # noqa: N802 - Qt API
        return QSize(800, 230)

    def set_bars(self, bars: list[dict], selected: int | None, reference: int | None) -> None:
        self.bars, self.selected, self.reference = bars, selected, reference
        self.update()

    def set_selected(self, lap: int | None) -> None:
        self.selected = lap
        self.update()

    def _slot(self) -> float:
        return self.width() / max(1, len(self.bars))

    def _index_at(self, x: float) -> int | None:
        if not self.bars:
            return None
        i = int(x // self._slot())
        return i if 0 <= i < len(self.bars) else None

    def mouseMoveEvent(self, event) -> None:  # noqa: N802 - Qt API
        i = self._index_at(event.position().x())
        if i != self._hover:
            self._hover = i
            bar = self.bars[i] if i is not None else None
            self.setToolTip(
                f"Lap {bar['lap']} · {bar['time']}" + (" · went off" if bar["off"] else "")
                if bar
                else ""
            )
            self.update()

    def leaveEvent(self, _event) -> None:  # noqa: N802 - Qt API
        self._hover = None
        self.update()

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802 - Qt API
        i = self._index_at(event.position().x())
        if i is not None and self._pickable(self.bars[i]):
            self.lap_picked.emit(int(self.bars[i]["lap"]))

    def keyPressEvent(self, event) -> None:  # noqa: N802 - Qt API
        laps = [b["lap"] for b in self.bars if self._pickable(b)]
        if not laps:
            return super().keyPressEvent(event)
        step = {Qt.Key.Key_Left: -1, Qt.Key.Key_Right: 1}.get(event.key())
        if step is None:
            return super().keyPressEvent(event)
        i = laps.index(self.selected) if self.selected in laps else 0
        self.lap_picked.emit(int(laps[max(0, min(len(laps) - 1, i + step))]))

    @staticmethod
    def _pickable(bar: dict) -> bool:
        return bar["lap"] is not None and bar["delta"] is not None

    def paintEvent(self, _event) -> None:  # noqa: N802 - Qt API
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        if not self.bars:
            p.setPen(QColor(t.MUTED))
            p.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter, "No lap times for this run.")
            return
        deltas = [b["delta"] for b in self.bars if b["delta"] is not None]
        # The start, in and out laps are capped so the race laps keep their scale.
        racing = [
            b["delta"]
            for b in self.bars
            if b["delta"] is not None and b["tag"] not in ("start", "in", "out")
        ]
        top = max(racing or deltas or [1.0])
        cap = max(top * 1.5, 0.5)
        h = self.height()
        base = h - self.PAD_BOTTOM
        span = base - self.PAD_TOP
        slot = self._slot()
        width = max(6.0, slot * 0.84)
        mono = mono_font(11)
        small = QFont(mono)
        p.setFont(mono)
        p.setPen(QPen(QColor(t.LINE), 1))
        p.drawLine(0, int(base), self.width(), int(base))
        for i, bar in enumerate(self.bars):
            x = i * slot + (slot - width) / 2
            d = bar["delta"]
            frac = 0.06 if d is None else max(0.04, min(1.0, d / cap))
            bh = span * frac
            tag = bar["tag"]
            if tag == "best":
                color = QColor(t.AGENT["strategist"])
            elif tag in ("start", "in", "out") or not bar["clean"]:
                color = QColor("#3a4658")
            else:
                color = QColor("#4f86c6")
            if bar["lap"] == self.selected:
                color = QColor(t.ACCENT)
            if i == self._hover:
                color = color.lighter(120)
            p.fillRect(QRectF(x, base - bh, width, bh), color)
            if bar["lap"] == self.selected:
                p.setPen(QPen(QColor(t.INK), 1.5))
                p.drawRect(QRectF(x, base - bh, width, bh))
            p.setFont(small)
            p.setPen(QColor(t.SOFT if tag else t.MUTED))
            text_rect = QRectF(x - 8, base - bh - 18, width + 16, 16)
            p.drawText(text_rect, Qt.AlignmentFlag.AlignCenter, bar["text"])
            p.setPen(QColor(t.INK if bar["lap"] == self.selected else t.MUTED))
            p.drawText(QRectF(x - 8, base + 4, width + 16, 16), Qt.AlignmentFlag.AlignCenter,
                       str(bar["lap"]))
            if bar["off"]:
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(QColor(t.WARN))
                r = 3.5
                p.drawEllipse(QRectF(x + width / 2 - r, base + 26 - r, 2 * r, 2 * r))
                p.setBrush(Qt.BrushStyle.NoBrush)
        p.end()


class PitwallCard(QFrame):
    """How the pitwall did: on air, late, fixed, questions; "Every call" opens Pitwall."""

    every_call = Signal()

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.setObjectName("panel")
        col = QVBoxLayout(self)
        col.setContentsMargins(18, 14, 18, 14)
        col.setSpacing(10)
        top = QHBoxLayout()
        top.addWidget(label("How the pitwall did", "title"))
        top.addStretch(1)
        self.link = QPushButton("Every call →")
        self.link.setProperty("role", "link")
        self.link.setAccessibleName("Open every call on the Pitwall screen")
        self.link.clicked.connect(self.every_call.emit)
        top.addWidget(self.link)
        col.addLayout(top)
        self.grid = QGridLayout()
        self.grid.setHorizontalSpacing(18)
        self.grid.setVerticalSpacing(12)
        col.addLayout(self.grid)
        self.empty = label("", "muted", wrap=True)
        col.addWidget(self.empty)
        self.stop = label("", "soft", wrap=True)
        col.addWidget(self.stop)

    def set_stats(self, stats: dict, empty: str = "") -> None:
        clear_layout(self.grid)
        has = stats["has_calls"]
        self.empty.setText(empty)
        self.empty.setVisible(not has and bool(empty))
        self.link.setEnabled(has)
        if has:
            for i, (_key, value, text, tone) in enumerate(stats["tiles"]):
                box = QVBoxLayout()
                box.setSpacing(0)
                v = label(value, size=24, bold=True, mono=True,
                          color=t.WARN if tone == "warn" else None)
                box.addWidget(v)
                box.addWidget(label(text, "muted", wrap=True))
                holder = QWidget()
                holder.setLayout(box)
                self.grid.addWidget(holder, i // 2, i % 2)
        self.stop.setText(stats["stop"])
        self.stop.setVisible(bool(stats["stop"]))


class CornerTable(QFrame):
    """The lap pair on screen, corner by corner, worst first: time and what changed."""

    corner_picked = Signal(dict)

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.setObjectName("panel")
        col = QVBoxLayout(self)
        col.setContentsMargins(18, 14, 18, 14)
        col.setSpacing(6)
        top = QHBoxLayout()
        self.title = label("Corners", "title")
        self.title.setStyleSheet("font-size: 14px;")
        self.meta = label("", "muted")
        top.addWidget(self.title)
        top.addStretch(1)
        top.addWidget(self.meta)
        col.addLayout(top)
        self.grid = QGridLayout()
        self.grid.setHorizontalSpacing(24)
        self.grid.setVerticalSpacing(0)
        self.grid.setColumnStretch(2, 1)
        col.addLayout(self.grid)
        self.note = label("", "muted", wrap=True)
        col.addWidget(self.note)

    def set_message(self, text: str) -> None:
        clear_layout(self.grid)
        self.note.setText(text)
        self.note.show()

    def set_rows(self, title: str, meta: str, rows: list[dict]) -> None:
        self.title.setText(title)
        self.meta.setText(meta)
        clear_layout(self.grid)
        self.note.setVisible(not rows)
        self.note.setText("" if rows else "No corners matched the session map on this lap.")
        if not rows:
            return
        for c, head in enumerate(("CORNER", "TIME", "WHAT CHANGED")):
            h = label(head, "label")
            h.setContentsMargins(0, 4, 0, 8)
            self.grid.addWidget(h, 0, c)
        for r, row in enumerate(rows, start=1):
            name = QPushButton(row["title"])
            name.setProperty("role", "link")
            name.setStyleSheet(f"color: {t.INK}; font-weight: 600; text-align: left;")
            name.setToolTip("Show this corner on the lap traces")
            name.setAccessibleName(f"{row['title']}: show it on the lap traces")
            name.clicked.connect(lambda _c=False, corner=row["corner"]:
                                 self.corner_picked.emit(corner))
            color = t.BAD if row["tone"] == "bad" else t.GOOD
            time = label(row["time"], mono=True, color=color)
            text = label(row["text"], "soft", wrap=True)
            for c, w in enumerate((name, time, text)):
                w.setMinimumHeight(36)
                self.grid.addWidget(w, r, c)


class SectionButton(QPushButton):
    """A row of the "more detail" list: title on the left, a note or ▸ / ▾ on the right."""

    def __init__(self, title: str, parent: QWidget | None = None):
        super().__init__(parent)
        self.setCheckable(True)
        self.title = title
        self.note = ""
        self.setMinimumHeight(52)
        self.setStyleSheet(
            f"QPushButton {{ text-align: left; padding: 0 18px; border: none;"
            f" border-bottom: 1px solid {t.LINE}; border-radius: 0; background: transparent;"
            f" font-size: 14px; }}"
            f" QPushButton:checked {{ background: {t.PANEL_2}; }}"
        )
        self.toggled.connect(lambda _on: self._render())
        self._render()

    def set_note(self, note: str) -> None:
        self.note = note
        self._render()

    def _render(self) -> None:
        self.setText(self.title)
        self.setAccessibleName(f"{self.title}{': ' + self.note if self.note else ''}")
        self.update()

    def paintEvent(self, event) -> None:  # noqa: N802 - Qt API
        super().paintEvent(event)
        p = QPainter(self)
        p.setPen(QColor(t.MUTED))
        right = self.note or ("▾" if self.isChecked() else "▸")
        p.drawText(self.rect().adjusted(0, 0, -18, 0),
                   Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter, right)
        p.end()
