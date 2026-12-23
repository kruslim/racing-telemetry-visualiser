"""Design tokens: the single source of the desktop palette, type and spacing.

The December 2026 redesign (three screens, the call strip) sets the values: its
mockups are in project files ``ui-redesign/direction-2026-12-23/``. The names are
the ones every widget already imports, so a value changes here once. The agent and
severity names match ``frontend/css/pitwall.css`` (``--strategist`` ...).
"""

from __future__ import annotations

# Neutrals
BG = "#0b0e13"
CHROME = "#0b0e13"
PANEL = "#131820"
PANEL_2 = "#1a212b"
LINE = "#263040"
LINE_2 = "#3a4658"
ROW_LINE = "#1e2632"
MUTED = "#a3aebd"
SOFT = "#c9d2dd"
INK = "#e8edf3"
FAINT = "#4a5668"
ACCENT = "#7cc4ff"
ACCENT_SOFT = "#b5dcff"
SELECT = "#1a212b"
GOOD = "#5fd9a0"
WARN = "#f2c14e"
BAD = "#ffb4a8"
BAD_BG = "#2a1215"
BAD_LINE = "#5a2a2a"
#: The one call that matters now (Race "Next action", a highlighted strip).
FOCUS_BG = "#13202a"
FOCUS_LINE = "#2b4a63"

# Agents: a stroke colour and a lighter text colour each. Always shown with a name.
AGENT = {
    "strategist": "#c3aeff",
    "vehicle_engineer": "#6cb6ff",
    "spotter": "#ff9ec4",
    "coach": "#5fd9a0",
    "race_control": "#f2c14e",
    "driver": "#e8edf3",
}
AGENT_TEXT = dict(AGENT)
AGENT_LABEL = {
    "strategist": "strategist",
    "vehicle_engineer": "vehicle engineer",
    "spotter": "spotter",
    "coach": "coach",
    "race_control": "race control",
    "driver": "driver",
}

# Severity: never colour alone, always icon + word.
SEVERITY = {"critical": "#ff4f4a", "advisory": "#ffb020", "info": "#8aa0b8"}
SEVERITY_TEXT = {"critical": "#ffb3ae", "advisory": "#ffcf70", "info": "#b9c8d8"}
SEVERITY_BG = {"critical": "#3a1616", "advisory": "#33280f", "info": "#1c2530"}
SEVERITY_ICON = {"critical": "▲", "advisory": "◆", "info": "●"}

# Flags
FLAG = {
    "green": "#2ecc71",
    "yellow": "#ffd400",
    "red": "#e5252a",
    "white": "#f2f4f7",
    "checkered": "#f2f4f7",
    "blue": "#2f6bff",
    "unknown": "#3a4552",
}
FLAG_INK = {"yellow": "#1a1500", "white": "#111111", "checkered": "#111111"}

# Margin bands
BAND = {"green": "#2ecc71", "amber": "#ffb020", "red": "#ff4f4a", "unknown": MUTED}
BAND_BG = {"green": "#10241b", "amber": "#2a2414", "red": "#1d1214", "unknown": PANEL_2}

# Traces
LAP_TRACE = "#5cb8ff"
REF_TRACE = "#ff9a3c"

# Call strips (model/calls.py): step tones and the air status of one radio line.
TONE = {
    "good": GOOD,
    "warn": WARN,
    "bad": BAD,
    "muted": MUTED,
    "plain": INK,
    "agent": INK,
}
#: (border, background) of a step card by tone; a muted step is dashed in the widget.
TONE_CARD = {
    "good": (LINE, PANEL),
    "warn": ("#5a4a1f", "#1a1810"),
    "bad": (BAD_LINE, BAD_BG),
    "muted": (LINE, BG),
    "plain": (LINE, PANEL),
    "agent": (LINE, PANEL),
}
AIR = {
    "on_time": GOOD,
    "late": WARN,
    "queued": MUTED,
    "dropped": BAD,
    "superseded": BAD,
    "withheld": BAD,
}

# Outcome tags: (background, text)
OUTCOME = {
    "radio": ("#1d2a3a", ACCENT_SOFT),
    "spoke": ("#1d2a3a", ACCENT_SOFT),
    "refused": ("#2a2414", "#ffd27a"),
    "error": ("#3a1616", "#ffb3ae"),
    "working": ("#173322", "#8ff0c3"),
    "unfinished": ("#1c222a", SOFT),
    "no output": ("#1c222a", SOFT),
}

# Type
# Inter and JetBrains Mono when installed, else what Windows ships.
SANS = 'Inter, "Segoe UI Variable Text", "Segoe UI", system-ui, sans-serif'
MONO = '"JetBrains Mono", "Cascadia Mono", "Consolas", monospace'
SANS_FAMILIES = ["Inter", "Segoe UI Variable Text", "Segoe UI", "Arial"]
MONO_FAMILIES = ["JetBrains Mono", "Cascadia Mono", "Consolas", "Courier New"]

SIZE_HERO = 34
SIZE_VALUE = 20
SIZE_BODY = 13
SIZE_RADIO = 14
SIZE_LABEL = 11
SIZE_TITLE = 26  # a screen's one heading ("How the pitwall worked this race")
SIZE_NAV = 14

# Space and shape
SPACE = (4, 8, 12, 16, 24, 32)
RADIUS_PANEL = 12
RADIUS_CARD = 10
RADIUS_CONTROL = 8
HIT = 32


def agent_color(agent: str | None) -> str:
    return AGENT.get(agent or "", MUTED)


def agent_text(agent: str | None) -> str:
    return AGENT_TEXT.get(agent or "", SOFT)


def severity_color(severity: str | None) -> str:
    return SEVERITY.get(severity or "info", SEVERITY["info"])


def tone_color(tone: str | None) -> str:
    return TONE.get(tone or "plain", INK)
