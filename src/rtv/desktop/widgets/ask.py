"""Ask the pit wall: a question box, and hold-to-talk when voice is on.

It has the interface ``views.hub.bind_voice`` expects (``set_voice``, ``set_voice_state``,
``talk_pressed``, ``talk_released``), so the same box works with and without a microphone.
"""

from __future__ import annotations

from PySide6.QtCore import Signal
from PySide6.QtWidgets import QHBoxLayout, QLineEdit, QPushButton, QVBoxLayout, QWidget

from .common import label, set_role


class AskBox(QWidget):
    send_text = Signal(str)
    talk_pressed = Signal()
    talk_released = Signal()

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.voice_key = ""
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 8, 8, 0)
        layout.setSpacing(6)
        #: Why there may be no answer: voices off, a question nobody heard, no speech.
        self.note = label("", "small", wrap=True)
        self.note.hide()
        layout.addWidget(self.note)
        layout.addWidget(label("Ask the pit wall", "small"))
        row = QHBoxLayout()
        row.setSpacing(8)
        self.input = QLineEdit()
        self.input.setPlaceholderText("Where am I losing time?")
        self.input.setAccessibleName("Ask the pit wall")
        self.input.setMaxLength(500)
        self.send = QPushButton("Ask")
        self.send.setProperty("role", "say")
        self.send.setAccessibleName("Send the question")
        row.addWidget(self.input, 1)
        row.addWidget(self.send)
        layout.addLayout(row)
        self.talk = QPushButton("Hold to talk")
        self.talk.setAccessibleName("Hold to talk to the pit wall")
        self.talk.hide()
        layout.addWidget(self.talk)
        self.voice_status = label("", "small", wrap=True)
        self.voice_status.hide()
        layout.addWidget(self.voice_status)
        self.send.clicked.connect(self._send)
        self.input.returnPressed.connect(self._send)
        self.talk.pressed.connect(self.talk_pressed)
        self.talk.released.connect(self.talk_released)

    def _send(self) -> None:
        text = self.input.text().strip()
        if text:
            self.send_text.emit(text)
            self.input.clear()

    def set_note(self, text: str) -> None:
        self.note.setText(text)
        self.note.setVisible(bool(text))

    # ---- voice (bind_voice) ----------------------------------------------
    def set_voice(self, available: bool, key_label: str, reason: str = "") -> None:
        """Show hold-to-talk; with ``available`` false it says why it is off."""
        self.voice_key = key_label
        self.talk.setVisible(available)
        self.talk.setEnabled(available)
        key = f", or hold {key_label}" if key_label else ""
        self.talk.setText(f"Hold to talk{key}")
        self.set_voice_state("idle" if available else "off", "" if available else reason)

    def set_voice_state(self, state: str, detail: str) -> None:
        """Hold-to-talk progress; ``heard`` shows the words before the answer comes."""
        text = f"Heard: \u201c{detail}\u201d" if state == "heard" else detail
        if state == "idle":
            text = ""
        self.voice_status.setText(text)
        self.voice_status.setVisible(bool(text))
        set_role(self.talk, "say" if state in ("listening", "muted") else "")
