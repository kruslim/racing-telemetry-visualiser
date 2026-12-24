"""The app header: which track, which car, what kind of session and which lap. Pure."""

from __future__ import annotations

from .calls import sentence
from .format import is_num


def current_lap(state: dict | None) -> int | None:
    """The lap the car is on: 0 before lap 1, ``None`` once the race is over.

    This is the ``lap`` the race sheet is built for (:func:`rtv.desktop.model.sheet.build`).
    """
    state = state or {}
    lap = (state.get("player") or {}).get("lap")
    if (state.get("lifecycle") or {}).get("player_finished"):
        return None
    return lap if is_num(lap) and lap >= 1 else 0


def header(state: dict | None, sheet: dict | None = None) -> tuple[str, str]:
    """``("Circuit de Spa-Francorchamps", "Audi R8 GT3, race replay, lap 12 of 17")``.

    ``sheet`` is the race-sheet payload: it knows the car, and the race length.
    """
    state = state or {}
    sheet = sheet or {}
    session = state.get("session") or {}
    track = sheet.get("track") or session.get("track_name")
    if not track:
        return "RTV", "No session yet"
    kind = (state.get("lifecycle") or {}).get("session_type") or "session"
    parts = [sheet["car"]] if sheet.get("car") else []
    parts.append(f"{kind} replay" if session.get("source") == "replay" else kind)
    lap = current_lap(state)
    if lap:
        totals = [
            r["laps_total"]
            for r in sheet.get("race") or []
            if is_num(r.get("laps_total")) and r["lap"] <= lap
        ]
        parts.append(f"lap {lap} of {max(totals[-1], lap)}" if totals else f"lap {lap}")
    elif lap is None:
        parts.append("finished")
    return track, sentence(", ".join(parts))


def recorded(sheet: dict | None) -> tuple[str, str]:
    """The header while a screen shows a recorded race instead of the one on air."""
    sheet = sheet or {}
    if not sheet.get("track"):
        return "RTV", ""
    laps = sum(row.get("time_s") is not None for row in sheet.get("laps") or [])
    parts = [sheet["car"]] if sheet.get("car") else []
    parts.append("1 recorded lap" if laps == 1 else f"{laps} recorded laps")
    return sheet["track"], sentence(", ".join(parts))
