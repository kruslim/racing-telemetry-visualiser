"""The colours, type and shape of the December 2026 design: day and night.

One rule carries the design: orange (``bad``) means a problem and nothing else, blue
(``say``) is the pit wall and nothing else. Everything else is ink on paper. The names are
the CSS variables of the mockups (project files ``ui-from-scratch-2026-12/``), so the web
pages use the same ones. Pure data, no Qt; :mod:`rtv.desktop.theme.look` applies it.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Palette:
    name: str
    bg: str  #: the window
    sheet: str  #: a card on it
    ink: str  #: text
    mute: str  #: secondary text
    line: str  #: hairlines
    bad: str  #: a problem, and only that
    onbad: str  #: text on ``bad``
    say: str  #: the pit wall: its words, its dots, links, focus
    onsay: str  #: text on ``say``
    soft: str  #: the current lap, a chosen tab
    band: str  #: laps you can stop on
    act: str  #: the block of an instruction to act on now
    onact: str  #: text on ``act``


DAY = Palette(
    name="day",
    bg="#E7EBEA",
    sheet="#F8FAF9",
    ink="#14201E",
    mute="#51605C",
    line="#CBD3D1",
    bad="#C2410C",
    onbad="#FFFFFF",
    say="#1F4FA8",
    onsay="#FFFFFF",
    soft="#DCE2E0",
    band="#B4C4C0",
    act="#1F4FA8",
    onact="#FFFFFF",
)
NIGHT = Palette(
    name="night",
    bg="#0F1615",
    sheet="#182120",
    ink="#EDF2F0",
    mute="#A3B0AC",
    line="#33403D",
    bad="#FF8A4C",
    onbad="#1A0E06",
    say="#8DB4FF",
    onsay="#0B1428",
    soft="#25302E",
    band="#46605A",
    act="#2C5FC4",
    onact="#FFFFFF",
)

#: The bundled font (``theme/fonts/``) and its narrow cut for headlines and table cells.
FAMILY = "Archivo"
NARROW = "Archivo Condensed"
#: What to fall back on when a font file is missing.
FALLBACK = ("Segoe UI", "Arial")

SIZE_HEADLINE = 58
SIZE_SCREEN = 46
SIZE_FACT = 36
SIZE_COST = 26
SIZE_TITLE = 22
SIZE_LEAD = 19
SIZE_PLACE = 18
SIZE_BODY = 15
SIZE_SMALL = 14

RADIUS_CARD = 8
RADIUS_CONTROL = 6
#: Every control is at least this tall (px): a gloved thumb, a quick glance.
HIT = 44
#: Space round a screen and between its cards (px).
EDGE = 24
GAP = 16
