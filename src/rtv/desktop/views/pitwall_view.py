"""Pitwall: why did they say that? Every call of a race, from trigger to radio.

The board, top to bottom:

- summary cards: the funnel from what the race engine noticed to what went on air,
  with the real reasons (``model.pitwall.cards``);
- every call across the race: one lane per agent plus the driver's questions, a dot
  per radio call, filled on time, hollow late (``widgets.charts.CallLanes``);
- a topic filter with the routing rules in short, beside the call strips
  (``widgets.call_strip.CallList``), newest first.

It shows the live session while it has calls, else a recorded run picked from the
sessions on the server: its race journal is folded with ``model.calls.build``, the
same way the live feeds are. Clicking a dot or any strip step shows how the call was made
(``call_opened``).
"""

from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QButtonGroup,
    QComboBox,
    QFrame,
    QHBoxLayout,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from ..model import calls as cm
from ..model import pitwall as pm
from ..model.format import num
from ..model.session import run_label
from ..theme import tokens as t
from ..widgets.call_strip import CallList
from ..widgets.charts import CallLanes
from ..widgets.common import label
from .hub import Hub

LIVE = "live"
JOURNAL_LIMIT = 100000


def funnel_text(summary: dict) -> str:
    """``summary(calls)`` in one plain sentence (the screen reader's version of the cards)."""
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


def _mono(px: int) -> str:
    """A style for big mono numbers: the app style sheet would override ``setFont``."""
    return f"font-family: {t.MONO}; font-size: {px}px; font-weight: 700;"


def _frame(name: str, border: str = t.LINE, bg: str = t.PANEL) -> QFrame:
    frame = QFrame()
    frame.setObjectName(name)
    frame.setStyleSheet(
        f"QFrame#{name} {{ background: {bg}; border: 1px solid {border};"
        f" border-radius: {t.RADIUS_CARD}px; }}"
    )
    return frame


class SummaryCard(QFrame):
    """One funnel number and what it means."""

    def __init__(self, key: str, highlight: bool = False, parent: QWidget | None = None):
        super().__init__(parent)
        self.key = key
        name = f"pwCard_{key}"
        self.setObjectName(name)
        border, bg = (t.FOCUS_LINE, t.FOCUS_BG) if highlight else (t.LINE, t.PANEL)
        self.setStyleSheet(
            f"QFrame#{name} {{ background: {bg}; border: 1px solid {border};"
            f" border-radius: {t.RADIUS_CARD}px; }}"
        )
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 12, 16, 12)
        layout.setSpacing(4)
        top = QHBoxLayout()
        top.setSpacing(8)
        self.value = label("")
        self.extra = label("")
        self.extra.setStyleSheet(f"color: {t.WARN}; {_mono(15)}")
        top.addWidget(self.value)
        top.addWidget(self.extra, 0, Qt.AlignmentFlag.AlignBottom)
        top.addStretch(1)
        layout.addLayout(top)
        self.text = label("", "soft", wrap=True)
        layout.addWidget(self.text)
        layout.addStretch(1)

    def set_card(self, card: dict) -> None:
        self.value.setText(str(card["value"]))
        late = card.get("late")
        self.extra.setText(f"· {late} late" if late else "")
        self.extra.setVisible(bool(late))
        self.text.setText(card["text"])
        muted = card["key"] in ("no_call", "skipped") or not card["value"]
        self.value.setStyleSheet(f"color: {t.MUTED if muted else t.INK}; {_mono(28)}")


class TopicButton(QPushButton):
    """One filter row: ``Strategist: fuel, stop · 9``."""

    def __init__(self, key: str, text: str, parent: QWidget | None = None):
        super().__init__(parent)
        self.key = key
        self.base = text
        self.setCheckable(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setMinimumHeight(t.HIT + 2)
        self.setStyleSheet(
            f"QPushButton {{ text-align: left; padding: 8px 12px; background: {t.PANEL};"
            f" border: 1px solid {t.LINE}; border-radius: {t.RADIUS_CONTROL}px;"
            f" color: {t.SOFT}; }}"
            f" QPushButton:checked {{ background: {t.FOCUS_BG}; border-color: {t.FOCUS_LINE};"
            f" color: {t.INK}; font-weight: 600; }}"
            f" QPushButton:hover {{ color: {t.INK}; }}"
        )

    def set_count(self, n: int) -> None:
        self.setText(f"{self.base} · {n}")


class PitwallView(QWidget):
    call_opened = Signal(object)  # model.calls.Call

    def __init__(self, hub: Hub, parent: QWidget | None = None):
        super().__init__(parent)
        self.hub = hub
        self.api = getattr(hub, "api", None)
        self.topic = "all"
        self.source: str = LIVE  # LIVE or a session id
        self.run_id: str | None = None
        self._picked = False  # the reader chose a source; stop choosing for them
        self._calls: list[cm.Call] = []
        self._sheet: dict | None = None  # the recorded run's race sheet
        self._build()
        hub.calls_changed.connect(self._on_live)
        sessions_changed = getattr(hub, "sessions_changed", None)
        if sessions_changed is not None:
            sessions_changed.connect(self._on_sessions)
        self._on_sessions()
        self._on_live()

    # ---- layout -----------------------------------------------------------------
    def _build(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 20, 24, 16)
        layout.setSpacing(14)

        head = QHBoxLayout()
        head.setSpacing(16)
        head.addWidget(label("How the pitwall worked this race", "screenTitle"))
        head.addWidget(label("Every call, from what triggered it to what you heard", "muted"))
        head.addStretch(1)
        head.addWidget(label("Showing", "muted"))
        self.source_box = QComboBox()
        self.source_box.setMinimumWidth(220)
        self.source_box.setAccessibleName("Race shown")
        self.run_box = QComboBox()
        self.run_box.setMinimumWidth(260)
        self.run_box.setAccessibleName("Pitwall run")
        self.run_box.setVisible(False)
        head.addWidget(self.source_box)
        head.addWidget(self.run_box)
        layout.addLayout(head)
        self.source_box.activated.connect(self._source_picked)
        self.run_box.activated.connect(self._run_picked)

        cards = QHBoxLayout()
        cards.setSpacing(10)
        self.cards: dict[str, SummaryCard] = {}
        for key in ("noticed", "no_call", "instant", "to_agent", "skipped", "on_air"):
            if key in ("no_call", "on_air"):
                arrow = label("→", "arrow")
                arrow.setAlignment(Qt.AlignmentFlag.AlignCenter)
                cards.addWidget(arrow)
            card = SummaryCard(key, highlight=key == "on_air")
            self.cards[key] = card
            cards.addWidget(card, 1)
        layout.addLayout(cards)
        self.funnel = label("", "muted", wrap=True)  # status and the plain-text funnel
        layout.addWidget(self.funnel)

        lanes_box = _frame("pwLanes")
        lanes_col = QVBoxLayout(lanes_box)
        lanes_col.setContentsMargins(16, 12, 16, 10)
        lanes_col.setSpacing(8)
        lanes_head = QHBoxLayout()
        lanes_head.addWidget(label("EVERY CALL ACROSS THE RACE", "stepLabel"))
        lanes_head.addStretch(1)
        lanes_head.addWidget(
            label("filled = on time · hollow = late · × = dropped · click a dot", "muted")
        )
        lanes_col.addLayout(lanes_head)
        self.lanes = CallLanes(pm.LANES)
        self.lanes.call_clicked.connect(self.focus_call)
        lanes_col.addWidget(self.lanes)
        layout.addWidget(lanes_box)

        body = QHBoxLayout()
        body.setSpacing(16)
        side = QVBoxLayout()
        side.setSpacing(8)
        side.addWidget(label("FILTER", "stepLabel"))
        self.topic_group = QButtonGroup(self)
        self.topic_group.setExclusive(True)
        self.topics: dict[str, TopicButton] = {}
        for key, text in pm.TOPICS:
            button = TopicButton(key, text)
            self.topic_group.addButton(button)
            self.topics[key] = button
            side.addWidget(button)
        self.topics["all"].setChecked(True)
        self.topic_group.buttonClicked.connect(lambda b: self.set_topic(b.key))
        rules = _frame("pwRules")
        rules_col = QVBoxLayout(rules)
        rules_col.setContentsMargins(12, 10, 12, 12)
        rules_col.setSpacing(6)
        rules_col.addWidget(label("THE RULES, IN SHORT", "stepLabel"))
        rules_col.addWidget(label(pm.RULES, "soft", wrap=True))
        side.addSpacing(6)
        side.addWidget(rules)
        side.addStretch(1)
        side_box = QWidget()
        side_box.setLayout(side)
        side.setContentsMargins(0, 0, 6, 0)
        side_scroll = QScrollArea()  # on a short screen the rules scroll, not squash
        side_scroll.setWidgetResizable(True)
        side_scroll.setFrameShape(QFrame.Shape.NoFrame)
        side_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        side_scroll.setWidget(side_box)
        side_scroll.setFixedWidth(240)
        body.addWidget(side_scroll)

        strips = QVBoxLayout()
        strips.setSpacing(8)
        self.list = CallList(empty="No calls yet. They appear as the agents work.")
        self.list.setMinimumHeight(200)
        self.list.step_clicked.connect(self._open)
        strips.addWidget(self.list, 1)
        strips.addWidget(
            label(
                "Click any step to see how the call was made.",
                "muted",
            )
        )
        body.addLayout(strips, 1)
        layout.addLayout(body, 1)

    # ---- sources: the live session or a recorded run ----------------------------
    def _on_sessions(self) -> None:
        sessions = list(getattr(self.hub, "sessions", None) or [])
        self.source_box.blockSignals(True)
        self.source_box.clear()
        self.source_box.addItem("Live session", LIVE)
        for s in sessions:
            when = (s.get("started_at") or "")[:16].replace("T", " ")
            name = s.get("track_name") or s.get("label") or s.get("kind") or "?"
            self.source_box.addItem(f"{name} · {when}".strip(" ·"), s.get("session_id"))
        index = self.source_box.findData(self.source)
        self.source_box.setCurrentIndex(max(0, index))
        self.source_box.blockSignals(False)
        if index < 0 and self.source != LIVE:
            self.show_source(LIVE)
        elif not self._picked and self.source == LIVE and not self._live_calls() and sessions:
            self.show_source(sessions[0].get("session_id"))

    def _live_calls(self) -> list[cm.Call]:
        return [c for c in self.hub.calls() if c.route != "none"]

    def _source_picked(self, index: int) -> None:
        self._picked = True
        self.show_source(self.source_box.itemData(index))

    def _run_picked(self, index: int) -> None:
        self._picked = True
        run_id = self.run_box.itemData(index)
        if run_id:
            self._load_run(run_id)

    def show_source(self, source: str | None) -> None:
        """Show the live session (``LIVE``) or the default run of a recorded session."""
        self.source = source or LIVE
        index = self.source_box.findData(self.source)
        if index >= 0:
            self.source_box.setCurrentIndex(index)
        self.run_box.setVisible(self.source != LIVE)
        if self.source == LIVE:
            self.run_id = None
            self.set_calls(self.hub.calls())
            return
        if self.api is None:
            return
        self._status("Loading the session's pitwall runs…")
        session_id = self.source

        def ok(data):
            if self.source != session_id:
                return
            data = data or {}
            runs = data.get("runs") or []
            self.run_box.clear()
            for run in runs:
                self.run_box.addItem(run_label(run), run.get("run_id"))
            if not runs:
                self.run_box.addItem("No pitwall runs in this session", None)
                self.set_calls([])
                self._status(
                    "This session has no pitwall run yet: replay it with the agents on to "
                    "record one."
                )
                return
            choice = data.get("default_run") or runs[0].get("run_id")
            self.run_box.setCurrentIndex(max(0, self.run_box.findData(choice)))
            self._load_run(choice)

        self.api.get(
            f"/sessions/{session_id}/pitwall-runs",
            ok=ok,
            err=lambda _s, d: self._status(d),
            key="pitwall-runs",
        )

    def _load_run(self, run_id: str) -> None:
        self.run_id = run_id
        session_id = self.source
        self._status("Loading the race journal…")

        def ok(data):
            if self.source != session_id or self.run_id != run_id:
                return
            records = (data or {}).get("records") or []
            self.set_calls(cm.build(records))

        self.api.get(
            f"/sessions/{session_id}/pitwall-log",
            {"run": run_id, "exclude": "state", "limit": JOURNAL_LIMIT},
            ok=ok,
            err=lambda _s, d: self._status(d),
            key="pitwall-log",
        )
        self._sheet = None

        def sheet(data) -> None:
            if self.source == session_id and self.run_id == run_id:
                self._sheet = data

        self.api.get(
            f"/sessions/{session_id}/race-sheet", {"run": run_id}, ok=sheet,
            err=lambda *_: None, key="calls-race-sheet",
        )

    def _on_live(self) -> None:
        if self.source == LIVE:
            self.set_calls(self.hub.calls())
        elif not self._picked and self._live_calls():
            self.show_source(LIVE)  # a race started: follow it unless the reader chose

    def refresh(self) -> None:
        self._on_live()

    # ---- drawing ----------------------------------------------------------------
    def _status(self, text: str) -> None:
        self.funnel.setText(text)
        self.funnel.setVisible(True)

    def set_calls(self, calls: list[cm.Call]) -> None:
        """Show these calls (a live session, or a recorded one built with ``build``)."""
        self._calls = calls
        summary = cm.summary(calls)
        # The cards say it already; the sentence stays for screen readers and the empty
        # state.
        self.funnel.setText(funnel_text(summary))
        self.funnel.setVisible(not summary["noticed"])
        self.setAccessibleDescription(funnel_text(summary))
        for card in pm.cards(calls):
            self.cards[card["key"]].set_card(card)
        self.lanes.set_points(pm.lanes(calls), pm.lap_marks(calls))
        for key, n in pm.topic_counts(calls).items():
            self.topics[key].set_count(n)
        self.list.set_calls(pm.filter_calls(calls, self.topic))

    def set_topic(self, topic: str) -> None:
        self.topic = topic
        self.topics[topic].setChecked(True)
        self.lanes.set_focus(pm.topic_lanes(topic))
        self.list.set_calls(pm.filter_calls(self._calls, topic))

    def focus_call(self, call_id: str) -> None:
        """Select a call (from the lanes): show its strip, ring its dots, open it."""
        call = self._call(call_id)
        if call is None:
            return
        if not pm.in_topic(call, self.topic):
            self.set_topic("all")
        strip = self.list.strips.get(call_id)
        if strip is not None:
            if self.list.selected in self.list.strips:
                self.list.strips[self.list.selected].set_selected(False)
            self.list.selected = call_id
            strip.set_selected(True)
            self.list.ensureWidgetVisible(strip, 0, 40)
        self.lanes.set_selected(call_id)
        self.call_opened.emit(call)

    def _call(self, call_id: str) -> cm.Call | None:
        return next((c for c in self._calls if c.id == call_id), None)

    def call_source(self) -> dict:
        """The race these calls belong to (``MainWindow.open_call``)."""
        if self.source == LIVE:
            return self.hub.call_source()
        return {
            "session_id": self.source,
            "run_id": self.run_id,
            "sheet": self._sheet,
            "calls": self._calls,
        }

    def _open(self, call_id: str, _key: str) -> None:
        call = self._call(call_id)
        if call is not None:
            self.lanes.set_selected(call_id)
            self.call_opened.emit(call)
