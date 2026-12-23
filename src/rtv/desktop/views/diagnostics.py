"""The Diagnostics drawer: the engineering view, out of the way of the race.

Model names, tool names, latencies, message ids, the architecture graph, frames and
connection details live here, not on the three screens. The drawer opens from the
app bar or from any call strip step (``show_call``), and other screens add their own
sections with ``add_section`` (the Race screen's flow graph, for example).
"""

from __future__ import annotations

from PySide6.QtCore import Signal
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from ..model import calls as cm
from ..model.format import clock, humanise, integer, num
from ..theme import tokens as t
from ..widgets.common import clear_layout, label

WIDTH = 440


def call_lines(call: cm.Call) -> list[tuple[str, str]]:
    """A call's internals as ``(heading, text)`` rows, for people debugging the agents."""
    rows: list[tuple[str, str]] = [
        ("Event", f"{call.event_type} · key {call.event_key} · journal seq {call.seq}"),
        ("When", f"{clock(call.session_time)} session time, lap {call.lap}"),
        ("Route", f"{call.route} · fact check {call.fact_check} · {call.status}"),
    ]
    for key, value in sorted(call.payload.items()):
        if not isinstance(value, (dict, list)):
            rows.append((f"payload.{key}", str(value)))
    for entry in call.agents:
        reason = f" ({entry['reason']})" if entry.get("reason") else ""
        rows.append(("Agent", f"{entry['agent']}: {entry['status']}{reason}"))
    if call.blocked:
        rows.append(("Blocked", str(call.blocked)))
    for run in call.runs:
        latency = f"{num(run['latency_ms'] / 1000, 1)} s" if run["latency_ms"] else "running"
        rows.append(
            (
                f"Run {run['run_id']}",
                f"{run['model'] or 'model?'} · {run['turns']} turns · {latency} · "
                f"outcome {run['outcome'] or 'pending'}",
            )
        )
        if run["tools"]:
            rows.append(("Tools", ", ".join(run["tools"])))
        for i, check in enumerate(run["checks"], 1):
            verdict = "ok" if check["ok"] else "failed"
            extra = " (too long)" if check.get("too_long") else ""
            rows.append((f"Check {i}", f"{verdict}{extra}"))
            for reason in check["reasons"]:
                rows.append(("", reason))
    for entry in call.radio:
        late = f", {integer(entry['late_by_s'])} s late" if entry.get("late_by_s") else ""
        who = entry["agent"] or "pitwall"
        kind = "template" if entry["instant"] else "agent"
        rows.append((f"Radio {entry['message_id']}", f"{who} · {kind} · {entry['status']}{late}"))
        if entry.get("reason"):
            rows.append(("", str(entry["reason"])))
    return rows


class CallDetails(QWidget):
    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.rows = QVBoxLayout(self)
        self.rows.setContentsMargins(0, 0, 0, 0)
        self.rows.setSpacing(4)
        self.set_call(None)

    def set_call(self, call: cm.Call | None) -> None:
        clear_layout(self.rows)
        if call is None:
            self.rows.addWidget(
                label(
                    "Click any step of a call to see its inputs and checks here.",
                    "muted",
                    wrap=True,
                )
            )
            return
        self.rows.addWidget(label(f"{call.title} · {humanise(call.event_type)}", "title"))
        for head, text in call_lines(call):
            row = QHBoxLayout()
            row.setSpacing(8)
            key = label(head, "muted")
            key.setFixedWidth(130)
            key.setWordWrap(True)
            row.addWidget(key)
            row.addWidget(label(text, mono=True, wrap=True, size=12), 1)
            self.rows.addLayout(row)


class DiagnosticsDrawer(QFrame):
    """A right-hand drawer of titled sections. Hidden until opened."""

    closed = Signal()

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.setObjectName("drawer")
        self.setFixedWidth(WIDTH)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(16, 12, 8, 12)
        outer.setSpacing(10)
        head = QHBoxLayout()
        head.addWidget(label("Diagnostics", "big"))
        head.addStretch(1)
        close = QPushButton("Close")
        close.setProperty("role", "quiet")
        close.clicked.connect(self.close_drawer)
        head.addWidget(close)
        outer.addLayout(head)
        outer.addWidget(
            label(
                "For checking how the pitwall works: models, tools, timings and ids.",
                "muted",
                wrap=True,
            )
        )
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        inner = QWidget()
        self.column = QVBoxLayout(inner)
        self.column.setContentsMargins(0, 0, 8, 0)
        self.column.setSpacing(16)
        self.column.addStretch(1)
        scroll.setWidget(inner)
        outer.addWidget(scroll, 1)
        self.sections: dict[str, QWidget] = {}
        self.details = CallDetails()
        self.add_section("call", "Selected call", self.details)
        self.hide()

    def add_section(self, key: str, title: str, widget: QWidget) -> QWidget:
        """Add (or replace) a titled section; sections stack in the order added."""
        box = QWidget()
        col = QVBoxLayout(box)
        col.setContentsMargins(0, 0, 0, 0)
        col.setSpacing(6)
        heading = label(title.upper(), "label")
        heading.setStyleSheet(f"color: {t.MUTED};")
        col.addWidget(heading)
        col.addWidget(widget)
        old = self.sections.pop(key, None)
        if old is not None:
            index = self.column.indexOf(old)
            old.setParent(None)
            old.deleteLater()
            self.column.insertWidget(index, box)
        else:
            self.column.insertWidget(self.column.count() - 1, box)
        self.sections[key] = box
        return box

    def show_call(self, call: cm.Call | None) -> None:
        self.details.set_call(call)
        self.open_drawer()

    def open_drawer(self) -> None:
        self.show()

    def close_drawer(self) -> None:
        self.hide()
        self.closed.emit()

    def toggle(self) -> None:
        if self.isVisible():
            self.close_drawer()
        else:
            self.open_drawer()
