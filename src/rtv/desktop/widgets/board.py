"""The top of the Race screen: the one instruction, the facts beside it, a quiet notice.

They paint what :mod:`rtv.desktop.model.board` returns and decide nothing themselves.
"""

from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QPushButton,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from .common import label, repolish, set_role


class Board(QFrame):
    """The headline. A blue block when there is something to act on now."""

    how_clicked = Signal(str)  # a call id: "see how this call was made"

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self._call_id: str | None = None
        self._act: bool | None = None
        self.setMinimumHeight(170)
        policy = QSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        policy.setHeightForWidth(True)
        self.setSizePolicy(policy)
        self.column = QVBoxLayout(self)
        self.column.setSpacing(6)
        self.head = label("", "headline", wrap=True)
        self.sub = label("", "lead", wrap=True)
        self.air = label("", "strong", wrap=True)
        self.how = QPushButton("See how this call was made")
        self.how.setProperty("role", "more")
        self.how.clicked.connect(lambda: self.how_clicked.emit(self._call_id or ""))
        foot = QHBoxLayout()
        foot.setSpacing(20)
        foot.addWidget(self.air, 1)
        foot.addWidget(self.how, 0, Qt.AlignmentFlag.AlignTop)
        self.column.addStretch(1)
        self.column.addWidget(self.head)
        self.column.addWidget(self.sub)
        self.column.addLayout(foot)
        self.column.addStretch(1)
        self._block(False)

    def _block(self, act: bool) -> None:
        if act == self._act:
            return
        self._act = act
        self.setObjectName("act" if act else "board")
        side = 24 if act else 0
        self.column.setContentsMargins(side, 16 if act else 0, side, 16 if act else 0)
        repolish(self)
        for child in (self.head, self.sub, self.air, self.how):
            repolish(child)

    def set_view(self, view: dict) -> None:
        """``view`` is ``model.board.board(...)``."""
        self._block(view["act"])
        for widget, key in ((self.head, "head"), (self.sub, "sub"), (self.air, "air")):
            if widget.text() != view[key]:
                widget.setText(view[key])
            widget.setVisible(bool(view[key]))
        self._call_id = view["call_id"]
        self.how.setVisible(bool(view["call_id"]))
        self.setAccessibleName(f"Now: {view['head']}")
        self.setAccessibleDescription(f"{view['sub']} {view['air']}".strip())


class _Fact(QWidget):
    """A name, one big number and what it means."""

    def __init__(self, title: str = "", parent: QWidget | None = None):
        super().__init__(parent)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(2)
        self.title = label(title, "small")
        self.value = label("", "fact")
        self.note = label("", "small", wrap=True)
        for widget in (self.title, self.value, self.note):
            layout.addWidget(widget)
        layout.addStretch(1)

    def set(self, title: str, value: str, note: str, bad: bool = False) -> None:
        self.title.setText(title)
        self.value.setText(value)
        self.note.setText(note)
        role = "factbad" if bad else "fact"
        if self.value.property("role") != role:
            set_role(self.value, role)
        self.setAccessibleName(f"{title}: {value}. {note}".rstrip(" ."))


class Facts(QWidget):
    """Position, fuel and last lap over a fixed slot for the cars ahead and behind."""

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        grid = QGridLayout(self)
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setHorizontalSpacing(24)
        grid.setVerticalSpacing(10)
        self.facts = [_Fact() for _ in range(3)]
        for i, fact in enumerate(self.facts):
            grid.addWidget(fact, 0, i)
            grid.setColumnStretch(i, 1)
        rule = QFrame()
        rule.setObjectName("rule")
        grid.addWidget(rule, 1, 0, 1, 3)
        self.ahead, self.behind = _Fact(), _Fact()
        grid.addWidget(self.ahead, 2, 0)
        grid.addWidget(self.behind, 2, 1)
        self.cars_title = label("Cars ahead and behind", "strong")
        self.cars_text = label("", "quiet", wrap=True)
        slot = QVBoxLayout()
        slot.setSpacing(0)
        slot.addWidget(self.cars_title)
        slot.addWidget(self.cars_text)
        slot.addStretch(1)
        self._slot = slot
        self._grid = grid
        self._known: bool | None = None
        self._place(False)
        grid.setRowStretch(3, 1)

    def _place(self, known: bool) -> None:
        """The words take the whole slot until there are two cars to put in it."""
        if known == self._known:
            return
        if self._known is not None:
            self._grid.removeItem(self._slot)
        self._known = known
        self._grid.addLayout(self._slot, 2, 2 if known else 0, 1, 1 if known else 3)
        self.ahead.setVisible(known)
        self.behind.setVisible(known)
        self.cars_title.setVisible(not known)

    def set_view(self, facts: list[dict], cars: dict) -> None:
        """``model.board.facts(...)`` and ``model.board.cars(...)``."""
        for widget, fact in zip(self.facts, facts, strict=True):
            widget.set(fact["title"], fact["value"], fact["note"])
        self._place(cars["known"])
        self.cars_text.setText(cars["text"])
        if cars["known"]:
            for widget, title, car in (
                (self.ahead, "Car ahead", cars["ahead"]),
                (self.behind, "Car behind", cars["behind"]),
            ):
                widget.set(title, car["value"], car["note"], car["bad"])


class Notice(QFrame):
    """One calm line about the app itself: an error, or a lost connection."""

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.setObjectName("sheet")
        row = QHBoxLayout(self)
        row.setContentsMargins(16, 4, 8, 4)
        self.text = label("", "strong", wrap=True)
        self.close_button = QPushButton("Dismiss")
        self.close_button.setProperty("role", "tab")
        self.close_button.clicked.connect(self.hide)
        row.addWidget(self.text, 1)
        row.addWidget(self.close_button)
        self.setMinimumHeight(52)
        self.hide()

    def show_message(self, text: str, *, dismissable: bool = True) -> None:
        self.text.setText(text)
        self.close_button.setVisible(dismissable)
        self.setAccessibleName(text)
        self.show()
