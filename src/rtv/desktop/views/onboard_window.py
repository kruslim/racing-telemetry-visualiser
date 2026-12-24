"""The onboard camera in its own window: live capture, a synced recording, visual notes.

It is watched, not read at a glance, so it is opened from "More" and can stay beside the
Race screen. It asks the server for status and frames only while it is open.
"""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QVBoxLayout, QWidget

from ..widgets.common import label
from ..widgets.live_onboard import LiveOnboardPanel
from .hub import Hub


class OnboardWindow(QWidget):
    def __init__(self, hub: Hub, parent: QWidget | None = None):
        super().__init__(parent, Qt.WindowType.Window)
        self.setWindowTitle("RTV \u2014 Onboard camera")
        self.setObjectName("root")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.resize(500, 460)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 16, 16, 16)
        layout.setSpacing(10)
        self.notice = label("", "soft", wrap=True)
        self.notice.hide()
        layout.addWidget(self.notice)
        self.panel = LiveOnboardPanel()
        self.panel.bind(hub.api, hub.now, on_notice=self._notice, start=False)
        layout.addWidget(self.panel)
        layout.addStretch(1)

    def _notice(self, text: str) -> None:
        self.notice.setText(text)
        self.notice.show()

    def showEvent(self, event) -> None:  # noqa: N802 - Qt API
        super().showEvent(event)
        self.panel.start()

    def hideEvent(self, event) -> None:  # noqa: N802 - Qt API
        self.panel.stop()
        super().hideEvent(event)
