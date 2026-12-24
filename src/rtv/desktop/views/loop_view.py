"""How a call was made: one call, from the car noticing something to what the driver did.

It is opened from a call (``MainWindow.open_call``), live or from a recorded run, and shows
the six steps of :func:`rtv.desktop.model.loop.build`, where the time went, the agent's full
reason, and real moments of the same race that stopped earlier in the loop.

The drafts and the looked-up numbers are only in the race journal, so they are fetched for
the one call shown; until they are here, or without a journal, the page says the same with
less detail. A live call that is still being made is followed.
"""

from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from ..model import loop as lm
from ..model.calls import Call
from ..model.format import integer
from ..theme import palette as pl
from ..theme.look import look
from ..widgets.common import clear_layout, label
from ..widgets.loop import AGAIN, Arrow, Example, StepCard, TimeBar, whole
from .hub import Hub

#: Under this width the six steps stand in two rows, without the arrows.
WIDE = 1100
#: Journal records are asked for from just before the event to this long after it aired (s).
AFTER_S = 60.0


class LoopView(QWidget):
    back = Signal()
    details_opened = Signal(object)  # a model.calls.Call: its internals, in Diagnostics

    def __init__(self, hub: Hub, parent: QWidget | None = None):
        super().__init__(parent)
        self.hub = hub
        self.call: Call | None = None
        self.source: dict = {}
        self.records: list[dict] = []
        self._live = True
        self._asked: tuple | None = None
        self._others: list[dict] | None = None

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        outer.addWidget(self.scroll)
        page = QWidget()
        self.scroll.setWidget(page)
        col = QVBoxLayout(page)
        col.setContentsMargins(pl.EDGE, 8, pl.EDGE, pl.EDGE)
        col.setSpacing(0)

        head = QHBoxLayout()
        head.setSpacing(24)
        words = QVBoxLayout()
        words.setSpacing(4)
        self.title = label("", "screen", wrap=True)
        self.sub = label("", "leadquiet", wrap=True)
        words.addWidget(self.title)
        words.addWidget(self.sub)
        head.addLayout(words, 1)
        self.details_button = QPushButton("Every technical detail")
        self.details_button.setProperty("role", "tab")
        self.details_button.clicked.connect(lambda: self.details_opened.emit(self.call))
        self.back_button = QPushButton("Back")
        self.back_button.clicked.connect(self.back)
        for button in (self.details_button, self.back_button):
            head.addWidget(button, 0, Qt.AlignmentFlag.AlignBottom)
        col.addLayout(head)
        col.addSpacing(18)

        self.sent_back = Arrow(above=True)
        col.addWidget(self.sent_back)
        self.steps = QGridLayout()
        self.steps.setSpacing(12)
        self.cards = [StepCard() for _ in range(6)]
        col.addLayout(self.steps)
        self.again = Arrow(above=False)
        col.addWidget(self.again)
        self.again_text = label(AGAIN, "strong", wrap=True)
        self.again_text.setContentsMargins(0, 12, 0, 0)
        col.addWidget(self.again_text)
        self._wide: bool | None = None

        col.addSpacing(24)
        self.below = QFrame()
        self.below.setObjectName("sheet")
        row = QHBoxLayout(self.below)
        row.setContentsMargins(20, 18, 20, 18)
        row.setSpacing(32)
        self.time_box = QWidget()
        box = QVBoxLayout(self.time_box)
        box.setContentsMargins(0, 0, 0, 0)
        box.setSpacing(8)
        self.time_title = label("", "place", wrap=True)
        self.bar = TimeBar()
        self.time_text = label("", wrap=True)
        for widget in (self.time_title, self.bar, self.time_text):
            box.addWidget(widget)
        box.addStretch(1)
        self.reason_box = QWidget()
        box = QVBoxLayout(self.reason_box)
        box.setContentsMargins(0, 0, 0, 0)
        box.setSpacing(8)
        self.reason_title = label("", "place", wrap=True)
        self.reason_text = label("", wrap=True)
        self.risks = label("", "quiet", wrap=True)
        for widget in (self.reason_title, self.reason_text, self.risks):
            box.addWidget(widget)
        box.addStretch(1)
        row.addWidget(self.time_box, 1)
        row.addWidget(self.reason_box, 1)
        col.addWidget(self.below)

        col.addSpacing(28)
        self.others_title = label("Not every problem goes all the way round", "title", wrap=True)
        col.addWidget(self.others_title)
        col.addSpacing(16)
        self.others = QHBoxLayout()
        self.others.setSpacing(24)
        col.addLayout(self.others)
        col.addStretch(1)

        hub.calls_changed.connect(self._follow)
        look().changed.connect(lambda: self._paint(force=True))
        self._place()

    # ---- what is shown -------------------------------------------------
    def open_call(self, call: Call, source: dict | None = None) -> None:
        """Show ``call``. ``source`` says where it comes from: ``{session_id, run_id, sheet,
        calls}`` (``Hub.call_source``); by default the live session."""
        self._live = source is None or bool(source.get("live"))
        self.source = source or self.hub.call_source()
        self.call = call
        self.records = []
        self._asked = None
        self.scroll.verticalScrollBar().setValue(0)
        self._paint()
        self._load()

    def call_source(self) -> dict:
        """The race this call is from, so the header names that one."""
        return self.source

    def _follow(self) -> None:
        """Keep up with a live call: its ids change as the feeds grow, its event does not."""
        if self.call is None or not self._live:
            return
        source = self.hub.call_source()
        if source["session_id"] != self.source.get("session_id"):
            return  # another session has started; keep showing this call
        found = next(
            (c for c in source["calls"]
             if (c.event_key, c.session_time) == (self.call.event_key, self.call.session_time)),
            None,
        )
        if found is None:
            return
        self.source, self.call = source, found
        if self.isVisible():
            self._paint()
            self._load()

    def showEvent(self, event) -> None:  # noqa: N802 - Qt API
        super().showEvent(event)
        self._follow()

    def _load(self) -> None:
        """Fetch this call's journal records, again whenever the call has moved on."""
        call, session, run = self.call, self.source.get("session_id"), self.source.get("run_id")
        if call is None or not session or not run or call.session_time is None:
            return
        entry = lm.main_entry(call)
        checks = sum(len(r["checks"]) for r in call.runs)
        stage = (session, run, call.event_key, call.session_time, call.status, checks,
                 entry["status"] if entry else None)
        if stage == self._asked:
            return
        self._asked = stage
        last = max([call.session_time, *(r["air_time"] or 0 for r in call.radio)])

        def ok(data) -> None:
            if self._asked == stage:
                self.records = (data or {}).get("records") or []
                self._paint()

        self.hub.api.get(
            f"/sessions/{session}/pitwall-log",
            {
                "run": run, "kinds": ",".join(lm.KINDS),
                "from": max(0.0, call.session_time - 1), "to": last + AFTER_S,
            },
            ok=ok,
            err=lambda *_: None,  # the page stands without it
            key="loop-journal",
        )

    # ---- painting ------------------------------------------------------
    def resizeEvent(self, event) -> None:  # noqa: N802 - Qt API
        super().resizeEvent(event)
        self._place()

    def _place(self) -> None:
        wide = self.width() >= WIDE
        if wide != self._wide:
            self._wide = wide
            for i, card in enumerate(self.cards):
                self.steps.addWidget(card, *((0, i) if wide else divmod(i, 3)))
            for i in range(6):
                self.steps.setColumnStretch(i, 1 if wide or i < 3 else 0)
        self.sent_back.setVisible(wide and bool(self.sent_back.text))
        self.again.setVisible(wide)
        self.again_text.setVisible(not wide)

    def _paint(self, *, force: bool = False) -> None:
        if self.call is None:
            return
        page = lm.build(
            self.source.get("sheet"), self.source.get("calls"), self.call, self.records,
            self.hub.lap() if self._live else None,
        )
        self.title.setText(page["title"])
        self.sub.setText(page["sub"])
        n = page["sent_back"]
        times = "once" if n == 1 else "twice" if n == 2 else f"{n} times"
        self.sent_back.set_text(f"Sent back {times}" if n else "")
        for card, step in zip(self.cards, page["steps"], strict=True):
            card.set_step(step, force=force)
        self._place()

        spent, reason = page["spent"], page["reason"]
        shown = spent is not None and bool(spent["parts"])
        self.time_box.setVisible(shown)
        if shown:
            n = integer(spent["total"])
            self.time_title.setText(f"Where the {n} second{'' if n == '1' else 's'} went")
            self.bar.set_parts(spent["parts"])
            self.time_text.setText(page["spent_text"])
        self.reason_box.setVisible(reason is not None)
        if reason is not None:
            self.reason_title.setText(reason["title"])
            self.reason_text.setText(whole(reason["text"]))
            named = "Risks it named: " if len(reason["risks"]) > 1 else "Risk it named: "
            self.risks.setText(named + " ".join(reason["risks"]) if reason["risks"] else "")
            self.risks.setVisible(bool(reason["risks"]))
        self.below.setVisible(shown or reason is not None)

        if page["others"] != self._others:
            self._others = page["others"]
            clear_layout(self.others)
            for item in page["others"]:
                self.others.addWidget(Example(item), 1)
            self.others_title.setVisible(bool(page["others"]))
