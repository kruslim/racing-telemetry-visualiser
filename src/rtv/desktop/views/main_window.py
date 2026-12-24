"""The main window: the header, the screens, and the drawer for engineering detail.

The header says which track, car and lap this is and switches between the screens; each
answers one question. ``race``: what do I do now. ``after``: where did the time go and what
do I work on. ``cockpit``: the one thing to know while driving, in big text; F11 or "Full
screen" shows it without the header, and Esc brings the header back. ``corner``: what did I
do in this corner. ``loop``: how was this call made. The last two have no tab, because they
are opened from another screen. ``calls``: every call of a race in one list. Everything that
is not about the race (starting a replay or live capture, the camera, the radio, AI controls,
Diagnostics, the API docs) is behind "More".

A screen is a widget added with :meth:`MainWindow.add_screen`; what it needs from the
window it may define:

* ``call_opened = Signal(object)`` with a ``model.calls.Call``: shows how it was made. A
  screen that does not show the live session also defines ``call_source()``, which returns
  the race its calls belong to: ``{"session_id", "run_id", "sheet", "calls"}``.
* ``corner_opened = Signal(str, object)`` with a segment id and a lap or ``None``: opens the
  ``corner`` screen through its ``open_corner(segment_id, lap, source)``.

The list of every call and the detail screen (``detail``, opened from After the race) still
show the views of the previous design, in their own dark stylesheet.
"""

from __future__ import annotations

from PySide6.QtCore import QSettings, Qt, QUrl
from PySide6.QtGui import QDesktopServices, QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QApplication,
    QButtonGroup,
    QDialog,
    QHBoxLayout,
    QMainWindow,
    QMenu,
    QPushButton,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from ..model import shell
from ..theme import palette as pl
from ..theme.look import look, old_look, wear_old_look
from ..widgets.common import label
from ..widgets.dialogs import AiControls, QuotaDialog, agents_will_run
from ..widgets.start import StartDialog
from .after_view import AfterView
from .cockpit_view import CockpitView
from .corner_view import CornerView
from .diagnostics import DiagnosticsDrawer
from .hub import Hub
from .loop_view import LoopView
from .onboard_window import OnboardWindow
from .pitwall_view import PitwallView
from .race_choice import RaceChoice
from .race_panels import RacePanels
from .race_view import RaceView
from .radio_window import RadioWindow
from .review_view import ReviewView

#: Names screens had before; ``show_screen`` still takes them.
OLD_KEYS = {"pitwall": "calls", "debrief": "after"}


class MainWindow(QMainWindow):
    def __init__(
        self,
        hub: Hub,
        *,
        embedded: bool = True,
        reduced_motion: bool = False,
        server_note: str = "",
    ):
        super().__init__()
        self.hub = hub
        self.setWindowTitle("RTV — Racing Telemetry Visualiser")
        self.resize(1680, 1000)
        root = QWidget()
        root.setObjectName("window")
        self.setCentralWidget(root)
        layout = QVBoxLayout(root)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        self.bar = self._header()
        layout.addWidget(self.bar)

        body = QHBoxLayout()
        body.setContentsMargins(0, 0, 0, 0)
        body.setSpacing(0)
        self.pages = QStackedWidget()
        body.addWidget(self.pages, 1)
        self.diagnostics = wear_old_look(DiagnosticsDrawer())
        body.addWidget(self.diagnostics)
        layout.addLayout(body, 1)

        self.screens: dict[str, QWidget] = {}
        self._tabs_by_key: dict[str, QPushButton] = {}
        self._page_of: dict[str, QWidget] = {}
        self._key = "race"
        self._opened_from = "race"  # where "Back" on the loop screen goes
        self._corner_from = "after"  # the screen One corner was opened from
        self.race = RaceView(hub)
        self.loop = LoopView(hub)
        self.pitwall = PitwallView(hub)
        self.choice = RaceChoice(hub, self, embedded=embedded)
        self.after = AfterView(hub, self.choice)
        self.corner = CornerView(hub, embedded=embedded)
        self.review = ReviewView(hub, self.choice, embedded=embedded)
        self.add_screen("race", self.race, tab="Race")
        self.add_screen("after", self.after, tab="After the race")
        self.add_screen("corner", self.corner)
        self.add_screen("detail", self.review, page=old_look(self.review))
        self.review.attach_diagnostics(self.diagnostics)
        self.after.detail_opened.connect(self.open_detail)
        self.after.source_changed.connect(self._title)
        self.review.back.connect(lambda: self.show_screen("after"))
        self.corner.back.connect(lambda: self.show_screen(self._corner_from))
        self.cockpit = CockpitView(hub)
        self.add_screen("cockpit", self.cockpit, tab="Cockpit")
        self.add_screen("loop", self.loop)
        self.add_screen("calls", self.pitwall, page=old_look(self.pitwall))
        self.show_screen("race")

        # Without this the first button in the header opens with a focus ring round it.
        root.setFocusPolicy(Qt.FocusPolicy.ClickFocus)
        root.setFocus()
        self.panels = RacePanels(hub, self, reduced_motion=reduced_motion)
        self.panels.attach(self.diagnostics)
        self._app_section(server_note)
        self.radio_window: RadioWindow | None = None
        self.onboard_window: OnboardWindow | None = None
        self.controls: AiControls | None = None
        self.start_dialog: StartDialog | None = None
        self.race.replay_wanted.connect(self.open_start)
        self.race.live_wanted.connect(hub.start_live)
        self.race.live_stopped.connect(hub.stop_live)
        self.loop.back.connect(lambda: self.show_screen(self._opened_from))
        self.loop.details_opened.connect(self._call_details)
        self.diagnostics.closed.connect(lambda: self.diagnostics_action.setChecked(False))
        QShortcut(QKeySequence("Ctrl+R"), self, self.open_radio)
        QShortcut(QKeySequence("Ctrl+D"), self, self.diagnostics_action.toggle)
        QShortcut(QKeySequence("F11"), self, self.toggle_full)
        self._leave_full = QShortcut(QKeySequence("Esc"), self, lambda: self.set_full(False))
        self._leave_full.setEnabled(False)
        hub.status_changed.connect(self._status)
        hub.state_changed.connect(self._title)
        hub.sheet_changed.connect(self._title)
        self._title()

        settings = QSettings("RTV", "Desktop")
        geometry = settings.value("geometry")
        if geometry is not None:
            self.restoreGeometry(geometry)

    # ---- the header ----------------------------------------------------
    def _header(self) -> QWidget:
        bar = QWidget()
        row = QHBoxLayout(bar)
        row.setContentsMargins(pl.EDGE, 10, pl.EDGE, 10)
        row.setSpacing(20)
        self.place = label("", "place")
        self.where = label("", "quiet")
        row.addWidget(self.place)
        row.addWidget(self.where)
        row.addStretch(1)
        self._tab_row = QHBoxLayout()
        self._tab_row.setSpacing(4)
        row.addLayout(self._tab_row)
        self.tabs = QButtonGroup(self)
        self.tabs.setExclusive(True)

        buttons = QHBoxLayout()
        buttons.setSpacing(8)
        self.full_button = QPushButton("Full screen")
        self.full_button.setToolTip("F11. Esc brings the header back.")
        self.full_button.clicked.connect(lambda: self.set_full(True))
        self.full_button.hide()
        self.night_button = QPushButton()
        self.night_button.clicked.connect(
            lambda: look().set_night(not look().night, remember=True)
        )
        look().changed.connect(self._night_label)
        self._night_label()
        more = QPushButton("More")
        self.more = QMenu(more)
        self.more.addAction("Replay or go live", self.open_start)
        self.more.addAction("Onboard camera", self.open_onboard)
        self.more.addSeparator()
        #: On: the app says the radio calls. "--mute" starts with it off.
        self.speak_action = self.more.addAction("Speak calls aloud")
        self.speak_action.setCheckable(True)
        self.speak_action.setChecked(True)
        self.speak_action.toggled.connect(lambda on: self.hub.radio.set_master_muted(not on))
        if not self.hub.speaker.available:
            self.speak_action.setText("Speak calls aloud (no voice on this computer)")
            self.speak_action.setEnabled(False)
        self.more.addAction("Radio window", self.open_radio).setShortcut("Ctrl+R")
        self.more.addAction("AI controls", self.open_controls)
        self.more.addSeparator()
        self.more.addAction("Every call", lambda: self.show_screen("calls"))
        self.diagnostics_action = self.more.addAction("Diagnostics")
        self.diagnostics_action.setShortcut("Ctrl+D")
        self.diagnostics_action.setCheckable(True)
        self.diagnostics_action.toggled.connect(self._drawer)
        # The window's own shortcuts do the work; the menu only shows the keys.
        for action in self.more.actions():
            action.setShortcutContext(Qt.ShortcutContext.WidgetShortcut)
        more.setMenu(self.more)
        for button in (self.full_button, self.night_button, more):
            button.setFocusPolicy(Qt.FocusPolicy.TabFocus)
        buttons.addWidget(self.full_button)
        buttons.addWidget(self.night_button)
        buttons.addWidget(more)
        row.addLayout(buttons)
        return bar

    def _night_label(self) -> None:
        other = "Day" if look().night else "Night"
        self.night_button.setText(other)
        self.night_button.setAccessibleName(f"Switch to the {other.lower()} colours")

    def _title(self) -> None:
        source = self._source(self._key)
        live = ((self.hub.state or {}).get("session") or {}).get("session_id")
        if source and source.get("sheet") and source.get("session_id") != live:
            place, where = shell.recorded(source["sheet"])
        else:
            place, where = shell.header(self.hub.state, self.hub.sheet_data)
        self.place.setText(place)
        self.where.setText(where)

    # ---- screens -------------------------------------------------------
    def add_screen(
        self, key: str, widget: QWidget, *, tab: str | None = None, page: QWidget | None = None
    ) -> None:
        """Add a screen, or replace the one with this key.

        ``tab`` is its text in the header; a screen without one is only opened from
        another screen. ``page`` is what goes on the page when that is not ``widget``
        itself. Tabs get Ctrl+1, Ctrl+2, ... in the order they were added.
        """
        old = self._page_of.pop(key, None)
        page = page or widget
        if old is not None:
            self.pages.insertWidget(self.pages.indexOf(old), page)
            self.pages.removeWidget(old)
            old.deleteLater()
        else:
            self.pages.addWidget(page)
        self.screens[key] = widget
        self._page_of[key] = page
        if tab is not None and key not in self._tabs_by_key:
            button = QPushButton(tab)
            button.setCheckable(True)
            button.setProperty("role", "tab")
            button.setFocusPolicy(Qt.FocusPolicy.TabFocus)
            button.setAccessibleName(f"{tab} screen")
            button.clicked.connect(lambda _=False, k=key: self.show_screen(k))
            self.tabs.addButton(button)
            self._tab_row.addWidget(button)
            self._tabs_by_key[key] = button
            keys = QKeySequence(f"Ctrl+{len(self._tabs_by_key)}")
            QShortcut(keys, self, lambda k=key: self.show_screen(k))
        signal = getattr(widget, "call_opened", None)
        if signal is not None:
            signal.connect(lambda call, k=key: self.open_call(call, k))
        signal = getattr(widget, "corner_opened", None)
        if signal is not None:
            signal.connect(lambda i, lap, k=key: self.open_corner(i, lap, k))

    def _source(self, key: str) -> dict | None:
        """The race the screen shows, when it can show another one than the race on air."""
        ask = getattr(self.screens.get("after" if key == "detail" else key), "call_source", None)
        return ask() if callable(ask) else None

    def screen(self, key: str) -> QWidget:
        return self.screens[OLD_KEYS.get(key, key)]

    def show_screen(self, key: str) -> None:
        key = OLD_KEYS.get(key, key)
        if key != "cockpit":
            self.set_full(False)
        self.full_button.setVisible(key == "cockpit")
        self.pages.setCurrentWidget(self._page_of[key])
        self._key = key
        self._title()
        button = self._tabs_by_key.get(key)
        # A screen without a tab leaves no tab marked: none of them is what is shown.
        self.tabs.setExclusive(False)
        for other in self._tabs_by_key.values():
            other.setChecked(other is button)
        self.tabs.setExclusive(True)

    # ---- the Cockpit without the header --------------------------------
    @property
    def full(self) -> bool:
        return self.bar.isHidden()

    def set_full(self, on: bool) -> None:
        """Fill the display with the Cockpit, or go back to the window as it was."""
        if on == self.full:
            return
        if on:
            self.diagnostics_action.setChecked(False)
            self._was_maximized = self.isMaximized()
        self.bar.setVisible(not on)
        self._leave_full.setEnabled(on)
        if on:
            self.showFullScreen()
        elif self._was_maximized:
            self.showMaximized()
        else:
            self.showNormal()

    def toggle_full(self) -> None:
        if not self.full:
            self.show_screen("cockpit")
        self.set_full(not self.full)

    # ---- one call, one corner ------------------------------------------
    def open_call(self, call, opened_from: str | None = None) -> None:
        """Show how one call (``model.calls.Call``) was made; "Back" returns to the screen
        ``opened_from``."""
        source = self._source(opened_from or "")
        if opened_from is not None:
            self._opened_from = opened_from
        loop = self.screens["loop"]
        loop.open_call(call, source)
        self.show_screen("loop")

    def _call_details(self, call) -> None:
        self.diagnostics.show_call(call)
        self.diagnostics_action.setChecked(True)

    def open_corner(self, segment_id: str, lap: object = None, opener: str = "race") -> None:
        """Show one part of the track, on ``lap`` when one is given.

        The race it is about is the one the ``opener`` screen shows (its ``call_source()``:
        ``session_id``, ``run_id``, ``sheet``, ``calls``), else the live one. Back returns there.
        """
        show = getattr(self.screens.get("corner"), "open_corner", None)
        if not callable(show):
            return
        self._corner_from = opener
        show(segment_id, lap, self._source(opener) or self._live_source())
        self.show_screen("corner")

    def _live_source(self) -> dict:
        sheet = self.hub.sheet_data or {}
        return {
            "session_id": sheet.get("session_id"),
            "run_id": sheet.get("run_id"),
            "sheet": sheet,
            "calls": self.hub.calls(),
        }

    def open_detail(self, section: str, lap: int | None = None) -> None:
        """The detail of the race After the race shows: ``traces``, ``replay`` or ``video``."""
        self.review.open_detail(section, lap)
        self.show_screen("detail")

    # ---- more ----------------------------------------------------------
    def _app_section(self, server_note: str) -> None:
        box = QWidget()
        col = QVBoxLayout(box)
        col.setContentsMargins(0, 0, 0, 0)
        col.setSpacing(6)
        if server_note:
            col.addWidget(label(f"Server: {server_note}", "muted", wrap=True))
        docs = QPushButton("API docs")
        docs.setProperty("role", "link")
        col.addWidget(docs)
        docs.clicked.connect(
            lambda: QDesktopServices.openUrl(QUrl(self.hub.api.base_url + "/docs"))
        )
        self.diagnostics.add_section("app", "App and server", box)

    def _drawer(self, on: bool) -> None:
        if on:
            self.diagnostics.open_drawer()
        elif self.diagnostics.isVisible():
            self.diagnostics.hide()

    def open_radio(self) -> None:
        if self.radio_window is None:
            self.radio_window = wear_old_look(RadioWindow(self.hub))
        self.radio_window.show()
        self.radio_window.raise_()
        self.radio_window.activateWindow()

    def open_onboard(self) -> None:
        if self.onboard_window is None:
            self.onboard_window = wear_old_look(OnboardWindow(self.hub))
        self.onboard_window.show()
        self.onboard_window.raise_()
        self.onboard_window.activateWindow()

    def open_start(self) -> None:
        """Replay a race or go live."""
        if self.start_dialog is None:
            dialog = self.start_dialog = StartDialog(self)
            dialog.start_replay.connect(self.start_replay)
            dialog.stop_replay.connect(self.hub.stop_replay)
            dialog.start_live.connect(self.hub.start_live)
            dialog.stop_live.connect(self.hub.stop_live)
            self.hub.sessions_changed.connect(lambda: dialog.set_sessions(self.hub.sessions))
        self.start_dialog.set_sessions(self.hub.sessions)
        self.start_dialog.set_status(self.hub.replay, self.hub.live)
        self.hub.load_sessions()  # a race imported since the app started
        self.start_dialog.show()
        self.start_dialog.raise_()

    def start_replay(self, session_id: str, speed: float) -> None:
        """Start a replay, after asking when it would use Kimi quota."""
        if agents_will_run(self.hub.status):
            quota = wear_old_look(QuotaDialog(self.hub.status, self))
            if quota.exec() != QDialog.DialogCode.Accepted:
                return
        if self.start_dialog is not None:
            self.start_dialog.accept()
        self.show_screen("race")
        self.hub.start_replay(session_id, speed)

    def open_controls(self) -> None:
        if self.controls is None:
            self.controls = wear_old_look(AiControls(self))
            self.controls.set_enabled.connect(self.hub.set_enabled)
            self.controls.set_agent.connect(self.hub.set_agent)
            self.controls.reset.connect(self.hub.reset_agents)
        self.controls.set_status(self.hub.status)
        self.controls.show()
        self.controls.raise_()

    def _status(self) -> None:
        if self.controls is not None and self.controls.isVisible():
            self.controls.set_status(self.hub.status)
        if self.start_dialog is not None and self.start_dialog.isVisible():
            self.start_dialog.set_status(self.hub.replay, self.hub.live)

    def closeEvent(self, event) -> None:  # noqa: N802 - Qt API
        self.set_full(False)  # so the next start is a window with its header
        QSettings("RTV", "Desktop").setValue("geometry", self.saveGeometry())
        for window in (self.radio_window, self.onboard_window):
            if window is not None:
                window.close()
        self.hub.stop()
        super().closeEvent(event)
        QApplication.quit()
