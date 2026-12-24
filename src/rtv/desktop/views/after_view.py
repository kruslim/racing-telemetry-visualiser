"""After the race: where did the time go, and what do I work on?

Top to bottom: the result in one line, the lost time as one bar, the three most expensive
places, whether the pit wall helped, and the whole race on the race sheet. What the race
sheet, the summary and the calls say is put into words by ``rtv.desktop.model.after``.

Everything else about a race is one step away and never on the page by itself: another race
(or importing one) behind "Another race", the written debrief folded away at the bottom, and
two laps compared, the replay with its radio and the onboard video on the detail screen
(``views/review_view.py``).
"""

from __future__ import annotations

import os

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QDialog,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QMenu,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from ..model import after as model
from ..model import calls as cm
from ..model import session as session_model
from ..model import sheet as race_sheet
from ..theme import palette as pl
from ..theme.look import wear_old_look
from ..widgets.after import HelpedTable, WhereBar, WorkCard, WrittenDebrief, more_button
from ..widgets.common import clear_layout, label
from ..widgets.dialogs import QuotaDialog, agents_will_run
from ..widgets.race_sheet import RaceSheet, RowStory
from .hub import Hub
from .race_choice import RaceChoice

MAX_WIDTH = 1440

EMPTY_TEXT = (
    "Import an iRacing telemetry file (.ibt), or drive a race with RTV running, and this "
    "page shows where the time went and what to work on."
)


class AfterView(QWidget):
    call_opened = Signal(object)  # a model.calls.Call
    corner_opened = Signal(str, object)  # segment id, lap or None
    detail_opened = Signal(str, object)  # section of the detail screen, lap or None
    source_changed = Signal()  # call_source() has another race, or its sheet arrived

    def __init__(self, hub: Hub, choice: RaceChoice, parent: QWidget | None = None):
        super().__init__(parent)
        self.hub = hub
        self.api = hub.api
        self.choice = choice
        self.data: dict | None = None  # the race sheet's payload
        self.summary: dict | None = None
        self.calls: list = []
        self.sheet: dict | None = None
        self.debrief: dict | None = None
        self._lap: int | None = None  # the lap last clicked on the chosen row
        self._shown: tuple[str | None, str | None] | None = None

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        outer.addWidget(self.scroll)
        page = QWidget()
        page.setMaximumWidth(MAX_WIDTH)
        wrap = QWidget()
        centre = QHBoxLayout(wrap)
        centre.setContentsMargins(0, 0, 0, 0)
        centre.addStretch(1)
        centre.addWidget(page, 1000)
        centre.addStretch(1)
        self.scroll.setWidget(wrap)
        body = QVBoxLayout(page)
        body.setContentsMargins(pl.EDGE, 14, pl.EDGE, 32)
        body.setSpacing(28)

        body.addLayout(self._top())
        self.content = QWidget()
        content = QVBoxLayout(self.content)
        content.setContentsMargins(0, 0, 0, 0)
        content.setSpacing(32)
        body.addWidget(self.content)
        body.addStretch(1)

        self.where = _Section("")
        self.where_text = label("", "quiet", wrap=True)
        self.bar = WhereBar()
        self.where.body.addWidget(self.where_text)
        self.where.body.addWidget(self.bar)
        content.addWidget(self.where)

        self.work = _Section("Work on these next")
        self.cards = QHBoxLayout()
        self.cards.setSpacing(pl.GAP)
        self.work.body.addLayout(self.cards)
        self.keep = label("", "quiet", wrap=True)
        self.work.body.addWidget(self.keep)
        content.addWidget(self.work)

        self.help = _Section("Did the pit wall help?")
        self.helped = HelpedTable()
        self.help.body.addWidget(self.helped)
        self.help_note = label("", "quiet", wrap=True)
        self.help.body.addWidget(self.help_note)
        content.addWidget(self.help)

        self.whole = _Section("The whole race")
        row = QHBoxLayout()
        row.setSpacing(pl.GAP)
        self.table = RaceSheet()
        self.story = RowStory()
        self.story.setMinimumWidth(300)
        self.look = QPushButton()
        self.look.clicked.connect(self._look)
        self.story.foot.addSpacing(8)
        self.story.foot.addWidget(self.look)
        row.addWidget(self.table, 3)
        row.addWidget(self.story, 1)
        self.whole.body.addLayout(row)
        content.addWidget(self.whole)

        self.rest = _Section("More about this race")
        links = QHBoxLayout()
        links.setSpacing(28)
        self.read = more_button("Read the written debrief")
        self.read.clicked.connect(lambda: self.show_debrief(self.written.isHidden()))
        links.addWidget(self.read)
        for text, section in (
            ("Compare two laps", "traces"),
            ("Replay it with the radio", "replay"),
            ("Onboard video", "video"),
        ):
            link = more_button(text)
            link.clicked.connect(lambda _=False, s=section: self.detail_opened.emit(s, None))
            links.addWidget(link)
        links.addStretch(1)
        self.rest.body.addLayout(links)
        self.written = WrittenDebrief()
        self.written.hide()
        self.rest.body.addWidget(self.written)
        content.addWidget(self.rest)

        self.table.row_selected.connect(self._row)
        self.table.cell_clicked.connect(self._cell)
        self.table.lap_clicked.connect(lambda lap: self.detail_opened.emit("traces", lap))
        self.story.call_opened.connect(self._open_call)
        self.written.ref_clicked.connect(self._open_ref)
        self.written.regenerate_clicked.connect(self._write_again)
        choice.changed.connect(self._on_choice)
        choice.busy.connect(self._busy)
        choice.failed.connect(self._problem)
        self._on_choice()

    # ---- the top: the result, and another race ------------------------------
    def _top(self) -> QVBoxLayout:
        box = QVBoxLayout()
        box.setSpacing(4)
        row = QHBoxLayout()
        row.setSpacing(24)
        self.title = label("", "headline", wrap=True)
        row.addWidget(self.title, 1)
        self.other = QPushButton("Another race")
        self.menu = QMenu(self.other)
        self.menu.aboutToShow.connect(self._fill_menu)
        self.other.setMenu(self.menu)
        row.addWidget(self.other, 0, Qt.AlignmentFlag.AlignTop)
        box.addLayout(row)
        self.facts = label("", "lead", wrap=True)
        box.addWidget(self.facts)
        self.status = label("", "quiet", wrap=True)
        self.status.hide()
        box.addWidget(self.status)
        self.progress = QProgressBar()
        self.progress.setRange(0, 1000)
        self.progress.setTextVisible(False)
        self.progress.setFixedHeight(6)
        self.progress.hide()
        box.addWidget(self.progress)
        return box

    def _fill_menu(self) -> None:
        self.menu.clear()
        for s in self.hub.sessions:
            action = self.menu.addAction(model.race_label(s))
            action.setCheckable(True)
            action.setChecked(s.get("session_id") == self.choice.session_id)
            action.triggered.connect(
                lambda _=False, sid=s.get("session_id"): self.choice.select(sid)
            )
        if len(self.choice.runs) > 1:
            runs = self.menu.addMenu("Runs of the pit wall over this race")
            for r in self.choice.runs:
                action = runs.addAction(session_model.run_label(r))
                action.setCheckable(True)
                action.setChecked(r.get("run_id") == self.choice.run_id)
                action.triggered.connect(
                    lambda _=False, rid=r.get("run_id"): self.choice.select(
                        self.choice.session_id, rid
                    )
                )
        if self.hub.sessions:
            self.menu.addSeparator()
        self.menu.addAction("Import a race (.ibt)", self.import_race)
        if self.choice.session_id:
            self.menu.addAction("Run the pit wall over this race again", self.record)

    def import_race(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self,
            "Import an iRacing telemetry file",
            os.path.expanduser("~/Documents/iRacing/telemetry"),
            "iRacing telemetry (*.ibt)",
        )
        if path:
            self.choice.import_file(path)

    def record(self) -> None:
        if agents_will_run(self.hub.status):
            dialog = wear_old_look(QuotaDialog(self.hub.status, self))
            if dialog.exec() != QDialog.DialogCode.Accepted:
                return
        self.choice.record()

    def _busy(self, text: str, fraction: float | None) -> None:
        self.status.setText(text)
        self.status.setVisible(bool(text))
        self.progress.setVisible(fraction is not None)
        self.progress.setValue(int(1000 * (fraction or 0)))

    def _problem(self, text: str) -> None:
        self.status.setText(text)
        self.status.setVisible(bool(text))

    # ---- loading ---------------------------------------------------------------
    def showEvent(self, event) -> None:  # noqa: N802 - Qt API
        super().showEvent(event)
        self.choice.refresh()

    def _on_choice(self) -> None:
        now = (self.choice.session_id, self.choice.run_id)
        if now != self._shown:  # else: the same race with more laps in it, keep it on screen
            self._shown = now
            self.data = self.summary = self.sheet = self.debrief = None
            self.calls = []
            self._lap = None
            self.table.selected = None
            self.keep.hide()
            self.show_debrief(False)
            self.status.hide()
            self.source_changed.emit()
        session_id, run_id = now
        if session_id is None:
            self.render()
            return
        params = {"run": run_id}
        self._ask(f"/sessions/{session_id}/race-sheet", params, "after-sheet", self._on_sheet,
                  lambda detail: self._problem(f"The race sheet is not available: {detail}"))
        if run_id is not None:
            self._ask(f"/sessions/{session_id}/summary", params, "after-summary",
                      self._on_summary)
            self._ask(
                f"/sessions/{session_id}/pitwall-log",
                {**params, "exclude": "state", "limit": 100000},
                "after-log",
                self._on_log,
            )
            self._ask(f"/sessions/{session_id}/debrief/board", params, "after-board",
                      self._on_board)
        self.render()

    def _ask(self, path: str, params: dict, key: str, ok, err=None) -> None:
        asked = self._shown

        def answer(data) -> None:
            if asked == self._shown:
                ok(data)

        def refused(_status, detail) -> None:
            if asked == self._shown and err is not None:
                err(detail)

        self.api.get(path, params, ok=answer, err=refused, key=key)

    def _on_sheet(self, data) -> None:
        self.data = data
        self.render()
        self.source_changed.emit()

    def _on_summary(self, data) -> None:
        self.summary = data
        self.render()

    def _on_log(self, data) -> None:
        self.calls = cm.build((data or {}).get("records") or [])
        self.render()

    def _on_board(self, data) -> None:
        """The one thing the board knows and the sheet does not: what already went well."""
        good = next((f for f in (data or {}).get("focus") or [] if f["kind"] == "keep_doing"), None)
        self.keep.setText(f"Keep doing this: {good['title']}. {good['body']}" if good else "")
        self.keep.setVisible(good is not None)

    # ---- drawing ---------------------------------------------------------------
    def render(self) -> None:
        if self.choice.session_id is None:
            self.title.setText("No race to look at yet")
            self.facts.setText(EMPTY_TEXT)
            self.other.setText("Import a race")
            self.content.hide()
            return
        self.other.setText("Another race")
        if self.data is None:
            self.title.setText("Reading the race")
            self.facts.setText("")
            self.content.hide()
            return
        self.content.show()
        title, facts = model.headline(self.data, self.summary)
        self.title.setText(title)
        self.facts.setText(facts)

        where = model.where(self.data)
        self.where.setVisible(where is not None)
        if where:
            self.where.title.setText(where["title"])
            self.where_text.setText(where["text"])
            self.bar.set_parts(where["parts"])

        cards = model.work_on(self.data, self.calls)
        clear_layout(self.cards)
        self.work.setVisible(bool(cards))
        for card in cards:
            widget = WorkCard(card)
            widget.opened.connect(self._open_corner)
            self.cards.addWidget(widget, 1)

        agents = self.choice.run().get("has_agents") is not False
        helped = model.helped(self.data, self.calls if agents else [])
        self.helped.set_rows(helped["rows"])
        self.help_note.setText(helped["note"])

        self.sheet = race_sheet.build(self.data, self.calls)
        self.table.set_sheet(self.sheet)
        if self._lap is None and cards and self.table.selected == "fuel":
            self.table.set_selected(cards[0]["id"])  # open on what cost most
        self._story()

    def _story(self) -> None:
        row = self.table.row()
        rounds = race_sheet.rounds(self.data, self.calls, row["id"]) if row else []
        if self.choice.run_id is None:  # nobody was listening: there is no silence to explain
            rounds = [{**r, "silent": ""} for r in rounds]
        self.story.set_story(row, rounds)
        corner = bool(row) and row["kind"] in ("corner", "run")
        self.look.setVisible(corner)
        if corner:
            lap = self._lap or model.lap_to_open(self.data, self.calls, row["id"])
            self.look.setText(f"Look at lap {lap} there" if lap else "Look at it there")

    # ---- going elsewhere -------------------------------------------------------
    def call_source(self) -> dict:
        """What this screen shows, for the screens it opens."""
        return {
            "session_id": self.choice.session_id,
            "run_id": self.choice.run_id,
            "sheet": self.data,
            "calls": self.calls,
        }

    def _row(self, _row_id: str) -> None:
        self._lap = None
        self._story()

    def _cell(self, _row_id: str, lap: int) -> None:
        self._lap = lap
        self._story()

    def _look(self) -> None:
        row = self.table.row()
        if row:
            self._open_corner(row["id"], self._lap)

    def _open_corner(self, segment_id: str, lap: int | None = None) -> None:
        self.corner_opened.emit(
            segment_id, lap or model.lap_to_open(self.data, self.calls, segment_id)
        )

    def _open_call(self, call_id: str) -> None:
        call = next((c for c in self.calls if c.id == call_id), None)
        if call is not None:
            self.call_opened.emit(call)

    # ---- the written debrief -----------------------------------------------------
    def show_debrief(self, on: bool) -> None:
        self.written.setVisible(on)
        self.read.setText("Close the written debrief" if on else "Read the written debrief")
        if on and self.debrief is None:
            self._set_debrief(None)
            if self.choice.run_id is not None:
                self._ask(f"/sessions/{self.choice.session_id}/debrief",
                          {"run": self.choice.run_id}, "after-debrief", self._set_debrief)

    def _set_debrief(self, doc) -> None:
        self.debrief = doc
        names = {
            s["label"]: s["name"]
            for s in (self.data or {}).get("segments") or []
            if s["kind"] == "corner" and s.get("name")
        }
        self.written.set_debrief(doc, self.choice.run_id, names)

    def _write_again(self) -> None:
        self.written.set_busy("Writing the debrief. This can take a minute.")
        asked = self._shown

        def ok(doc) -> None:
            if asked == self._shown:
                self._set_debrief(doc)

        def err(_status, detail) -> None:
            if asked == self._shown:
                self._set_debrief(self.debrief)
                self._problem(f"The debrief was not written: {detail}")

        self.api.post(f"/sessions/{self.choice.session_id}/debrief", None,
                      {"run": self.choice.run_id}, ok=ok, err=err)

    def _open_ref(self, ref: dict) -> None:
        corners = {s["id"] for s in (self.data or {}).get("segments") or []}
        if ref.get("corner") in corners:
            self._open_corner(ref["corner"], ref.get("lap"))
        elif ref.get("lap") is not None:
            self.detail_opened.emit("traces", ref["lap"])


class _Section(QFrame):
    """A heading and what is under it."""

    def __init__(self, title: str):
        super().__init__()
        self.body = QVBoxLayout(self)
        self.body.setContentsMargins(0, 0, 0, 0)
        self.body.setSpacing(10)
        self.title = label(title, "title")
        self.body.addWidget(self.title)
