"""The call strip: one call from what triggered it to what reached the driver.

Every screen that shows agents (Race, Pitwall, Debrief) draws calls with this
widget, so the loop always reads the same way, left to right:

    what happened -> who took it -> what it checked -> fact check -> on air

The words come from ``model.calls.strip``; this module only lays them out and colours
agent names. ``CallStrip`` is one call, ``CallList`` a scrolling list of them that
keeps its widgets across updates. Both emit ``step_clicked(call_id, step_key)``; the
main window opens that call in the Diagnostics drawer.
"""

from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QFont
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QScrollArea,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from ..model import calls as cm
from ..model.format import clock, humanise
from ..theme import tokens as t
from .common import clear_layout, label, mono_font, repolish

STEP_WIDTH = 140


def _agent_label(agent: str | None, *, bold: bool = True) -> QLabel:
    name = cm.sentence(humanise(agent)) if agent else "Pitwall"
    widget = label(name, "stepTitle", color=t.agent_text(agent) if agent else t.SOFT)
    if not bold:
        widget.setStyleSheet(widget.styleSheet() + " font-weight: 400;")
    return widget


class Step(QFrame):
    """One step card: a small caps label, a title and a detail line."""

    clicked = Signal(str)

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.setObjectName("step")
        self.key = ""
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        self.setMinimumWidth(STEP_WIDTH)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 10, 12, 10)
        layout.setSpacing(4)
        self.label = label("", "stepLabel", wrap=True)
        self.body = QVBoxLayout()
        self.body.setSpacing(3)
        layout.addWidget(self.label)
        layout.addLayout(self.body)
        layout.addStretch(1)

    def set_step(self, step: dict) -> None:
        self.key = step["key"]
        tone = step.get("tone") or "plain"
        self.setProperty("tone", tone if tone in ("muted", "warn", "bad") else "plain")
        repolish(self)
        self.label.setText(str(step.get("label") or "").upper())
        self.label.setStyleSheet(
            f"color: {t.tone_color(tone)};" if step["key"] == "air" and tone != "muted" else ""
        )
        clear_layout(self.body)
        if step["key"] == "who" and tone == "agent":
            self._agents(step)
        elif step["key"] == "air" and len(step.get("lines") or []) > 1:
            self._lines(step["lines"])
        else:
            color = t.tone_color(tone) if step["key"] == "fact" else None
            title = label(self._quoted(step), "stepTitle", wrap=True, color=color)
            if step["key"] == "air":
                title.setProperty("role", "radio")
            self.body.addWidget(title)
        if step.get("detail"):
            self.body.addWidget(label(step["detail"], "stepDetail", wrap=True))

    @staticmethod
    def _quoted(step: dict) -> str:
        text = str(step.get("title") or "")
        return f'"{text}"' if step["key"] == "air" and text else text

    def _agents(self, step: dict) -> None:
        agents = step.get("agents") or []
        names = " + ".join(cm.sentence(humanise(a)) for a in agents)
        if not agents or step.get("title") != names:
            # "Coach skipped · Race control": one line, the voice's colour.
            color = t.agent_text(agents[-1]) if agents else t.SOFT
            self.body.addWidget(label(step.get("title") or "", "stepTitle", wrap=True, color=color))
            return
        for i, agent in enumerate(agents):  # one per line: two names rarely fit a card
            name = _agent_label(agent)
            if i:
                name.setText(f"+ {name.text()}")
            self.body.addWidget(name)

    def _lines(self, lines: list[dict]) -> None:
        for line in lines:
            holder = QWidget()
            col = QVBoxLayout(holder)
            col.setContentsMargins(0, 0, 0, 0)
            col.setSpacing(0)
            head = _agent_label(line.get("agent"), bold=False)
            head.setStyleSheet(head.styleSheet() + " font-size: 12px;")
            col.addWidget(head)
            text = line.get("text") or ""
            body = label(f'"{text}"' if text else humanise(line.get("status")), "radio", wrap=True)
            if line.get("status") in ("dropped", "superseded", "withheld"):
                body.setStyleSheet(f"color: {t.MUTED}; text-decoration: line-through;")
            col.addWidget(body)
            self.body.addWidget(holder)

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802 - Qt API
        if event.button() == Qt.MouseButton.LeftButton:
            self.clicked.emit(self.key)
        super().mouseReleaseEvent(event)


class CallStrip(QFrame):
    """One call as five step cards with arrows between, and its time on the left."""

    step_clicked = Signal(str, str)  # call id, step key

    def __init__(
        self, call: cm.Call | None = None, parent: QWidget | None = None, *, show_time: bool = True
    ):
        super().__init__(parent)
        self.setObjectName("callStrip")
        self.call: cm.Call | None = None
        self._sig: object = None
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(8)
        self.when = label("", mono=True, color=t.INK)
        self.when.setFont(mono_font(15, QFont.Weight.Bold))
        self.lap = label("", "muted")
        time_col = QVBoxLayout()
        time_col.setSpacing(2)
        time_col.addWidget(self.when)
        time_col.addWidget(self.lap)
        time_col.addStretch(1)
        self.time_box = QWidget()
        self.time_box.setLayout(time_col)
        self.time_box.setFixedWidth(64)
        time_col.setContentsMargins(0, 8, 0, 0)
        self.time_box.setVisible(show_time)
        layout.addWidget(self.time_box)
        self.steps: list[Step] = []
        for i in range(5):
            if i:
                arrow = label("→", "arrow")
                arrow.setAlignment(Qt.AlignmentFlag.AlignCenter)
                layout.addWidget(arrow)
            step = Step()
            step.clicked.connect(self._clicked)
            self.steps.append(step)
            layout.addWidget(step, 6 if i == 4 else 4)
        if call is not None:
            self.set_call(call)

    def set_call(self, call: cm.Call) -> None:
        steps = cm.strip(call)
        sig = repr(steps)
        self.call = call
        self.when.setText(clock(call.session_time) if call.session_time is not None else "")
        self.lap.setText(f"lap {call.lap}" if call.lap is not None else "")
        if sig == self._sig:
            return  # nothing changed: keep the widgets (and the reader's place)
        self._sig = sig
        for widget, step in zip(self.steps, steps, strict=True):
            widget.set_step(step)

    def set_selected(self, selected: bool) -> None:
        self.setProperty("selected", "true" if selected else "false")
        repolish(self)
        for step in self.steps:
            repolish(step)

    def _clicked(self, key: str) -> None:
        if self.call is not None:
            self.step_clicked.emit(self.call.id, key)


class CallList(QScrollArea):
    """Strips newest first. ``set_calls`` reuses each call's strip by its id."""

    step_clicked = Signal(str, str)

    def __init__(self, parent: QWidget | None = None, *, empty: str = "No calls yet."):
        super().__init__(parent)
        self.setWidgetResizable(True)
        self.setFrameShape(QFrame.Shape.NoFrame)
        inner = QWidget()
        self.column = QVBoxLayout(inner)
        self.column.setContentsMargins(0, 0, 8, 0)
        self.column.setSpacing(10)
        self.empty = label(empty, "empty", wrap=True)
        self.column.addWidget(self.empty)
        self.column.addStretch(1)
        self.setWidget(inner)
        self.strips: dict[str, CallStrip] = {}
        self.selected: str | None = None

    def set_calls(self, calls: list[cm.Call]) -> None:
        keep = {c.id for c in calls}
        for cid in [c for c in self.strips if c not in keep]:
            self.strips.pop(cid).deleteLater()
        for i, call in enumerate(calls):
            strip = self.strips.get(call.id)
            if strip is None:
                strip = CallStrip(call)
                strip.step_clicked.connect(self._clicked)
                self.strips[call.id] = strip
            else:
                strip.set_call(call)
            if self.column.indexOf(strip) != i + 1:
                self.column.insertWidget(i + 1, strip)
        self.empty.setVisible(not calls)

    def _clicked(self, call_id: str, key: str) -> None:
        if self.selected in self.strips:
            self.strips[self.selected].set_selected(False)
        self.selected = call_id
        self.strips[call_id].set_selected(True)
        self.step_clicked.emit(call_id, key)
