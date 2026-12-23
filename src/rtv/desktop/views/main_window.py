"""The main window: app bar, the Race / Pitwall / Debrief screens, and Diagnostics.

Each screen answers one question: Race (what matters right now), Pitwall (why did
they say that) and Debrief (what do I work on). Engineering detail sits in the
Diagnostics drawer on the right, opened from the app bar or from any call strip.

Screens that show calls emit ``call_opened(Call)``; the window opens that call in the
drawer. A screen with its own diagnostics adds a section with
``window.diagnostics.add_section(key, title, widget)``.
"""

from __future__ import annotations

from PySide6.QtCore import QSettings, QUrl
from PySide6.QtGui import QDesktopServices, QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QApplication,
    QButtonGroup,
    QHBoxLayout,
    QMainWindow,
    QPushButton,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from ..widgets.common import label
from ..widgets.dialogs import AiControls
from .diagnostics import DiagnosticsDrawer
from .hub import Hub
from .live_view import LiveView
from .pitwall_view import PitwallView
from .radio_window import RadioWindow
from .review_view import ReviewView

#: The screens in tab order: (key, tab text, shortcut).
SCREENS = (
    ("race", "Race", "Ctrl+1"),
    ("pitwall", "Pitwall", "Ctrl+2"),
    ("debrief", "Debrief", "Ctrl+3"),
)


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
        root.setObjectName("root")
        self.setCentralWidget(root)
        layout = QVBoxLayout(root)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        bar = QWidget()
        bar.setObjectName("chrome")
        bar.setFixedHeight(56)
        bl = QHBoxLayout(bar)
        bl.setContentsMargins(24, 0, 24, 0)
        bl.setSpacing(4)
        bl.addWidget(label("RTV", "brand"))
        bl.addSpacing(20)
        self.tabs = QButtonGroup(self)
        self.tab_buttons: dict[str, QPushButton] = {}
        for i, (key, text, _) in enumerate(SCREENS):
            button = QPushButton(text)
            button.setCheckable(True)
            button.setProperty("role", "nav")
            button.setAccessibleName(f"{text} screen")
            self.tabs.addButton(button, i)
            self.tab_buttons[key] = button
            bl.addWidget(button)
        self.tab_buttons["race"].setChecked(True)
        bl.addStretch(1)
        self.server = label(server_note, "muted")
        bl.addWidget(self.server)
        bl.addSpacing(12)
        radio = QPushButton("Radio window")
        radio.setProperty("role", "quiet")
        self.diagnostics_button = QPushButton("Diagnostics")
        self.diagnostics_button.setProperty("role", "quiet")
        self.diagnostics_button.setCheckable(True)
        bl.addWidget(radio)
        bl.addSpacing(8)
        bl.addWidget(self.diagnostics_button)
        layout.addWidget(bar)

        body = QHBoxLayout()
        body.setContentsMargins(0, 0, 0, 0)
        body.setSpacing(0)
        self.pages = QStackedWidget()
        self.live = LiveView(hub, reduced_motion=reduced_motion)
        self.pitwall = PitwallView(hub)
        self.review = ReviewView(hub, embedded=embedded)
        self.screens = {"race": self.live, "pitwall": self.pitwall, "debrief": self.review}
        for widget in self.screens.values():
            self.pages.addWidget(widget)
        body.addWidget(self.pages, 1)
        self.diagnostics = DiagnosticsDrawer()
        body.addWidget(self.diagnostics)
        layout.addLayout(body, 1)
        self._app_section(server_note)

        self.tabs.idClicked.connect(self.pages.setCurrentIndex)
        radio.clicked.connect(self.open_radio)
        self.diagnostics_button.toggled.connect(self._drawer)
        self.diagnostics.closed.connect(lambda: self.diagnostics_button.setChecked(False))
        for widget in self.screens.values():
            signal = getattr(widget, "call_opened", None)
            if signal is not None:
                signal.connect(self.open_call)
        for i, (_key, _, keys) in enumerate(SCREENS):
            QShortcut(QKeySequence(keys), self, lambda i=i: self._page(i))
        QShortcut(QKeySequence("Ctrl+R"), self, self.open_radio)
        QShortcut(QKeySequence("Ctrl+D"), self, self.diagnostics_button.toggle)
        self.radio_window: RadioWindow | None = None
        self.controls: AiControls | None = None
        hub.status_changed.connect(self._status)

        settings = QSettings("RTV", "Desktop")
        geometry = settings.value("geometry")
        if geometry is not None:
            self.restoreGeometry(geometry)

    def _app_section(self, server_note: str) -> None:
        box = QWidget()
        col = QVBoxLayout(box)
        col.setContentsMargins(0, 0, 0, 0)
        col.setSpacing(6)
        if server_note:
            col.addWidget(label(f"Server: {server_note}", "muted", wrap=True))
        row = QHBoxLayout()
        controls = QPushButton("AI controls")
        docs = QPushButton("API docs")
        docs.setProperty("role", "link")
        row.addWidget(controls)
        row.addWidget(docs)
        row.addStretch(1)
        col.addLayout(row)
        controls.clicked.connect(self.open_controls)
        docs.clicked.connect(
            lambda: QDesktopServices.openUrl(QUrl(self.hub.api.base_url + "/docs"))
        )
        self.diagnostics.add_section("app", "App and server", box)

    def screen(self, key: str) -> QWidget:
        return self.screens[key]

    def show_screen(self, key: str) -> None:
        self._page([k for k, _, _ in SCREENS].index(key))

    def _page(self, index: int) -> None:
        self.tabs.button(index).setChecked(True)
        self.pages.setCurrentIndex(index)

    def _drawer(self, on: bool) -> None:
        if on:
            self.diagnostics.open_drawer()
        elif self.diagnostics.isVisible():
            self.diagnostics.hide()

    def open_call(self, call) -> None:
        """Open one call (``model.calls.Call``) in the Diagnostics drawer."""
        self.diagnostics.show_call(call)
        self.diagnostics_button.setChecked(True)

    def open_radio(self) -> None:
        if self.radio_window is None:
            self.radio_window = RadioWindow(self.hub)
        self.radio_window.show()
        self.radio_window.raise_()
        self.radio_window.activateWindow()

    def open_controls(self) -> None:
        if self.controls is None:
            self.controls = AiControls(self)
            self.controls.set_enabled.connect(self.hub.set_enabled)
            self.controls.set_agent.connect(self.hub.set_agent)
            self.controls.reset.connect(self.hub.reset_agents)
        self.controls.set_status(self.hub.status)
        self.controls.show()
        self.controls.raise_()

    def _status(self) -> None:
        if self.controls is not None and self.controls.isVisible():
            self.controls.set_status(self.hub.status)

    def closeEvent(self, event) -> None:  # noqa: N802 - Qt API
        QSettings("RTV", "Desktop").setValue("geometry", self.saveGeometry())
        if self.radio_window is not None:
            self.radio_window.close()
        self.hub.stop()
        super().closeEvent(event)
        QApplication.quit()
