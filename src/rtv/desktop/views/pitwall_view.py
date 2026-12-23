"""Pitwall: why did they say that? Every call of the session as a call strip.

A first version from the app shell: the funnel in one line, an agent filter and the
strips of the live session, newest first. The Pitwall screen build replaces the body
(summary cards, the race-long lanes, topic filters); keep the ``call_opened`` signal,
which the main window wires to the Diagnostics drawer.
"""

from __future__ import annotations

from PySide6.QtCore import Signal
from PySide6.QtWidgets import QButtonGroup, QHBoxLayout, QPushButton, QVBoxLayout, QWidget

from ..model import calls as cm
from ..model.activity import AGENTS
from ..model.format import humanise, num
from ..widgets.call_strip import CallList
from ..widgets.common import label
from .hub import Hub


def funnel_text(summary: dict) -> str:
    """``summary(calls)`` in one plain sentence."""
    if not summary["noticed"]:
        return "Nothing noticed yet. Calls appear here as the race engine spots things."
    mean = summary["mean_run_s"]
    avg = f", {num(mean, 1)} s on average" if mean is not None else ""
    late = f", {summary['late']} late" if summary["late"] else ""
    return (
        f"The race engine noticed {summary['noticed']} things. {summary['no_call']} needed no "
        f"call, {summary['instant']} got an instant fixed phrase, {summary['to_agent']} went "
        f"to an AI agent{avg}, {summary['skipped']} were skipped. "
        f"{summary['on_air']} calls went on air{late}."
    )


class PitwallView(QWidget):
    call_opened = Signal(object)  # model.calls.Call

    def __init__(self, hub: Hub, parent: QWidget | None = None):
        super().__init__(parent)
        self.hub = hub
        self.agent: str | None = None
        self._calls: list[cm.Call] = []
        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 20, 24, 16)
        layout.setSpacing(14)
        head = QHBoxLayout()
        head.setSpacing(16)
        head.addWidget(label("How the pitwall worked this race", "screenTitle"))
        head.addWidget(label("Every call, from what triggered it to what you heard", "muted"))
        head.addStretch(1)
        layout.addLayout(head)
        self.funnel = label("", "soft", wrap=True)
        layout.addWidget(self.funnel)

        filters = QHBoxLayout()
        filters.setSpacing(6)
        self.filter_group = QButtonGroup(self)
        for i, (key, name) in enumerate([("", "All calls")] + [(a, humanise(a)) for a in AGENTS]):
            button = QPushButton(name[:1].upper() + name[1:])
            button.setCheckable(True)
            button.setProperty("role", "quiet")
            button.setProperty("agent", key)
            self.filter_group.addButton(button, i)
            filters.addWidget(button)
            if not key:
                button.setChecked(True)
        filters.addStretch(1)
        layout.addLayout(filters)
        self.filter_group.buttonClicked.connect(self._filter)

        self.list = CallList(empty="No calls yet. They appear as the agents work.")
        self.list.step_clicked.connect(self._open)
        layout.addWidget(self.list, 1)
        layout.addWidget(label("Click any step to open its details in Diagnostics.", "muted"))
        hub.calls_changed.connect(self.refresh)
        self.refresh()

    def refresh(self) -> None:
        self.set_calls(self.hub.calls())

    def set_calls(self, calls: list[cm.Call]) -> None:
        """Show these calls (a live session, or a recorded one built with ``build``)."""
        self._calls = calls
        self.funnel.setText(funnel_text(cm.summary(calls)))
        self.list.set_calls(cm.visible(calls, self.agent))

    def _filter(self, button: QPushButton) -> None:
        self.agent = button.property("agent") or None
        self.set_calls(self._calls)

    def _open(self, call_id: str, _key: str) -> None:
        call = next((c for c in self._calls if c.id == call_id), None)
        if call is not None:
            self.call_opened.emit(call)
