"""The look in use: day or night, applied to the app and announced to painted widgets.

``look()`` is the one :class:`Look` of the app. A widget styled by role needs nothing:
the stylesheet is rebuilt on a switch. A widget that paints itself reads ``look().p`` when
it paints and calls ``update()`` on ``look().changed``.

Roles for ``label(text, role)``: ``headline``, ``screen`` and ``leadquiet`` (a screen's own
title and the line under it), ``fact``, ``factbad`` (a fact that is a problem), ``title``,
``lead``, ``place``, ``strong``, ``quiet``, ``small``, ``said`` and ``saidstrong`` (the pit
wall's words), ``problem``, ``cost`` (seconds lost, beside a title).
For ``QPushButton``: ``tab``, ``say`` (the pit wall's button) and ``more`` (a text link);
without a role it is a plain outlined button. ``QFrame``: object name ``sheet`` (a card),
``note`` (a card in ink, for the one piece of advice on a screen),
``act`` (an instruction to act on now; its text turns ``onact``).

Screens of the design before this one keep their own dark stylesheet until they are
replaced: :func:`old_look` for a page, :func:`wear_old_look` for a window or a panel.
"""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QObject, QSettings, Qt, Signal
from PySide6.QtGui import QFont, QFontDatabase
from PySide6.QtWidgets import QApplication, QVBoxLayout, QWidget

from . import palette as pl
from .palette import DAY, NIGHT, Palette

FONT_DIR = Path(__file__).with_name("fonts")
_SETTING = "night"


def stylesheet(p: Palette) -> str:
    return f"""
QMainWindow, QDialog, QWidget#window {{ background: {p.bg}; }}
QLabel {{ background: transparent; color: {p.ink}; }}
QFrame#sheet {{ background: {p.sheet}; border-radius: {pl.RADIUS_CARD}px; }}
QFrame#act {{ background: {p.act}; border-radius: {pl.RADIUS_CARD}px; }}
QFrame#note {{ background: {p.ink}; border-radius: {pl.RADIUS_CARD}px; }}
QFrame#rule {{ background: {p.line}; max-height: 1px; min-height: 1px; }}
QFrame#inkrule {{ background: {p.ink}; max-height: 2px; min-height: 2px; }}
QLabel[role="headline"] {{
    font-family: "{pl.NARROW}"; font-size: {pl.SIZE_HEADLINE}px; font-weight: 700;
}}
QLabel[role="fact"] {{
    font-family: "{pl.NARROW}"; font-size: {pl.SIZE_FACT}px; font-weight: 700;
}}
QLabel[role="title"] {{ font-size: {pl.SIZE_TITLE}px; font-weight: 700; }}
QLabel[role="lead"] {{ font-size: {pl.SIZE_LEAD}px; }}
QLabel[role="place"] {{ font-size: {pl.SIZE_PLACE}px; font-weight: 700; }}
QLabel[role="strong"] {{ font-size: {pl.SIZE_BODY}px; font-weight: 600; }}
QLabel[role="quiet"] {{ font-size: {pl.SIZE_BODY}px; color: {p.mute}; }}
QLabel[role="small"] {{ font-size: {pl.SIZE_SMALL}px; color: {p.mute}; }}
QLabel[role="said"] {{ font-size: {pl.SIZE_BODY}px; color: {p.say}; }}
QLabel[role="saidstrong"] {{ font-size: {pl.SIZE_PLACE}px; font-weight: 600; color: {p.say}; }}
QLabel[role="screen"] {{
    font-family: "{pl.NARROW}"; font-size: {pl.SIZE_SCREEN}px; font-weight: 700;
}}
QLabel[role="leadquiet"] {{ font-size: {pl.SIZE_LEAD}px; color: {p.mute}; }}
QLabel[role="problem"] {{ font-size: {pl.SIZE_BODY}px; font-weight: 600; color: {p.bad}; }}
QLabel[role="cost"] {{
    font-family: "{pl.NARROW}"; font-size: {pl.SIZE_COST}px; font-weight: 700; color: {p.bad};
}}
QFrame#act QLabel {{ color: {p.onact}; }}
QLabel[role="factbad"] {{
    font-family: "{pl.NARROW}"; font-size: {pl.SIZE_FACT}px; font-weight: 700; color: {p.bad};
}}
QFrame#note QLabel {{ color: {p.bg}; }}
QPushButton {{
    min-height: {pl.HIT - 2}px; padding: 0 14px; color: {p.ink}; background: transparent;
    border: 1px solid {p.line}; border-radius: {pl.RADIUS_CONTROL}px;
}}
QPushButton:hover {{ border-color: {p.mute}; }}
QPushButton:disabled {{ color: {p.mute}; }}
QPushButton:focus, QLineEdit:focus {{ border: 2px solid {p.say}; }}
QPushButton::menu-indicator {{ image: none; width: 0; }}
QPushButton[role="tab"] {{
    min-height: {pl.HIT - 4}px; border: 2px solid transparent; font-weight: 600;
}}
QPushButton[role="tab"]:hover {{ color: {p.say}; }}
QPushButton[role="tab"]:checked {{ background: {p.soft}; color: {p.ink}; }}
QPushButton[role="tab"]:focus {{ border-color: {p.say}; }}
QPushButton[role="say"] {{
    background: {p.say}; color: {p.onsay}; border-color: {p.say}; font-weight: 600;
}}
QPushButton[role="say"]:focus {{ border-color: {p.ink}; }}
QPushButton[role="more"] {{
    border: 2px solid transparent; min-height: 28px; padding: 0; font-weight: 600;
    margin-left: -2px; text-align: left; color: {p.ink}; text-decoration: underline;
}}
QPushButton[role="more"]:hover {{ color: {p.say}; }}
QPushButton[role="more"]:focus {{ border-color: {p.say}; }}
QFrame#act QPushButton[role="more"] {{ color: {p.onact}; }}
QFrame#act QPushButton[role="more"]:focus {{ border-color: {p.onact}; }}
QComboBox {{
    min-height: {pl.HIT - 2}px; padding: 0 12px; color: {p.ink}; background: {p.bg};
    border: 1px solid {p.mute}; border-radius: {pl.RADIUS_CONTROL}px;
}}
QComboBox::drop-down {{ border: none; width: 32px; }}
QComboBox:focus {{ border: 2px solid {p.say}; }}
QComboBox:disabled {{ color: {p.mute}; border-color: {p.line}; }}
QComboBox QAbstractItemView {{
    background: {p.sheet}; color: {p.ink}; border: 1px solid {p.line};
    selection-background-color: {p.soft}; selection-color: {p.ink};
}}
QProgressBar {{ background: {p.soft}; border: none; border-radius: 4px; max-height: 8px; }}
QProgressBar::chunk {{ background: {p.ink}; border-radius: 4px; }}
QLineEdit {{
    min-height: {pl.HIT - 2}px; padding: 0 12px; color: {p.ink}; background: {p.bg};
    border: 1px solid {p.mute}; border-radius: {pl.RADIUS_CONTROL}px;
}}
QAbstractSpinBox {{
    min-height: {pl.HIT - 2}px; min-width: 96px; padding: 0 8px; color: {p.ink};
    background: {p.bg}; border: 1px solid {p.mute}; border-radius: {pl.RADIUS_CONTROL}px;
}}
QAbstractSpinBox:focus {{ border: 2px solid {p.say}; }}
QMenu {{ background: {p.sheet}; color: {p.ink}; border: 1px solid {p.line}; padding: 6px 0; }}
QMenu::item {{ padding: 10px 22px; }}
QMenu::item:selected {{ background: {p.soft}; }}
QMenu::separator {{ height: 1px; background: {p.line}; margin: 6px 0; }}
QToolTip {{ background: {p.sheet}; color: {p.ink}; border: 1px solid {p.line}; }}
QScrollArea {{ background: transparent; border: none; }}
QScrollArea > QWidget > QWidget {{ background: transparent; }}
QScrollBar:vertical {{ background: transparent; width: 12px; }}
QScrollBar:horizontal {{ background: transparent; height: 12px; }}
QScrollBar::handle {{ background: {p.band}; border-radius: 6px; }}
QScrollBar::handle:vertical {{ min-height: 40px; }}
QScrollBar::handle:horizontal {{ min-width: 40px; }}
QScrollBar::add-line, QScrollBar::sub-line {{ width: 0; height: 0; }}
"""


class Look(QObject):
    """Day or night. ``p`` is the palette in use."""

    changed = Signal()

    def __init__(self) -> None:
        super().__init__()
        self.p: Palette = DAY
        self._app: QApplication | None = None

    @property
    def night(self) -> bool:
        return self.p is NIGHT

    def start(self, app: QApplication) -> None:
        """Load the fonts and style ``app`` with the look it was last left in."""
        load_fonts()
        self._app = app
        app.setStyle("Fusion")
        app.setFont(font())
        saved = QSettings("RTV", "Desktop").value(_SETTING, False, type=bool)
        self.p = NIGHT if saved else DAY
        app.setStyleSheet(stylesheet(self.p))
        self.changed.emit()

    def set_night(self, night: bool, *, remember: bool = False) -> None:
        if remember:
            QSettings("RTV", "Desktop").setValue(_SETTING, night)
        if night == self.night:
            return
        self.p = NIGHT if night else DAY
        if self._app is not None:
            self._app.setStyleSheet(stylesheet(self.p))
        self.changed.emit()


_look: Look | None = None
_fonts_loaded = False


def look() -> Look:
    global _look
    if _look is None:
        _look = Look()
    return _look


def load_fonts() -> None:
    """Make the bundled font known to Qt; needs a running application."""
    global _fonts_loaded
    if _fonts_loaded:
        return
    _fonts_loaded = True
    for path in sorted(FONT_DIR.glob("*.ttf")):
        QFontDatabase.addApplicationFont(str(path))


def font(size: int = pl.SIZE_BODY, weight: int = 400, *, narrow: bool = False) -> QFont:
    """The app font for painting; ``narrow`` is the cut for headlines and table cells."""
    out = QFont()
    out.setFamilies([pl.NARROW if narrow else pl.FAMILY, *pl.FALLBACK])
    out.setPixelSize(size)
    out.setWeight(QFont.Weight(weight))
    return out


def wear_old_look(widget: QWidget) -> QWidget:
    """Give a widget of the previous design its own dark stylesheet, whatever the look."""
    from .qss import stylesheet as old_stylesheet

    widget.setStyleSheet(old_stylesheet())
    return widget


def old_look(widget: QWidget) -> QWidget:
    """A page holding a screen of the previous design, in its dark stylesheet."""
    page = QWidget()
    page.setObjectName("root")
    page.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
    layout = QVBoxLayout(page)
    layout.setContentsMargins(0, 0, 0, 0)
    layout.addWidget(widget)
    return wear_old_look(page)
