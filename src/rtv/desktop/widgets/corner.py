"""One corner: the chart of both laps, the track with the corner marked, the lap strip.

They draw the server's corner study through ``rtv.desktop.model.corner`` and decide nothing.
The chart has one cursor for speed, brake and throttle; the onboard video follows it.
"""

from __future__ import annotations

from itertools import pairwise

from PySide6.QtCore import QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QFontMetricsF, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import QSizePolicy, QToolTip, QWidget

from ..model import corner as model
from ..theme.look import font, look

LEFT, RIGHT = 62, 12
SPEED_H, PEDAL_H, AXIS_H = 300, 74, 28
PAD = 14

_CENTRE = Qt.AlignmentFlag.AlignCenter
_VLEFT = Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter
_VRIGHT = Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter


class CornerChart(QWidget):
    """Speed over the corner, the brake and the throttle under it, on one distance axis."""

    cursor_moved = Signal(object)  # the index into the study's axis, or None

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.study: dict | None = None
        self.cursor: int | None = None
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setAccessibleName("Speed, brake and throttle")
        self._pedals: list[tuple[str, str]] = []
        look().changed.connect(self.update)
        self.set_study(None)

    def set_study(self, study: dict | None) -> None:
        self.study = study
        self.cursor = None
        have = (study or {}).get("traces", {}).get("lap", {})
        self._pedals = [(k, n) for k, n in (("brake", "Brake"), ("throttle", "Throttle"))
                        if have.get(k)]
        self.setFixedHeight(SPEED_H + AXIS_H + PEDAL_H * len(self._pedals))
        if study:
            self.setAccessibleDescription(
                ". ".join(m["text"] for m in study["marks"]) or study["what"]
            )
        self.update()

    def set_cursor(self, index: int | None) -> None:
        if index != self.cursor:
            self.cursor = index
            self.update()
            self.cursor_moved.emit(index)

    # ---- geometry ------------------------------------------------------
    def _x(self, metres: float) -> float:
        xs = self.study["x_m"]
        span = (xs[-1] - xs[0]) or 1.0
        return LEFT + (metres - xs[0]) / span * (self.width() - LEFT - RIGHT)

    def _range(self) -> tuple[float, float]:
        values = [v for t in self.study["traces"].values() for v in t["speed"]]
        return min(values), max(values)

    def _y(self, kmh: float) -> float:
        low, high = self._range()
        return PAD + 20 + (high - kmh) / ((high - low) or 1.0) * (SPEED_H - 2 * PAD - 44)

    def _pedal_y(self, row: int, percent: float) -> float:
        top = SPEED_H + AXIS_H + row * PEDAL_H
        return top + PEDAL_H - 8 - percent / 100 * (PEDAL_H - 24)

    def index_at(self, x: float) -> int | None:
        if not self.study or not LEFT - 6 <= x <= self.width() - RIGHT + 6:
            return None
        xs = self.study["x_m"]
        metres = xs[0] + (x - LEFT) / (self.width() - LEFT - RIGHT) * (xs[-1] - xs[0])
        return min(range(len(xs)), key=lambda i: abs(xs[i] - metres))

    # ---- painting ------------------------------------------------------
    def paintEvent(self, _event) -> None:  # noqa: N802 - Qt API
        if not self.study or len(self.study["x_m"]) < 2:
            return
        p = look().p
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        self._grid(painter)
        same = self.study["lap"] == self.study["best_lap"]
        who = [("best", p.ink, 3)] if same else [("best", p.ink, 3), ("lap", p.bad, 4)]
        for of, colour, width in who:
            trace = self.study["traces"][of]
            self._line(painter, [self._y(v) for v in trace["speed"]], colour, width)
            for row, (key, _name) in enumerate(self._pedals):
                if trace.get(key):
                    ys = [self._pedal_y(row, v) for v in trace[key]]
                    self._line(painter, ys, colour, width)
        self._labels(painter)
        self._cursor(painter)
        if self.hasFocus():
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.setPen(QPen(QColor(p.say), 2))
            painter.drawRect(self.rect().adjusted(1, 1, -1, -1))
        painter.end()

    def _line(self, painter: QPainter, ys: list[float], colour: str, width: float) -> None:
        path = QPainterPath()
        for i, (m, y) in enumerate(zip(self.study["x_m"], ys, strict=True)):
            point = QPointF(self._x(m), y)
            path.lineTo(point) if i else path.moveTo(point)
        pen = QPen(QColor(colour), width)
        pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        painter.setPen(pen)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawPath(path)

    def _grid(self, painter: QPainter) -> None:
        p = look().p
        painter.setFont(font(14))
        for v in model.speed_ticks(self.study):
            y = self._y(v)
            painter.setPen(QPen(QColor(p.line), 1))
            painter.drawLine(QPointF(LEFT, y), QPointF(self.width() - RIGHT, y))
            painter.setPen(QColor(p.mute))
            painter.drawText(QRectF(0, y - 10, LEFT - 8, 20), _VRIGHT, str(v))
        metrics = QFontMetricsF(font(14))
        last = -1.0
        # The slowest point keeps its label; the others give way where they would touch.
        for tick in sorted(model.ticks(self.study), key=lambda t: t["x"]):
            wide = metrics.horizontalAdvance(tick["text"])
            x = self._x(tick["x"])
            left = min(max(x - wide / 2, LEFT - 20), self.width() - wide - 2)
            if left < last + 12:
                continue
            painter.setPen(QColor(p.ink if tick["x"] == 0 else p.mute))
            painter.drawText(QRectF(left, SPEED_H + 2, wide + 2, 20), _VLEFT, tick["text"])
            last = left + wide
        painter.setPen(QPen(QColor(p.line), 1, Qt.PenStyle.DashLine))
        painter.drawLine(QPointF(self._x(0), PAD), QPointF(self._x(0), self.height() - 6))
        for row, (_key, name) in enumerate(self._pedals):
            top = SPEED_H + AXIS_H + row * PEDAL_H
            painter.setPen(QPen(QColor(p.line), 1))
            painter.drawLine(QPointF(0, top), QPointF(self.width(), top))
            painter.setPen(QColor(p.ink))
            painter.setFont(font(13, 600))
            painter.drawText(QRectF(0, top, LEFT, PEDAL_H), _VLEFT, name)

    def _labels(self, painter: QPainter) -> None:
        """The study's marks, and which line is which lap, never over each other."""
        p = look().p
        colours = {"best": p.ink, "lap": p.bad}
        taken: list[QRectF] = []
        metrics = QFontMetricsF(font(16, 700))
        painter.setFont(font(16, 700))
        rows = {key: i for i, (key, _name) in enumerate(self._pedals)}

        def put(text: str, colour: str, spots: list[tuple[float, float]], low: float,
                high: float) -> None:
            wide = metrics.horizontalAdvance(text)
            for x, y in spots:
                x = min(max(x, LEFT + 2), self.width() - RIGHT - wide - 2)
                box = QRectF(x, min(max(y, low), high - 20), wide + 2, 20)
                if not any(box.intersects(t) for t in taken) and self._clear(box):
                    break
            else:
                x, y = spots[0]
                x = min(max(x, LEFT + 2), self.width() - RIGHT - wide - 2)
                box = QRectF(x, min(max(y, low), high - 20), wide + 2, 20)
                if any(box.intersects(t) for t in taken):
                    return  # the cursor still tells the figure
            taken.append(box)
            painter.setPen(QColor(colour))
            painter.drawText(box, _VLEFT, text)

        for m in sorted(self.study["marks"], key=lambda m: m["of"] != "lap"):
            x = self._x(m["x_m"])
            wide = metrics.horizontalAdvance(m["text"])
            if m["trace"] == "speed":
                y = self._y(m["y"])
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(QColor(colours[m["of"]]))
                painter.drawEllipse(QPointF(x, y), 6, 6)
                sides = [(x + 14, y - 8), (x - 14 - wide, y - 8), (x + 14, y + 8),
                         (x - 14 - wide, y + 8), (x - wide / 2, y + 12), (x + 40, y - 30),
                         (x - 40 - wide, y - 30)]
                put(m["text"], colours[m["of"]], sides, 0, SPEED_H)
            elif m["trace"] in rows:
                top = SPEED_H + AXIS_H + rows[m["trace"]] * PEDAL_H
                spots = [(x + dx, top + dy) for dy in (4, 26, 48)
                         for dx in (10, -10 - wide, 60, -60 - wide)]
                put(m["text"], colours[m["of"]], spots, top, top + PEDAL_H)
        # Name each line where the two are furthest apart.
        speed = self.study["traces"]
        best, lap = self.study["best_lap"], self.study["lap"]
        n = len(speed["best"]["speed"])
        if lap == best:
            i = n // 8
            put(f"Lap {best}, your best", p.ink,
                [(self._x(self.study["x_m"][i]) + 10, self._y(speed["best"]["speed"][i]) - 26)],
                0, SPEED_H)
            return
        order = sorted(range(n // 12, n - n // 12),
                       key=lambda i: -abs(speed["best"]["speed"][i] - speed["lap"]["speed"][i]))
        for of, text in (("best", f"Lap {best}, your best"), ("lap", f"Lap {lap}")):
            wide = metrics.horizontalAdvance(text)
            other = "lap" if of == "best" else "best"
            spots = []
            for i in order[:: max(1, len(order) // 30)]:
                x, y = self._x(self.study["x_m"][i]), self._y(speed[of]["speed"][i])
                above = speed[of]["speed"][i] >= speed[other]["speed"][i]
                spots += (
                    [(x - 12 - wide, y - 22), (x + 12, y - 24)] if above
                    else [(x + 14, y + 4), (x - 14 - wide, y + 6)]
                )
            put(text, colours[of], spots, 0, SPEED_H)

    def _clear(self, box: QRectF) -> bool:
        """No line runs through a label."""
        if box.y() >= SPEED_H:
            row = int((box.center().y() - SPEED_H - AXIS_H) // PEDAL_H)
            key = self._pedals[row][0]

            def y_of(v: float) -> float:
                return self._pedal_y(row, v)
        else:
            key, y_of = "speed", self._y
        room = box.adjusted(-2, 2, 2, -2)
        for trace in self.study["traces"].values():
            values = trace.get(key) or []
            points = [QPointF(self._x(m), y_of(v))
                      for m, v in zip(self.study["x_m"], values, strict=False)]
            for a, b in zip(points, points[1:], strict=False):
                if b.x() < room.left() or a.x() > room.right():
                    continue
                if min(a.y(), b.y()) <= room.bottom() and max(a.y(), b.y()) >= room.top():
                    return False
        return True

    def _cursor(self, painter: QPainter) -> None:
        if self.cursor is None:
            return
        p = look().p
        x = self._x(self.study["x_m"][self.cursor])
        painter.setPen(QPen(QColor(p.say), 2))
        painter.drawLine(QPointF(x, PAD), QPointF(x, self.height() - 4))

    # ---- input ---------------------------------------------------------
    def mouseMoveEvent(self, event) -> None:  # noqa: N802 - Qt API
        self.set_cursor(self.index_at(event.position().x()))

    def leaveEvent(self, _event) -> None:  # noqa: N802 - Qt API
        self.set_cursor(None)

    def keyPressEvent(self, event) -> None:  # noqa: N802 - Qt API
        step = {Qt.Key.Key_Left: -1, Qt.Key.Key_Right: 1}.get(event.key())
        if step is None or not self.study:
            super().keyPressEvent(event)
            return
        n = len(self.study["x_m"])
        self.set_cursor(max(0, min(n - 1, (self.cursor if self.cursor is not None else 0) + step)))

    def focusInEvent(self, event) -> None:  # noqa: N802 - Qt API
        super().focusInEvent(event)
        self.update()

    def focusOutEvent(self, event) -> None:  # noqa: N802 - Qt API
        super().focusOutEvent(event)
        self.update()


class TrackOutline(QWidget):
    """The whole lap, with this part of it marked and named."""

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.points: list[list[float]] = []
        self.span = (0.0, 0.0)
        self.name = ""
        self.at: float | None = None
        self.setMinimumHeight(240)
        look().changed.connect(self.update)

    def set_track(self, points: list, segment: dict, name: str) -> None:
        self.points = points
        self.span = (segment["from"], segment["to"])
        self.name = name
        self.at = None
        self.setAccessibleName(f"Track map with {name} marked")
        self.update()

    def set_car(self, pct: float | None) -> None:
        self.at = pct
        self.update()

    def paintEvent(self, _event) -> None:  # noqa: N802 - Qt API
        p = look().p
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        if len(self.points) < 2:
            painter.setPen(QColor(p.mute))
            painter.setFont(font(15))
            painter.drawText(self.rect(), _CENTRE, "No track map in this recording")
            painter.end()
            return
        wide = max(q[0] for q in self.points)
        tall = max(q[1] for q in self.points)
        room = QRectF(self.rect()).adjusted(16, 30, -16, -30)
        scale = min(room.width() / (wide or 1), room.height() / (tall or 1))
        dx = room.x() + (room.width() - wide * scale) / 2
        dy = room.y() + (room.height() - tall * scale) / 2

        def place(q: list[float]) -> QPointF:
            return QPointF(dx + q[0] * scale, dy + q[1] * scale)

        def draw(points: list, colour: str, width: float) -> None:
            path = QPainterPath(place(points[0]))
            for q in points[1:]:
                path.lineTo(place(q))
            pen = QPen(QColor(colour), width)
            pen.setCapStyle(Qt.PenCapStyle.RoundCap)
            pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
            painter.setPen(pen)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawPath(path)

        draw([*self.points, self.points[0]], p.ink, 4)
        part = [q for q in self.points if self.span[0] <= q[2] <= self.span[1]]
        if len(part) >= 2:
            draw(part, p.bad, 10)
            self._name(painter, [place(q) for q in part], [place(q) for q in self.points])
        if self.at is not None:
            car = place(min(self.points, key=lambda q: abs(q[2] - self.at)))
            painter.setPen(QPen(QColor(p.sheet), 3))
            painter.setBrush(QColor(p.say))
            painter.drawEllipse(car, 8, 8)
        painter.end()

    def _name(self, painter: QPainter, part: list[QPointF], track: list[QPointF]) -> None:
        """The name beside its corner, on the side with the least track under it."""
        metrics = QFontMetricsF(font(17, 700))
        w, h = metrics.horizontalAdvance(self.name) + 2, 22.0
        box = QPainterPath()
        for q in part:
            box.addRect(QRectF(q, q).adjusted(-8, -8, 8, 8))
        around = box.boundingRect()
        mid = part[len(part) // 2]
        spots = [
            (around.right() + 4, mid.y() - h / 2), (around.left() - w - 4, mid.y() - h / 2),
            (mid.x() - w / 2, around.bottom() + 2), (mid.x() - w / 2, around.top() - h - 2),
            (self.width() - w, 0.0), (0.0, 0.0),  # a long name, with track on both sides
            (self.width() - w, self.height() - h), (0.0, self.height() - h),
        ]
        # The outline's points are further apart than a line of text is tall.
        track = [a + (b - a) * (i / 4) for a, b in pairwise(track) for i in range(4)]
        best, fewest = None, None
        for x, y in spots:
            x = min(max(x, 2.0), self.width() - w - 2)
            y = min(max(y, 2.0), self.height() - h - 2)
            at = QRectF(x, y, w, h)
            under = sum(at.contains(q) for q in track)
            if fewest is None or under < fewest:
                best, fewest = at, under
        painter.setPen(QColor(look().p.bad))
        painter.setFont(font(17, 700))
        painter.drawText(best, _VLEFT, self.name)


class LapStrip(QWidget):
    """The slowest speed on every lap; click a lap to look at it."""

    lap_picked = Signal(int)

    H = 122
    BAR_H = 54

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.bars: list[dict] = []
        self.setFixedHeight(self.H)
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        look().changed.connect(self.update)

    def set_bars(self, bars: list[dict]) -> None:
        self.bars = bars
        self.setAccessibleName("Slowest speed on each lap")
        self.setAccessibleDescription(". ".join(b["tip"] for b in bars))
        self.update()

    def _slot(self) -> float:
        return self.width() / max(1, len(self.bars))

    def _hit(self, x: float) -> dict | None:
        i = int(x // self._slot()) if self.bars else -1
        return self.bars[i] if 0 <= i < len(self.bars) else None

    def paintEvent(self, _event) -> None:  # noqa: N802 - Qt API
        p = look().p
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        w = self._slot()
        base = 22 + self.BAR_H
        #: In a long race the figures no longer fit over every bar.
        every = max(1, int(-(-30 // w)))
        for i, b in enumerate(self.bars):
            x = i * w
            if b["chosen"]:
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(QColor(p.soft))
                painter.drawRoundedRect(QRectF(x, 0, w, self.H), 4, 4)
            h = self.BAR_H * b["size"]
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(p.bad if b["bad"] else p.band))
            painter.drawRect(QRectF(x + 3, base - h, max(2.0, w - 6), h))
            if i % every == 0 or b["bad"] or b["chosen"]:
                painter.setPen(QColor(p.bad if b["bad"] else p.ink))
                painter.setFont(font(14, 700 if b["bad"] else 500))
                painter.drawText(QRectF(x - 10, base - h - 22, w + 20, 20), _CENTRE, b["value"])
                painter.setPen(QColor(p.ink if b["chosen"] else p.mute))
                painter.setFont(font(14, 700 if b["chosen"] else 400))
                painter.drawText(QRectF(x - 10, base + 2, w + 20, 20), _CENTRE, str(b["lap"]))
            note = "off" if b["off"] else "best" if b["best"] else ""
            if note:
                painter.setPen(QColor(p.bad if b["off"] else p.mute))
                painter.setFont(font(13, 600))
                painter.drawText(QRectF(x - 10, base + 22, w + 20, 18), _CENTRE, note)
        if self.hasFocus():
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.setPen(QPen(QColor(p.say), 2))
            painter.drawRect(self.rect().adjusted(1, 1, -1, -1))
        painter.end()

    def mouseMoveEvent(self, event) -> None:  # noqa: N802 - Qt API
        bar = self._hit(event.position().x())
        shape = Qt.CursorShape.PointingHandCursor if bar else Qt.CursorShape.ArrowCursor
        self.setCursor(shape)
        QToolTip.showText(event.globalPosition().toPoint(), bar["tip"] if bar else "", self)

    def mousePressEvent(self, event) -> None:  # noqa: N802 - Qt API
        bar = self._hit(event.position().x())
        if bar and event.button() == Qt.MouseButton.LeftButton:
            self.lap_picked.emit(bar["lap"])

    def keyPressEvent(self, event) -> None:  # noqa: N802 - Qt API
        step = {Qt.Key.Key_Left: -1, Qt.Key.Key_Right: 1}.get(event.key())
        at = next((i for i, b in enumerate(self.bars) if b["chosen"]), None)
        if step is None or at is None:
            super().keyPressEvent(event)
        elif 0 <= at + step < len(self.bars):
            self.lap_picked.emit(self.bars[at + step]["lap"])

    def focusInEvent(self, event) -> None:  # noqa: N802 - Qt API
        super().focusInEvent(event)
        self.update()

    def focusOutEvent(self, event) -> None:  # noqa: N802 - Qt API
        super().focusOutEvent(event)
        self.update()
