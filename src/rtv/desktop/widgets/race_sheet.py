"""The race sheet: one table for the whole race, used live and after it.

:class:`RaceSheet` draws what :func:`rtv.desktop.model.sheet.build` returns and decides
nothing itself. Problems are rows, laps are columns; the names on the left and the cost on
the right stay put while the laps scroll sideways in a long race. It is painted rather than
built from widgets: a 60-lap race is about 600 cells and is redrawn on every lap.

:class:`RowStory` is the panel beside it: what happened on the chosen row, lap by lap
(:func:`rtv.desktop.model.sheet.rounds`).
"""

from __future__ import annotations

from PySide6.QtCore import QEvent, QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QFontMetricsF, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import (
    QFrame,
    QGridLayout,
    QLabel,
    QPushButton,
    QScrollArea,
    QScrollBar,
    QSizePolicy,
    QToolTip,
    QVBoxLayout,
    QWidget,
)

from ..theme.look import font, look
from .common import clear_layout, label

HEAD_H = 32
TIME_H = 26
PACE_H = 88
ROW_H = 57
#: The band of laps you can stop on, and the box every cell mark sits in.
BAND_H = 30
MARK_H = 22
LOSS_EXTRA_H = 14
DOT = 8
#: A lap column is never narrower than this: "+1.9" has to fit.
LAP_W = 34
PAD = 8
#: The pace line is scaled to at least this many seconds, so a clean start looks flat.
PACE_MIN_S = 10.0

LEGEND = (
    ("loss", "Lost half a second or more, taller is worse"),
    ("off", "Off the track, little or no time lost"),
    ("band", "Laps you can stop on"),
    ("dot", "The pit wall told you"),
)


def _elide(metrics: QFontMetricsF, text: str, width: float) -> str:
    return metrics.elidedText(text, Qt.TextElideMode.ElideRight, max(0.0, width))


class _Table(QWidget):
    """The painted table. Talks through its :class:`RaceSheet`."""

    def __init__(self, owner: RaceSheet):
        super().__init__(owner)
        self.owner = owner
        self._ring = False  # the focus ring, for keyboard use only
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

    # ---- geometry ------------------------------------------------------
    def name_w(self) -> float:
        return max(150.0, self.width() * 0.16)

    def cost_w(self) -> float:
        return max(210.0, self.width() * 0.211)

    def lap_w(self) -> float:
        n = len(self.owner.sheet["laps"])
        return max(LAP_W, (self.width() - self.name_w() - self.cost_w()) / n) if n else LAP_W

    def laps_rect(self) -> QRectF:
        """The part of the table the laps are seen through."""
        x = self.name_w()
        return QRectF(x, 0, max(0.0, self.width() - x - self.cost_w()), self.height())

    def overflow(self) -> int:
        wide = self.lap_w() * len(self.owner.sheet["laps"])
        return max(0, round(wide - self.laps_rect().width()))

    def lap_x(self, index: int) -> float:
        return self.name_w() + index * self.lap_w() - self.owner.bar.value()

    def rows_y(self) -> int:
        return HEAD_H + TIME_H + PACE_H

    def hit(self, pos: QPointF) -> tuple[str | None, int | None]:
        """``(row id, lap)`` under a point; either is ``None`` outside of one."""
        row = lap = None
        i = int((pos.y() - self.rows_y()) // ROW_H)
        rows = self.owner.sheet["rows"]
        if pos.y() >= self.rows_y() and i < len(rows):
            row = rows[i]["id"]
        if self.laps_rect().contains(pos):
            n = int((pos.x() - self.lap_x(0)) // self.lap_w())
            laps = self.owner.sheet["laps"]
            if 0 <= n < len(laps):
                lap = laps[n]["lap"]
        return row, lap

    # ---- painting ------------------------------------------------------
    def paintEvent(self, _event) -> None:  # noqa: N802 - Qt API
        p = look().p
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.save()
        painter.setClipRect(self.laps_rect())
        self._current_lap(painter)
        self._lap_header(painter)
        self._pace(painter)
        for i, row in enumerate(self.owner.sheet["rows"]):
            self._cells(painter, row, self.rows_y() + i * ROW_H)
        painter.restore()

        self._side_text(painter)
        painter.setPen(QPen(QColor(p.line), 1))
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, False)
        for y in [HEAD_H + TIME_H] + [
            self.rows_y() + i * ROW_H for i in range(len(self.owner.sheet["rows"]))
        ]:
            painter.drawLine(0, y, self.width(), y)
        if self._ring:
            painter.setPen(QPen(QColor(p.say), 3))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawRect(self.rect().adjusted(1, 1, -2, -2))
        painter.end()

    def _current_lap(self, painter: QPainter) -> None:
        for i, lap in enumerate(self.owner.sheet["laps"]):
            if lap["current"]:
                painter.fillRect(
                    QRectF(self.lap_x(i), HEAD_H, self.lap_w(), self.height() - HEAD_H),
                    QColor(look().p.soft),
                )

    def _lap_header(self, painter: QPainter) -> None:
        p = look().p
        w = self.lap_w()
        for i, lap in enumerate(self.owner.sheet["laps"]):
            head = QRectF(self.lap_x(i), 0, w, HEAD_H)
            if lap["current"]:
                self._box(painter, head.adjusted(1, 0, -1, 0), 4, p.ink)
            painter.setFont(font(15, 700 if lap["current"] else 500))
            after_race = self.owner.sheet["lap"] is None
            known = p.ink if lap["known"] or after_race else p.mute
            painter.setPen(QColor(p.bg if lap["current"] else known))
            painter.drawText(head, Qt.AlignmentFlag.AlignCenter, str(lap["lap"]))
            painter.setFont(font(14, 500, narrow=True))
            painter.setPen(QColor(p.mute))
            painter.drawText(
                QRectF(self.lap_x(i), HEAD_H, w, TIME_H),
                Qt.AlignmentFlag.AlignCenter,
                lap["behind"],
            )

    def _pace(self, painter: QPainter) -> None:
        p = look().p
        top = HEAD_H + TIME_H
        zero = top + 8
        painter.setPen(QPen(QColor(p.mute), 1, Qt.PenStyle.DashLine))
        laps = self.owner.sheet["laps"]
        painter.drawLine(
            QPointF(self.lap_x(0), zero), QPointF(self.lap_x(len(laps)), zero)
        )
        points = self.owner.sheet["pace"]["points"]
        if not points:
            return
        scale = (PACE_H - 20) / max(PACE_MIN_S, max(q["lost"] for q in points))
        index = {lap["lap"]: i for i, lap in enumerate(laps)}
        line = QPainterPath(QPointF(self.lap_x(0), zero))
        for q in points:
            x = self.lap_x(index[q["lap"]]) + self.lap_w() / 2
            line.lineTo(QPointF(x, zero + q["lost"] * scale))
        pen = QPen(QColor(p.ink), 3)
        pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        painter.setPen(pen)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawPath(line)

    def _box(
        self, painter: QPainter, rect: QRectF, radius: float, fill: str | None,
        edge: str | None = None,
    ) -> None:
        painter.setBrush(QColor(fill) if fill else Qt.BrushStyle.NoBrush)
        painter.setPen(QPen(QColor(edge), 2) if edge else Qt.PenStyle.NoPen)
        painter.drawRoundedRect(rect.adjusted(1, 1, -1, -1) if edge else rect, radius, radius)

    def _band(self, painter: QPainter, x: float, y: float, side: str) -> None:
        """One lap's part of the band; only its two ends are rounded."""
        w = self.lap_w()
        path = QPainterPath()
        path.addRoundedRect(QRectF(x, y, w, BAND_H), 4, 4)
        if side in ("start", "mid"):
            path.addRect(QRectF(x + w / 2, y, w / 2 + 0.5, BAND_H))
        if side in ("end", "mid"):
            path.addRect(QRectF(x - 0.5, y, w / 2 + 0.5, BAND_H))
        path.setFillRule(Qt.FillRule.WindingFill)
        painter.fillPath(path, QColor(look().p.band))

    def _cells(self, painter: QPainter, row: dict, y: float) -> None:
        p = look().p
        w = self.lap_w()
        top = y + 9
        #: tone -> (fill, edge, text)
        looks = {
            "loss": (p.bad, None, p.onbad),
            "off": (None, p.bad, p.bad),
            "stop": (p.ink, None, p.bg),
            "planned": (p.sheet, p.ink, p.ink),
        }
        for i, cell in enumerate(row["cells"]):
            x = self.lap_x(i)
            if x + w < self.name_w() or x > self.width() - self.cost_w():
                continue
            if cell["band"]:
                self._band(painter, x, top, cell["band"])
            if cell["tone"]:
                fill, edge, ink = looks[cell["tone"]]
                h = MARK_H + LOSS_EXTRA_H * cell["size"]
                box = QRectF(x + 1, top + (BAND_H - h) / 2, min(w - 2, 64), h)
                box.moveCenter(QPointF(x + w / 2, box.center().y()))
                self._box(painter, box, 3, fill, edge)
                painter.setFont(font(14, 600, narrow=True))
                painter.setPen(QColor(ink))
                painter.drawText(box, Qt.AlignmentFlag.AlignCenter, cell["mark"])
            dots = cell["dots"]
            left = x + (w - dots * DOT - (dots - 1) * 3) / 2
            for k in range(dots):
                self._box(
                    painter, QRectF(left + k * (DOT + 3), top + BAND_H + 3, DOT, DOT), DOT / 2,
                    p.say,
                )

    def _two_lines(
        self, painter: QPainter, rect: QRectF, first: str, second: str, bold: int = 600
    ) -> None:
        p = look().p
        middle = rect.center().y()
        painter.setFont(font(15, bold))
        painter.setPen(QColor(p.ink))
        painter.drawText(
            QRectF(rect.x(), middle - 20, rect.width(), 20),
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
            _elide(QFontMetricsF(painter.font()), first, rect.width()),
        )
        painter.setFont(font(14))
        if QFontMetricsF(painter.font()).horizontalAdvance(second) > rect.width():
            painter.setFont(font(13, narrow=True))
        painter.setPen(QColor(p.mute))
        painter.drawText(
            QRectF(rect.x(), middle, rect.width(), 19),
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
            _elide(QFontMetricsF(painter.font()), second, rect.width()),
        )

    def _side_text(self, painter: QPainter) -> None:
        p = look().p
        sheet = self.owner.sheet
        name_w = self.name_w()
        cost_x = self.width() - self.cost_w() + 14
        cost_w = self.cost_w() - 14
        left = Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter
        painter.setFont(font(15, 600))
        painter.setPen(QColor(p.ink))
        painter.drawText(QRectF(PAD, 0, name_w, HEAD_H), left, "Lap")
        after_race = sheet["lap"] is None
        painter.drawText(
            QRectF(cost_x, 0, cost_w, HEAD_H), left, "Cost" if after_race else "Cost so far"
        )
        painter.setFont(font(14))
        painter.setPen(QColor(p.mute))
        painter.drawText(QRectF(PAD, HEAD_H, name_w, TIME_H), left, "Lap time")
        painter.drawText(QRectF(cost_x, HEAD_H, cost_w, TIME_H), left, "vs your best lap")
        pace_y = HEAD_H + TIME_H
        self._two_lines(
            painter, QRectF(PAD, pace_y, name_w - PAD, PACE_H), "Pace", "total time lost"
        )
        self._two_lines(
            painter, QRectF(cost_x, pace_y, cost_w, PACE_H), sheet["pace"]["label"],
            "a flat line is your best pace",
        )
        for i, row in enumerate(sheet["rows"]):
            y = self.rows_y() + i * ROW_H
            chosen = row["id"] == self.owner.selected
            if chosen:
                self._box(painter, QRectF(0, y + 7, name_w - 4, HIT_ROW), 4, p.ink)
            painter.setFont(font(15, 700 if chosen else 500))
            painter.setPen(QColor(p.bg if chosen else p.ink))
            painter.drawText(
                QRectF(PAD, y, name_w - 2 * PAD, ROW_H),
                left,
                _elide(QFontMetricsF(painter.font()), row["name"], name_w - 2 * PAD - 4),
            )
            self._two_lines(
                painter, QRectF(cost_x, y, cost_w, ROW_H), row["head"], row["sub"]
            )

    # ---- input ---------------------------------------------------------
    def mousePressEvent(self, event) -> None:  # noqa: N802 - Qt API
        if event.button() != Qt.MouseButton.LeftButton:
            return
        row, lap = self.hit(event.position())
        if row is not None:
            self.owner.choose(row)
            if lap is not None:
                self.owner.cell_clicked.emit(row, lap)
        elif lap is not None:
            self.owner.lap_clicked.emit(lap)

    def mouseMoveEvent(self, event) -> None:  # noqa: N802 - Qt API
        row, lap = self.hit(event.position())
        self.setCursor(
            Qt.CursorShape.PointingHandCursor
            if row is not None or lap is not None
            else Qt.CursorShape.ArrowCursor
        )

    def focusInEvent(self, event) -> None:  # noqa: N802 - Qt API
        self._ring = event.reason() in (
            Qt.FocusReason.TabFocusReason, Qt.FocusReason.BacktabFocusReason
        )
        super().focusInEvent(event)
        self.update()

    def focusOutEvent(self, event) -> None:  # noqa: N802 - Qt API
        self._ring = False
        super().focusOutEvent(event)
        self.update()

    def keyPressEvent(self, event) -> None:  # noqa: N802 - Qt API
        rows = [r["id"] for r in self.owner.sheet["rows"]]
        key = event.key()
        if key in (Qt.Key.Key_Up, Qt.Key.Key_Down) and rows:
            step = 1 if key == Qt.Key.Key_Down else -1
            at = rows.index(self.owner.selected) if self.owner.selected in rows else 0
            self.owner.choose(rows[max(0, min(len(rows) - 1, at + step))])
        elif key in (Qt.Key.Key_Left, Qt.Key.Key_Right):
            step = 1 if key == Qt.Key.Key_Right else -1
            self.owner.bar.setValue(self.owner.bar.value() + step * round(self.lap_w()))
        else:
            super().keyPressEvent(event)

    def event(self, event) -> bool:
        if event.type() == QEvent.Type.ToolTip:
            QToolTip.showText(event.globalPos(), self.owner.tip(*self.hit(QPointF(event.pos()))),
                              self)
            return True
        return super().event(event)

    def wheelEvent(self, event) -> None:  # noqa: N802 - Qt API
        sideways = event.angleDelta().x()
        if sideways and self.overflow():
            self.owner.bar.setValue(self.owner.bar.value() - sideways)
            event.accept()
        else:
            event.ignore()  # up and down scrolls the page

    def resizeEvent(self, event) -> None:  # noqa: N802 - Qt API
        super().resizeEvent(event)
        self.owner.fit()
        if event.size().width() != event.oldSize().width():
            self.owner.follow()


#: Height of the filled name of the chosen row.
HIT_ROW = 44


class _Legend(QWidget):
    """What the marks mean, wrapped to the width."""

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        policy = QSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        policy.setHeightForWidth(True)
        self.setSizePolicy(policy)
        self.setAccessibleName("What the marks mean")
        self.setAccessibleDescription(". ".join(text for _, text in LEGEND))

    def _places(self, width: float) -> list[tuple[str, str, float, float]]:
        metrics = QFontMetricsF(font(14))
        x, y, out = float(PAD), 0.0, []
        for kind, text in LEGEND:
            wide = (DOT if kind == "dot" else 26) + 8 + metrics.horizontalAdvance(text)
            if x > PAD and x + wide > width:
                x, y = float(PAD), y + 28
            out.append((kind, text, x, y))
            x += wide + 24
        return out

    def hasHeightForWidth(self) -> bool:  # noqa: N802 - Qt API
        return True

    def heightForWidth(self, width: int) -> int:  # noqa: N802 - Qt API
        return round(self._places(width)[-1][3]) + 24

    def paintEvent(self, _event) -> None:  # noqa: N802 - Qt API
        p = look().p
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setFont(font(14))
        for kind, text, x, y in self._places(self.width()):
            wide = DOT if kind == "dot" else 26
            tall = DOT if kind == "dot" else 20
            box = QRectF(x, y + (24 - tall) / 2, wide, tall)
            if kind == "off":
                painter.setBrush(Qt.BrushStyle.NoBrush)
                painter.setPen(QPen(QColor(p.bad), 2))
                painter.drawRoundedRect(box.adjusted(1, 1, -1, -1), 3, 3)
            else:
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(QColor({"loss": p.bad, "band": p.band, "dot": p.say}[kind]))
                radius = DOT / 2 if kind == "dot" else 3
                painter.drawRoundedRect(box, radius, radius)
            painter.setPen(QColor(p.mute))
            painter.drawText(
                QRectF(x + wide + 8, y, self.width(), 24),
                Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                text,
            )
        painter.end()


class RaceSheet(QFrame):
    """The race sheet card. ``set_sheet(model.sheet.build(...))`` fills it."""

    row_selected = Signal(str)  # a row id: "fuel", a segment id, "car"
    lap_clicked = Signal(int)  # the lap number in the header
    cell_clicked = Signal(str, int)  # row id, lap

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.setObjectName("sheet")
        self.setAccessibleName("Race sheet")
        self.sheet: dict = {"lap": None, "laps": [], "rows": [], "pace": {"points": [],
                            "label": "None yet"}, "quiet_text": "", "notes": []}
        self.selected: str | None = None
        self.bar = QScrollBar(Qt.Orientation.Horizontal, self)
        self.bar.setAccessibleName("Scroll the laps")
        self.table = _Table(self)
        self.quiet = label("", "small", wrap=True)
        self.quiet.setContentsMargins(PAD, 0, PAD, 0)
        self.legend = _Legend()
        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 12, 12, 16)
        layout.setSpacing(8)
        layout.addWidget(self.table)
        layout.addWidget(self.bar)
        layout.addWidget(self.quiet)
        layout.addWidget(self.legend)
        layout.addStretch(1)
        self.bar.valueChanged.connect(self.table.update)
        look().changed.connect(self._restyle)
        self.set_sheet(self.sheet)

    def _restyle(self) -> None:
        self.table.update()
        self.legend.update()

    def set_sheet(self, sheet: dict) -> None:
        moved = sheet["lap"] != self.sheet["lap"] or len(sheet["laps"]) != len(self.sheet["laps"])
        self.sheet = sheet
        ids = [r["id"] for r in sheet["rows"]]
        if self.selected not in ids:
            self.selected = ids[0] if ids else None
        text = ". ".join([t for t in (sheet["quiet_text"], *sheet["notes"]) if t])
        self.quiet.setText(text)
        self.quiet.setVisible(bool(text))
        self.table.setFixedHeight(HEAD_H + TIME_H + PACE_H + ROW_H * len(ids) + 1)
        self.layout().activate()  # never paint the new rows over the old legend
        self.fit()
        if moved:
            self.follow()
        self._describe()
        self.table.update()

    def fit(self) -> None:
        """Show the scroll bar only when the laps do not fit."""
        over = self.table.overflow()
        self.bar.setRange(0, over)
        self.bar.setPageStep(max(1, round(self.table.laps_rect().width())))
        self.bar.setSingleStep(round(self.table.lap_w()))
        self.bar.setVisible(over > 0)

    def follow(self) -> None:
        """Keep the current lap, and a few after it, in view."""
        for i, lap in enumerate(self.sheet["laps"]):
            if lap["current"]:
                right = (i + 4) * self.table.lap_w() - self.table.laps_rect().width()
                self.bar.setValue(round(max(0.0, right)))

    def choose(self, row: str) -> None:
        """Select a row as a click does."""
        if row != self.selected:
            self.set_selected(row)
            self.row_selected.emit(row)

    def set_selected(self, row: str | None) -> None:
        """Select a row without announcing it."""
        self.selected = row
        self._describe()
        self.table.update()

    def row(self, row: str | None = None) -> dict | None:
        """The model row with this id; the selected one by default."""
        wanted = self.selected if row is None else row
        return next((r for r in self.sheet["rows"] if r["id"] == wanted), None)

    def tip(self, row_id: str | None, lap: int | None) -> str:
        """What a cell says in words; also what its tooltip shows."""
        row = self.row(row_id) if row_id else None
        if row is None:
            return ""
        cell = next((c for c in row["cells"] if c["lap"] == lap), None)
        if cell is None:
            return f"{row['name']}: {row['head']}, {row['sub']}"
        words = {
            "loss": f"lost {cell['mark'].lstrip('+')} s",
            "off": "off the track, little or no time lost",
            "stop": "pit stop",
            "planned": "planned pit stop",
        }
        parts = [words[cell["tone"]]] if cell["tone"] else []
        if cell["band"] and cell["tone"] not in ("stop", "planned"):
            parts.append("you can stop on this lap")
        if cell["told"]:
            times = "once" if cell["told"] == 1 else f"{cell['told']} times"
            parts.append(f"the pit wall spoke {times}")
        return f"{row['name']}, lap {lap}: {', '.join(parts) or 'nothing to report'}"

    def _describe(self) -> None:
        """The table is a picture to a screen reader, so say it in words."""
        rows = [f"{r['name']}: {r['head']}, {r['sub']}" for r in self.sheet["rows"]]
        row = self.row()
        self.table.setAccessibleName("Race sheet" + (f", {row['name']} chosen" if row else ""))
        self.table.setAccessibleDescription(". ".join(rows))


class RowStory(QFrame):
    """The chosen row, lap by lap: what happened, who said what, or why nobody did."""

    call_opened = Signal(str)  # a call id: "how was this call made"

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.setObjectName("sheet")
        self.setAccessibleName("What happened, lap by lap")
        self.title = label("", "title", wrap=True)
        self.sub = label("", "quiet", wrap=True)
        self._rounds: list[dict] | None = None
        body = QWidget()
        self.list = QVBoxLayout(body)
        self.list.setContentsMargins(0, 0, 8, 0)
        self.list.setSpacing(12)
        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.scroll.setWidget(body)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 20, 12, 20)
        layout.setSpacing(4)
        layout.addWidget(self.title)
        layout.addWidget(self.sub)
        layout.addSpacing(10)
        layout.addWidget(self.scroll, 1)
        #: Room under the list for a screen's own controls ("Ask the pit wall").
        self.foot = QVBoxLayout()
        layout.addLayout(self.foot)

    def set_story(self, row: dict | None, rounds: list[dict]) -> None:
        """``row`` is a model row, ``rounds`` what ``model.sheet.rounds`` says about it."""
        self.title.setText(row["name"] if row else "")
        self.sub.setText(f"{row['head']}, {row['sub']}" if row else "")
        if rounds == self._rounds:
            return  # keep the reader's place
        at_end = self.scroll.verticalScrollBar().value() >= self.scroll.verticalScrollBar(
        ).maximum()
        self._rounds = rounds
        clear_layout(self.list)
        if not rounds:
            self.list.addWidget(label("Nothing has gone wrong here yet.", "quiet", wrap=True))
        for r in rounds:
            self.list.addWidget(self._round(r))
        self.list.addStretch(1)
        if at_end:
            bar = self.scroll.verticalScrollBar()
            bar.rangeChanged.connect(
                lambda _low, high: bar.setValue(high), Qt.ConnectionType.SingleShotConnection
            )

    def _round(self, r: dict) -> QWidget:
        box = QWidget()
        grid = QGridLayout(box)
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setHorizontalSpacing(8)
        grid.setVerticalSpacing(1)
        grid.setColumnMinimumWidth(0, 52)
        grid.setColumnStretch(1, 1)
        lap = label(f"Lap {r['lap']}", "small")
        grid.addWidget(lap, 0, 0, Qt.AlignmentFlag.AlignTop)
        lines: list[QLabel] = [label(r["saw"], "strong", wrap=True)]
        for s in r["said"]:
            late = " (said late)" if s["status"] == "late" else ""
            lines.append(label(f"{s['who']}{late}: \u201c{s['text']}\u201d", "said", wrap=True))
        if r["silent"]:
            lines.append(label(f"{r['silent']}.", "quiet", wrap=True))
        for i, line in enumerate(lines):
            grid.addWidget(line, i, 1)
        if r["said"]:
            how = QPushButton("See how this call was made")
            how.setProperty("role", "more")
            how.clicked.connect(lambda _=False, c=r["call_id"]: self.call_opened.emit(c))
            grid.addWidget(how, len(lines), 1, Qt.AlignmentFlag.AlignLeft)
        return box
