"""The radio feed: on-air strip, audio controls, the calls (newest first), driver input.

Used by the live pitwall and the radio window. Refusals are shown as grounded
refusals, not errors. A driver message is a question: its answer (``in_reply_to``)
nests under it tagged "answer", and other calls that aired within 45 s nest as
"after your message".
"""

from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QScrollArea,
    QSlider,
    QVBoxLayout,
    QWidget,
)

from ..model.activity import AGENTS
from ..model.format import agent_badge, clock, is_num
from ..model.race import agent_name
from ..model.radio import question_status, thread_feed
from ..model.review import NOT_AIRED, air_badge
from ..theme import tokens as t
from .common import clear_layout, label, severity_tag, tag

EMPTY_TEXT = (
    "Nothing on the radio yet. Agents speak when RTV_PITWALL_AGENTS=true and "
    "KIMI_CODE_API_KEY is set; the deterministic ticker below runs regardless."
)


def _when(message: dict, aired: dict[str, float]) -> str:
    ref = message.get("event_ref") or {}
    lap = ref.get("lap")
    event_t = ref.get("session_time")
    if not is_num(event_t):
        event_t = message.get("session_time")
    text = (f"L{lap} · " if lap is not None else "") + clock(event_t)
    aired_t = aired.get(message.get("message_id") or "")
    if message.get("expired") or message.get("superseded"):
        dropped_t = message.get("air_session_time")
        return text + (f" → dropped {clock(dropped_t)}" if is_num(dropped_t) else " → dropped")
    if is_num(aired_t) and is_num(event_t) and aired_t - event_t >= 1:
        text += f" → aired {clock(aired_t)}"
    return text


class RadioEntry(QFrame):
    """One call (and, for a driver message, the calls that aired after it)."""

    toggled_detail = Signal(str)

    def __init__(
        self,
        message: dict,
        children: list[dict],
        aired: dict[str, float],
        expanded: set[str],
        muted: set[str],
        parent: QWidget | None = None,
    ):
        super().__init__(parent)
        agent = message.get("agent") or "pitwall"
        is_driver = agent == "driver"
        refused = bool(message.get("refused"))
        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 9, 12, 9)
        layout.setSpacing(4)
        color = t.agent_color(agent)
        style = "dashed" if refused else "solid"
        bg = "#170f12" if message.get("priority") == "critical" else "transparent"
        if is_driver:
            bg = "#13171d"
        self.setObjectName("radioEntry")
        self.setStyleSheet(
            f"#radioEntry {{ background: {bg}; border-left: 3px {style} "
            f"{color if not is_driver else t.LINE_2}; border-bottom: 1px solid {t.ROW_LINE}; }}"
        )
        head = QHBoxLayout()
        head.setSpacing(8)
        head.addWidget(label(agent_badge(agent), color=t.agent_text(agent), bold=True, size=12))
        if is_driver:
            if (message.get("data") or {}).get("source") == "voice":
                head.addWidget(tag("voice", "#13233a", "#9cc8ff"))
            head.addWidget(tag("not spoken", "#1c222a", t.SOFT))
        else:
            if message.get("answer"):
                head.addWidget(tag("answer", "#173322", "#8ff0c3"))
            head.addWidget(severity_tag(message.get("priority")))
        if refused:
            head.addWidget(tag("withheld · grounded refusal", "#2a2414", "#ffd27a"))
        badge = air_badge(message)
        if badge is not None and badge["kind"] == "late":
            head.addWidget(tag(badge["text"], "#2a2414", "#ffd27a"))
        elif badge is not None:
            head.addWidget(tag(badge["text"], "#2a1618", "#ff9a9a"))
        if agent in muted:
            head.addWidget(tag("muted", "#1c222a", t.SOFT))
        head.addWidget(label(_when(message, aired), "muted", mono=True))
        head.addStretch(1)
        layout.addLayout(head)
        expired = badge is not None and badge["kind"] in NOT_AIRED
        spoken = label(
            message.get("spoken_text") or "",
            "radio",
            wrap=True,
            color=t.SOFT if refused or expired else None,
        )
        if expired:
            font = spoken.font()
            font.setStrikeOut(True)
            spoken.setFont(font)
        spoken.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        layout.addWidget(spoken)
        if expired:
            layout.addWidget(
                label(f"Dropped before airing: {badge['reason']}.", "muted", wrap=True, size=11)
            )
        if not is_driver:
            foot = QHBoxLayout()
            foot.setSpacing(10)
            ungrounded = message.get("ungrounded") or []
            if message.get("grounded") is not False and not refused:
                foot.addWidget(label("✓ grounded", color=t.GOOD, size=11))
            if ungrounded:
                foot.addWidget(
                    label(
                        "could not back: " + ", ".join(map(str, ungrounded)),
                        color="#ffd27a",
                        size=11,
                    )
                )
            tools = message.get("tools_used") or []
            if tools:
                tools_l = label(" · ".join(tools), "muted", size=11)
                tools_l.setWordWrap(True)
                foot.addWidget(tools_l, 1)
            else:
                foot.addStretch(1)
            mid = message.get("message_id") or ""
            if message.get("detail_text"):
                why = QPushButton("why ▴" if mid in expanded else "why ▾")
                why.setProperty("role", "link")
                why.setAccessibleName("Show why")
                why.clicked.connect(lambda: self.toggled_detail.emit(mid))
                foot.addWidget(why)
            layout.addLayout(foot)
            if mid in expanded and message.get("detail_text"):
                detail = label(message["detail_text"], wrap=True, color=t.SOFT, size=12)
                detail.setStyleSheet(
                    f"color: {t.SOFT}; font-size: 12px; background: {t.CHROME};"
                    " border-radius: 6px; padding: 8px 10px;"
                )
                detail.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
                layout.addWidget(detail)
        if is_driver:
            thread = QFrame()
            thread.setObjectName("thread")
            thread.setStyleSheet(f"#thread {{ border-left: 2px solid {t.LINE_2}; }}")
            tl = QVBoxLayout(thread)
            tl.setContentsMargins(10, 2, 0, 0)
            tl.setSpacing(4)
            answers = [c for c in children if c.get("answer")]
            others = [c for c in children if not c.get("answer")]
            status = question_status(message, children)
            if status:
                tl.addWidget(label(status, "muted", size=11))
            for child in answers:
                entry = RadioEntry(child, [], aired, expanded, muted)
                entry.toggled_detail.connect(self.toggled_detail)
                tl.addWidget(entry)
            if others:
                tl.addWidget(label("after your message", "muted", size=11))
            for child in others:
                entry = RadioEntry(child, [], aired, expanded, muted)
                entry.toggled_detail.connect(self.toggled_detail)
                tl.addWidget(entry)
            if not children and not status:
                tl.addWidget(label("after your message", "muted", size=11))
                tl.addWidget(label("no call aired within 45 s yet", "muted", size=11))
            row = QHBoxLayout()
            row.setContentsMargins(14, 0, 0, 0)
            row.addWidget(thread)
            layout.addLayout(row)
            if message.get("heard") is False:
                layout.addWidget(
                    label(
                        "Nobody heard it: the pitwall agent layer is not running.",
                        color=t.SEVERITY_TEXT["advisory"],
                        size=12,
                        wrap=True,
                    )
                )


class AskBar(QWidget):
    """Ask the pitwall: a text box and Ask, plus push-to-talk when voice is on (C2)."""

    send_text = Signal(str)
    talk_pressed = Signal()
    talk_released = Signal()

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)
        # Push-to-talk: hidden unless RTV_VOICE_ENABLED; the button can be held
        # with the mouse too, which is handy at the desk.
        self.voice_row = QWidget()
        self.voice_row.setObjectName("chromeTop")
        vl = QHBoxLayout(self.voice_row)
        vl.setContentsMargins(14, 6, 14, 6)
        vl.setSpacing(10)
        self.talk = QPushButton("Hold to talk")
        self.talk.setAccessibleName("Hold to talk to the pitwall")
        self.talk.pressed.connect(self.talk_pressed)
        self.talk.released.connect(self.talk_released)
        self.voice_status = label("", "muted", wrap=True, size=12)
        self.voice_status.setMinimumWidth(10)
        vl.addWidget(self.talk)
        vl.addWidget(self.voice_status, 1)
        self.voice_row.hide()
        self.voice_key = ""
        outer.addWidget(self.voice_row)
        driver = QWidget()
        driver.setObjectName("chromeTop")
        dl = QHBoxLayout(driver)
        dl.setContentsMargins(14, 8, 14, 8)
        self.input = QLineEdit()
        self.input.setPlaceholderText("Ask the pitwall: fuel, gaps, tyres, lap times…")
        self.input.setAccessibleName("Ask the pitwall")
        self.input.setMaxLength(500)
        self.send = QPushButton("Ask")
        self.send.setProperty("role", "primary")
        dl.addWidget(self.input, 1)
        dl.addWidget(self.send)
        outer.addWidget(driver)
        self.send.clicked.connect(self._send)
        self.input.returnPressed.connect(self._send)

    def _send(self) -> None:
        text = self.input.text().strip()
        if text:
            self.send_text.emit(text)
            self.input.clear()

    def set_voice(self, available: bool, key_label: str, reason: str = "") -> None:
        """Show the push-to-talk row; with ``available`` false it says why instead."""
        self.voice_row.show()
        self.voice_key = key_label
        self.talk.setEnabled(available)
        if available:
            self.talk.setText(f"Hold to talk · {key_label}" if key_label else "Hold to talk")
            self.set_voice_state("idle", "")
        else:
            self.talk.setText("Voice off")
            self.set_voice_state("off", reason)

    def set_voice_state(self, state: str, detail: str) -> None:
        """Push-to-talk progress; ``heard`` shows the words before the answer arrives."""
        colors = {
            "listening": "#8ff0c3",
            "muted": "#ffd27a",
            "error": "#ff9a9a",
            "heard": t.INK,
        }
        if state == "heard":
            text = f"Heard: \u201c{detail}\u201d \u2192 asking the pitwall"
        elif state == "idle":
            key = f" (or hold {self.voice_key})" if self.voice_key else ""
            text = f"Hold the button{key} and ask: fuel, gaps, tyres, lap times."
        else:
            text = detail
        self.voice_status.setText(text)
        color = colors.get(state, t.SOFT)
        self.voice_status.setStyleSheet(f"color: {color}; font-size: 12px;")
        self.talk.setProperty("role", "primary" if state in ("listening", "muted") else "")
        self.talk.style().unpolish(self.talk)
        self.talk.style().polish(self.talk)


class RadioFeed(QWidget):
    """The whole radio column."""

    send_text = Signal(str)
    volume_changed = Signal(float)
    master_toggled = Signal(bool)
    mute_toggled = Signal(str, bool)
    talk_pressed = Signal()
    talk_released = Signal()

    def __init__(self, parent: QWidget | None = None, *, compact: bool = False):
        super().__init__(parent)
        self.messages: list[dict] = []
        self.aired: dict[str, float] = {}
        self.expanded: set[str] = set()
        self.muted: set[str] = set()
        self.empty_text = EMPTY_TEXT
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        head = QWidget()
        head.setObjectName("panelHeader")
        hl = QHBoxLayout(head)
        hl.setContentsMargins(14, 9, 14, 9)
        hl.addWidget(label("Radio", "title"))
        hl.addStretch(1)
        self.count = label("0 calls · 0 queued", "muted")
        hl.addWidget(self.count)
        if not compact:
            outer.addWidget(head)

        self.on_air = QWidget()
        self.on_air.setObjectName("chrome")
        al = QHBoxLayout(self.on_air)
        al.setContentsMargins(14, 7, 14, 7)
        al.setSpacing(10)
        self.on_air_tag = tag("off air", "#1c222a", t.SOFT)
        self.on_air_text = label("", size=12)
        self.on_air_text.setMinimumWidth(10)
        al.addWidget(self.on_air_tag)
        al.addWidget(self.on_air_text, 1)
        if compact:
            al.addWidget(self.count)
        outer.addWidget(self.on_air)

        controls = QWidget()
        cl = QHBoxLayout(controls)
        cl.setContentsMargins(14, 6, 14, 6)
        cl.setSpacing(8)
        self.master = QCheckBox("Radio on")
        self.master.setChecked(True)
        self.master.toggled.connect(self.master_toggled)
        cl.addWidget(self.master)
        cl.addWidget(label("Volume", "muted"))
        self.volume = QSlider(Qt.Orientation.Horizontal)
        self.volume.setRange(0, 100)
        self.volume.setValue(90)
        self.volume.setFixedWidth(100)
        self.volume.setAccessibleName("Radio volume")
        self.volume.valueChanged.connect(lambda v: self.volume_changed.emit(v / 100))
        cl.addWidget(self.volume)
        cl.addStretch(1)
        outer.addWidget(controls)
        mutes = QWidget()
        cl = QHBoxLayout(mutes)
        cl.setContentsMargins(14, 0, 14, 6)
        cl.setSpacing(8)
        cl.addWidget(label("Mute:", "muted"))
        self.mute_buttons: dict[str, QPushButton] = {}
        for agent in AGENTS:
            button = QPushButton(
                {"vehicle_engineer": "engineer", "race_control": "race control"}.get(agent, agent)
            )
            button.setCheckable(True)
            button.setAccessibleName(f"Mute {t.AGENT_LABEL[agent]}")
            button.setStyleSheet(f"color: {t.agent_text(agent)}; min-height: 28px; padding: 0 8px;")
            button.toggled.connect(lambda on, a=agent: self._mute(a, on))
            self.mute_buttons[agent] = button
            cl.addWidget(button)
        cl.addStretch(1)
        outer.addWidget(mutes)
        self.speech_note = label("", "muted", wrap=True)
        self.speech_note.setContentsMargins(14, 0, 14, 4)
        self.speech_note.hide()
        outer.addWidget(self.speech_note)

        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        holder = QWidget()
        self.list = QVBoxLayout(holder)
        self.list.setContentsMargins(0, 0, 0, 0)
        self.list.setSpacing(0)
        self.scroll.setWidget(holder)
        outer.addWidget(self.scroll, 1)

        self.ask = AskBar()
        self.ask.send_text.connect(self.send_text)
        self.ask.talk_pressed.connect(self.talk_pressed)
        self.ask.talk_released.connect(self.talk_released)
        # The old names, which tests and the radio window use.
        self.input, self.send, self.talk = self.ask.input, self.ask.send, self.ask.talk
        self.voice_row, self.voice_status = self.ask.voice_row, self.ask.voice_status
        outer.addWidget(self.ask)
        self.render()

    def set_voice(self, available: bool, key_label: str, reason: str = "") -> None:
        self.ask.set_voice(available, key_label, reason)

    def set_voice_state(self, state: str, detail: str) -> None:
        self.ask.set_voice_state(state, detail)

    def _mute(self, agent: str, on: bool) -> None:
        if on:
            self.muted.add(agent)
        else:
            self.muted.discard(agent)
        self.mute_toggled.emit(agent, on)
        self.render()

    def set_muted(self, agents: set[str]) -> None:
        for agent, button in self.mute_buttons.items():
            button.blockSignals(True)
            button.setChecked(agent in agents)
            button.blockSignals(False)
        self.muted = set(agents)

    def set_speech_note(self, text: str) -> None:
        self.speech_note.setText(text)
        self.speech_note.setVisible(bool(text))

    def seed(self, messages: list[dict]) -> None:
        self.messages = [m for m in messages if m]
        self.render()

    def add(self, message: dict) -> None:
        mid = message.get("message_id")
        if mid and any(m.get("message_id") == mid for m in self.messages):
            return
        self.messages.append(message)
        self.render()

    def mark_aired(self, message_id: str, session_time: float) -> None:
        if message_id and message_id not in self.aired:
            self.aired[message_id] = session_time
            self.render()

    def set_on_air(self, speaking: dict | None, queued: int) -> None:
        if speaking:
            agent = speaking.get("agent")
            self.on_air_tag.setText("● ON AIR")
            self.on_air_tag.setStyleSheet("background: #173322; color: #8ff0c3;")
            self.on_air_text.setText(f"{agent_badge(agent)} · {speaking.get('spoken_text')}")
        else:
            self.on_air_tag.setText("OFF AIR")
            self.on_air_tag.setStyleSheet(f"background: #1c222a; color: {t.SOFT};")
            self.on_air_text.setText("")
        calls = sum(1 for m in self.messages if m.get("agent") != "driver")
        self.count.setText(f"{calls} calls · {queued} queued")

    def _toggle(self, mid: str) -> None:
        if mid in self.expanded:
            self.expanded.discard(mid)
        else:
            self.expanded.add(mid)
        self.render()

    def render(self) -> None:
        bar = self.scroll.verticalScrollBar()
        at_top = bar.value() <= 4
        old = bar.value()
        clear_layout(self.list)
        entries = thread_feed(self.messages)
        if not entries:
            self.list.addWidget(label(self.empty_text, "empty", wrap=True))
        for entry in reversed(entries):  # newest first
            widget = RadioEntry(
                entry["message"], entry["children"], self.aired, self.expanded, self.muted
            )
            widget.toggled_detail.connect(self._toggle)
            self.list.addWidget(widget)
        self.list.addStretch(1)
        calls = sum(1 for m in self.messages if m.get("agent") != "driver")
        queued = self.count.text().split("·")[-1].strip() if self.count.text() else ""
        self.count.setText(f"{calls} calls · {queued or '0 queued'}")
        if not at_top:
            bar.setValue(old)


# --- the Race screen's pitwall column -------------------------------------------------


class _Clickable(QFrame):
    """A frame that reports a click with the call id it shows."""

    clicked = Signal(str)

    def __init__(self, call_id: str, parent: QWidget | None = None):
        super().__init__(parent)
        self.call_id = call_id
        if call_id:
            self.setCursor(Qt.CursorShape.PointingHandCursor)

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802 - Qt API
        if self.call_id and event.button() == Qt.MouseButton.LeftButton:
            self.clicked.emit(self.call_id)
        super().mouseReleaseEvent(event)


def _chip(chip: dict) -> QLabel:
    """``● Strategist working`` in its colour; idle and off agents are quiet text."""
    agent = chip["agent"]
    if chip["state"] == "working":
        return label(f"● {chip['text']}", color=t.agent_text(agent), size=12)
    return label(chip["text"], color=t.MUTED if chip["state"] == "idle" else t.FAINT, size=12)


class RacePitwall(QFrame):
    """The Race screen's right column: who is working, what aired, and Ask.

    Fed by ``model.race`` (``agent_chips``, ``working``, ``on_air``), which reads the
    call model. Clicking a card or a line emits ``call_clicked(call_id)``; the link in
    the header emits ``open_pitwall``. It keeps the radio feed's voice interface
    (``set_voice``, ``set_voice_state``, ``talk_pressed``...) so ``bind_voice`` works.
    """

    send_text = Signal(str)
    talk_pressed = Signal()
    talk_released = Signal()
    master_toggled = Signal(bool)
    open_pitwall = Signal()
    call_clicked = Signal(str)

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.setObjectName("panel")
        #: Questions the server could not take, shown until the next one is heard.
        self.messages: list[dict] = []
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        top = QWidget()
        tl = QVBoxLayout(top)
        tl.setContentsMargins(16, 14, 16, 12)
        tl.setSpacing(10)
        head = QHBoxLayout()
        head.addWidget(label("Pitwall", "title"))
        head.addStretch(1)
        self.why = QPushButton("Why they said it →")
        self.why.setProperty("role", "link")
        self.why.setAccessibleName("Open the Pitwall screen")
        self.why.clicked.connect(self.open_pitwall)
        head.addWidget(self.why)
        tl.addLayout(head)
        chips = QWidget()
        self.chips = QVBoxLayout(chips)
        self.chips.setContentsMargins(0, 0, 0, 0)
        self.chips.setSpacing(6)
        tl.addWidget(chips)
        self.off_note = label("", "muted", wrap=True, size=12)
        self.off_note.hide()
        tl.addWidget(self.off_note)
        self.cards_box = QWidget()
        self.cards = QVBoxLayout(self.cards_box)
        self.cards.setContentsMargins(0, 4, 0, 0)
        self.cards.setSpacing(8)
        tl.addWidget(self.cards_box)
        outer.addWidget(top)
        rule = QFrame()
        rule.setFixedHeight(1)
        rule.setStyleSheet(f"background: {t.LINE};")
        outer.addWidget(rule)

        air_head = QHBoxLayout()
        air_head.setContentsMargins(16, 12, 16, 4)
        air_head.addWidget(label("ON AIR", "label"))
        air_head.addStretch(1)
        self.speaking = label("", size=12)
        self.speaking.setStyleSheet(f"color: {t.GOOD}; font-size: 12px;")
        air_head.addWidget(self.speaking)
        outer.addLayout(air_head)
        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.scroll.setFrameShape(QFrame.Shape.NoFrame)
        holder = QWidget()
        self.list = QVBoxLayout(holder)
        self.list.setContentsMargins(16, 4, 16, 12)
        self.list.setSpacing(14)
        self.scroll.setWidget(holder)
        outer.addWidget(self.scroll, 1)

        radio_row = QHBoxLayout()
        radio_row.setContentsMargins(16, 10, 16, 4)
        self.master = QCheckBox("Radio on")
        self.master.setChecked(True)
        self.master.setAccessibleName("Speak radio calls aloud")
        self.master.toggled.connect(self.master_toggled)
        radio_row.addWidget(self.master)
        radio_row.addStretch(1)
        self.speech_note = label("", "muted", size=11)
        radio_row.addWidget(self.speech_note)
        outer.addLayout(radio_row)
        self.ask = AskBar()
        self.ask.send_text.connect(self.send_text)
        self.ask.talk_pressed.connect(self.talk_pressed)
        self.ask.talk_released.connect(self.talk_released)
        self.input, self.send, self.talk = self.ask.input, self.ask.send, self.ask.talk
        self.voice_row, self.voice_status = self.ask.voice_row, self.ask.voice_status
        outer.addWidget(self.ask)
        self._view: tuple = ()
        self.set_view([], "", [], [])

    # ---- voice (bind_voice) ----------------------------------------------
    def set_voice(self, available: bool, key_label: str, reason: str = "") -> None:
        self.ask.set_voice(available, key_label, reason)

    def set_voice_state(self, state: str, detail: str) -> None:
        self.ask.set_voice_state(state, detail)

    def set_speech_note(self, text: str) -> None:
        self.speech_note.setText(text)

    def add(self, message: dict) -> None:
        """A driver question the server could not take (shown as not heard)."""
        self.messages.append(message)
        del self.messages[:-3]
        self._render_air(self._view[3] if self._view else [], force=True)

    def set_on_air(self, speaking: dict | None, queued: int) -> None:
        if speaking:
            who = agent_name(speaking.get("agent"))
            self.speaking.setText(f"● {who} speaking")
        elif queued:
            self.speaking.setText(f"{queued} queued")
        else:
            self.speaking.setText("")

    # ---- the view ----------------------------------------------------------
    def set_view(
        self, chips: list[dict], note: str, working: list[dict], on_air: list[dict]
    ) -> None:
        """Repaint only what changed (the view is rebuilt at 10 Hz)."""
        old = self._view or ((), None, (), ())
        if chips != old[0]:
            clear_layout(self.chips)
            row = None
            for i, chip in enumerate(chips):
                if i % 3 == 0:
                    if row is not None:
                        row.addStretch(1)
                    row = QHBoxLayout()
                    row.setSpacing(14)
                    self.chips.addLayout(row)
                row.addWidget(_chip(chip))
            if row is not None:
                row.addStretch(1)
        self.off_note.setText(note)
        self.off_note.setVisible(bool(note))
        if working != old[2]:
            clear_layout(self.cards)
            for item in working:
                self.cards.addWidget(self._card(item))
            self.cards_box.setVisible(bool(working))
        self._view = (chips, note, working, on_air)
        if on_air != old[3]:
            self._render_air(on_air)

    def _card(self, item: dict) -> QWidget:
        agent = item["agent"]
        color = t.agent_text(agent)
        card = _Clickable(item.get("call_id") or "")
        card.setStyleSheet(
            f"_Clickable {{ border: 1px dashed {color}; border-radius: 8px;"
            f" background: {t.PANEL}; }}"
        )
        card.clicked.connect(self.call_clicked)
        col = QVBoxLayout(card)
        col.setContentsMargins(12, 9, 12, 9)
        col.setSpacing(3)
        row = QHBoxLayout()
        row.addWidget(label(f"{agent_name(agent)} · {item['state']}", color=color, bold=True))
        row.addStretch(1)
        secs = item.get("elapsed_s")
        if is_num(secs):
            row.addWidget(label(f"{max(0, round(secs))} s", "muted", mono=True))
        col.addLayout(row)
        col.addWidget(label(item["because"], wrap=True))
        if item.get("checked"):
            col.addWidget(label(item["checked"], "muted", wrap=True, size=12))
        return card

    def _render_air(self, lines: list[dict], force: bool = False) -> None:
        clear_layout(self.list)
        for message in reversed(self.messages):
            row = QWidget()
            rl = QVBoxLayout(row)
            rl.setContentsMargins(0, 0, 0, 0)
            rl.setSpacing(2)
            rl.addWidget(label("You · not heard", color=t.WARN, size=12))
            rl.addWidget(label(str(message.get("spoken_text") or ""), "muted", wrap=True))
            self.list.addWidget(row)
        if not lines and not self.messages:
            self.list.addWidget(
                label(
                    "Nothing has aired yet. Instant calls air with any session; agent calls"
                    " need the AI agents on.",
                    "empty",
                    wrap=True,
                )
            )
        for line in lines:
            item = _Clickable(line.get("call_id") or "")
            item.clicked.connect(self.call_clicked)
            col = QVBoxLayout(item)
            col.setContentsMargins(0, 0, 0, 0)
            col.setSpacing(3)
            meta = QHBoxLayout()
            meta.setSpacing(8)
            top = Qt.AlignmentFlag.AlignTop
            name = label(line["name"], color=t.agent_text(line["agent"]), bold=True, size=12)
            meta.addWidget(name, 0, top)
            meta.addWidget(label(line["when"], "muted", mono=True, size=12), 0, top)
            timing = label(line["timing"], color=t.TONE[line["timing_tone"]], size=12)
            meta.addWidget(timing, 0, top)
            if line["because"]:
                because = label(f"· {line['because']}", "muted", size=12, wrap=True)
                because.setMinimumWidth(10)
                meta.addWidget(because, 1, top)
            else:
                meta.addStretch(1)
            col.addLayout(meta)
            col.addWidget(label(line["text"], wrap=True, size=14))
            self.list.addWidget(item)
        self.list.addStretch(1)
