"""The post-race debrief as the desktop review shows it (stage 09 part B). Pure Python, no Qt.

Desktop only: the web pages are frozen, so there is no JS twin and no golden case. The
debrief document is ``GET /api/v1/sessions/{id}/debrief?run=`` (``rtv.debrief``); this
module turns it into what the panel paints and decides nothing about the race itself. The
n/a rule holds: a figure the deterministic half does not have prints ``n/a``, never zero.

Every lap and corner the debrief names becomes a *reference* the panel can click: a lap
opens it in the review's lap analysis (against the debrief's reference lap), a corner also
highlights that corner's window there.
"""

from __future__ import annotations

import re
from typing import Any

from .format import NA, corner_title, integer, is_num, lap_time, num, signed

STATUS_LABELS = {
    "ok": "checked",
    "repaired": "checked after one repair",
    "refused": "refused",
    "unavailable": "unavailable",
}
#: status -> the tone the panel colours its badge with.
STATUS_TONE = {"ok": "good", "repaired": "good", "refused": "warn", "unavailable": "muted"}
BASIS_LABELS = {
    "time_lost": "where time was lost",
    "recurring": "recurring issues",
    "tyres_fuel": "tyres and fuel",
    "plan": "the plan",
}

REGENERATE_TEXT = (
    "Regenerating reads the recorded journal again (it never re-runs the live agents) and, "
    "with a Kimi key set, calls Kimi once with thinking on, plus one repair call if a "
    "section fails its checks. That uses your Kimi quota. Without a key it rebuilds the "
    "deterministic half only."
)

_LAP_RE = re.compile(r"\blaps?\s+(\d+(?:\s*(?:,|-|–|to|and|&)\s*\d+)*)", re.IGNORECASE)
_NUM_RE = re.compile(r"\d+")
_LABEL_RE = re.compile(r"\b(?:T|Turn\s)(\d+)\b")


def _d(value: Any) -> dict:
    return value if isinstance(value, dict) else {}


def _label(cited: Any) -> str | None:
    m = _LABEL_RE.search(str(cited or ""))
    return f"T{m.group(1)}" if m else None


def _corner_titles(doc: dict) -> dict[str, str]:
    """Label -> what the driver calls the corner, from the debrief's own inputs."""
    out = {}
    named = _d(_d(doc.get("references")).get("corners"))
    for label, name in named.items():
        out[label] = corner_title({"label": label, "name": name})
    for c in _d(_d(doc.get("inputs")).get("findings")).get("corners") or []:
        if c.get("label") and c["label"] not in out:
            out[c["label"]] = corner_title(c)
    return out


def refs(
    text: str,
    laps: list[int] | None,
    corner: Any,
    recorded: set[int],
    titles: dict[str, str] | None = None,
) -> list[dict]:
    """The clickable references of one point: its laps and corner, then any in its prose.

    Only recorded laps become references (a planned stop lap beyond the flag is text).
    """
    out: list[dict] = []
    seen: set[tuple] = set()
    label = _label(corner)
    lap_list = [int(n) for n in laps or [] if int(n) in recorded]
    for m in _LAP_RE.finditer(text or ""):
        lap_list += [int(n) for n in _NUM_RE.findall(m.group(1)) if int(n) in recorded]
    labels = [label] if label else []
    labels += [f"T{n}" for n in _LABEL_RE.findall(text or "")]
    for lap in lap_list:
        key = ("lap", lap)
        if key not in seen:
            seen.add(key)
            out.append({"kind": "lap", "lap": lap, "corner": label, "text": f"Lap {lap}"})
    for lb in labels:
        key = ("corner", lb)
        if key not in seen:
            seen.add(key)
            out.append(
                {
                    "kind": "corner",
                    "corner": lb,
                    "lap": lap_list[0] if lap_list else None,
                    "text": (titles or {}).get(lb, lb),
                }
            )
    return out


def section_rows(doc: dict | None) -> list[dict]:
    """One row per analysis section: title, status badge, and its text or points."""
    doc = _d(doc)
    recorded = set(_d(doc.get("references")).get("laps") or [])
    titles = _corner_titles(doc)
    rows = []
    for section in doc.get("sections") or []:
        status = section.get("status") or "unavailable"
        items = []
        if "items" in section:
            for item in section.get("items") or []:
                text = item.get("text") or ""
                if item.get("basis"):
                    text = f"{text} (from {BASIS_LABELS.get(item['basis'], item['basis'])})"
                items.append(
                    {
                        "text": text,
                        "refs": refs(item.get("text") or "", item.get("laps"), item.get("corner"),
                                     recorded, titles),
                    }
                )
        text = section.get("text")
        if status == "refused":
            body = section.get("reason") or "Refused."
        elif status == "unavailable":
            body = "The analysis is unavailable for this run."
        elif text is not None:
            body = text
        elif not items:
            body = "Nothing to report."
        else:
            body = ""
        kept = status in {"ok", "repaired"}
        rows.append(
            {
                "name": section.get("name"),
                "title": section.get("title") or section.get("name"),
                "status": status,
                "badge": STATUS_LABELS.get(status, status),
                "tone": STATUS_TONE.get(status, "muted"),
                "body": body,
                "refs": refs(text or "", None, None, recorded, titles) if kept else [],
                "items": items if kept else [],
            }
        )
    return rows


def header(doc: dict | None) -> dict:
    """The panel's header line and the note it shows above the sections."""
    doc = _d(doc)
    analysis = _d(doc.get("analysis"))
    kept = doc.get("kept_sections")
    total = len(doc.get("sections") or [])
    if analysis.get("available"):
        status = f"{integer(kept)}/{total} sections checked · {doc.get('model') or NA}"
    else:
        status = "deterministic only"
    meta = " · ".join(
        part
        for part in (
            f"run {doc.get('run_id')}" if doc.get("run_id") else "",
            status,
            "written at session end" if doc.get("trigger") == "session_end" else "regenerated",
            doc.get("generated_at") or "",
        )
        if part
    )
    return {"meta": meta, "note": doc.get("note") or ""}


def result_rows(doc: dict | None) -> list[tuple[str, str]]:
    """The deterministic result as key/value pairs; ``n/a`` where it was not recorded."""
    det = _d(_d(doc).get("deterministic"))
    res = _d(det.get("result"))
    fuel = _d(det.get("fuel"))

    def pos(value: Any) -> str:
        return f"P{int(value)}" if is_num(value) and value else NA

    best = lap_time(res.get("best_time"))
    if is_num(res.get("best_lap")) and best != NA:
        best = f"{best} (lap {int(res['best_lap'])})"
    return [
        ("Start", pos(res.get("start_position"))),
        ("Finish", pos(res.get("finish_position"))),
        ("Laps", integer(res.get("laps"))),
        ("Clean laps", integer(res.get("clean_laps"))),
        ("Best lap", best),
        ("Median lap", lap_time(res.get("median_time"))),
        ("Pit stops", integer(res.get("pit_stops"))),
        ("Incidents", integer(res.get("incidents"), "x")),
        ("Fuel used", num(fuel.get("used_l"), 1, " L")),
        ("Fuel per lap", num(fuel.get("per_lap_l"), 2, " L")),
    ]


def loss_rows(doc: dict | None, limit: int = 8) -> list[dict]:
    """Recurring corners first, from the Layer-1 findings: clickable corner rows."""
    det = _d(_d(doc).get("deterministic"))
    out = []
    for row in (det.get("recurring") or [])[:limit]:
        label = row.get("corner")
        out.append(
            {
                "corner": label,
                "title": corner_title({**row, "label": label}),
                "text": (
                    f"lost time on {integer(row.get('laps_losing'))} laps, "
                    f"{signed(row.get('total_loss_s'), 2, ' s')} in all; worst lap "
                    f"{integer(row.get('worst_lap'))} ({signed(row.get('worst_loss_s'), 2, ' s')})"
                ),
                "why": row.get("top_reason") or "",
                "lap": row.get("worst_lap"),
            }
        )
    return out


def reference_lap(doc: dict | None) -> int | None:
    ref = _d(_d(doc).get("references")).get("reference_lap")
    return int(ref) if is_num(ref) else None


def empty_text(run_id: str | None) -> str:
    if not run_id:
        return "No journal run selected: record or replay a session to debrief it."
    return (
        "No debrief for this run yet. One is written when a race segment ends; "
        "Regenerate writes one now."
    )


# --- the Debrief board (December 2026 redesign) -----------------------------------------
# The board is ``GET /api/v1/sessions/{id}/debrief/board?run=`` (``rtv.debrief.board``):
# the server picks the three things to work on; these helpers only format it, join it to
# the run's calls (``model.calls``) and to the Layer-1 findings of the lap pair on screen.
# The web review's Debrief screen runs a JS twin of these board helpers
# (``frontend/js/review/debrief-model.js``); both pass ``view_golden/debrief.json``.

RANK_TONE = {"most_repeated": "warn", "time_loss": "warn", "keep_doing": "good"}


def board_header(board: dict | None, track: str | None = None) -> dict:
    """The result row: positions, best and typical lap, the stop, incidents."""
    res = _d(_d(board).get("result"))

    def pos(value: Any) -> str:
        return f"P{int(value)}" if is_num(value) and value else NA

    start, finish = pos(res.get("start_position")), pos(res.get("finish_position"))
    stop = _d(res.get("stop"))
    stop_laps = [n for n in stop.get("laps") or [] if is_num(n)]
    if stop_laps:
        stop_text = ", ".join(f"Lap {int(n)}" for n in stop_laps)
    elif is_num(stop.get("count")) and stop["count"]:
        stop_text = f"{int(stop['count'])} stop{'s' if stop['count'] != 1 else ''}"
    else:
        stop_text = "None"
    fuel = stop.get("fuel_added_l")
    session = _d(board).get("session_type")
    where = ", ".join(p for p in (track, f"{session} session" if session else "") if p)
    return {
        "result": f"{start} → {finish}" if NA not in (start, finish) else finish,
        "best": lap_time(res.get("best_time")),
        "best_lap": f"lap {int(res['best_lap'])}" if is_num(res.get("best_lap")) else "",
        "typical": lap_time(res.get("median_time")),
        "stop": stop_text,
        "stop_fuel": f"+{num(fuel, 1)} L" if is_num(fuel) and fuel > 0 else "",
        "incidents": integer(res.get("incidents"), "x"),
        "offs": f"{integer(res.get('offs'))} offs" if is_num(res.get("offs")) else "",
        "laps": f"{integer(res.get('laps'))} laps · {integer(res.get('clean_laps'))} clean",
        "where": where,
    }


def mentions(calls: list, corner: str | None, name: str | None, agent: str = "coach") -> int:
    """How many on-air lines of one agent named this corner (by name or label)."""
    if not corner and not name:
        return 0
    words = [w for w in (name, corner) if w]
    pattern = re.compile(
        "|".join(rf"\b{re.escape(w)}\b" if w == corner else re.escape(w) for w in words),
        re.IGNORECASE,
    )
    count = 0
    for call in calls or []:
        for line in getattr(call, "radio", []) or []:
            if line.get("agent") != agent or line.get("status") not in ("on_time", "late"):
                continue
            if pattern.search(line.get("text") or ""):
                count += 1
    return count


def focus_cards(board: dict | None, calls: list | None = None) -> list[dict]:
    """The three things to work on, ready to paint (rank, tone, footer line)."""
    out = []
    for i, item in enumerate(_d(board).get("focus") or [], start=1):
        foot = item.get("source") or ""
        if item.get("kind") == "most_repeated":
            n = mentions(calls or [], item.get("corner"), item.get("name"))
            if n:
                foot = f"The coach called this {'once' if n == 1 else f'{n} times'} on the radio."
        lap = item.get("lap")
        out.append(
            {
                "rank": f"{i} · {str(item.get('label') or '').upper()}",
                "tone": RANK_TONE.get(item.get("kind"), "muted"),
                "title": item.get("title") or "",
                "meta": item.get("meta") or "",
                "body": item.get("body") or "",
                "foot": foot,
                "ref": (
                    {"kind": "corner", "corner": item.get("corner"), "lap": lap,
                     "text": f"Open lap {lap}"}
                    if is_num(lap)
                    else None
                ),
            }
        )
    return out


def lap_bars(board: dict | None) -> list[dict]:
    """One bar per timed lap: height = seconds off the best, a tag, a dot for an off."""
    bars = []
    for lap in _d(board).get("laps") or []:
        delta = lap.get("delta_s")
        tag = lap.get("tag")
        if tag == "best":
            text = "best"
        elif tag in ("start", "in", "out"):
            text = tag
        else:
            text = f"+{num(delta, 1)}" if is_num(delta) else NA
        bars.append(
            {
                "lap": lap.get("lap"),
                "delta": delta if is_num(delta) else None,
                "text": text,
                "tag": tag,
                "clean": bool(lap.get("clean")),
                "off": bool(lap.get("offs") or lap.get("incidents")),
                "incident": bool(lap.get("incidents")),
                "time": lap_time(lap.get("lap_time_s")),
            }
        )
    return bars


def pitwall_stats(calls: list | None, board: dict | None = None) -> dict:
    """The "How the pitwall did" card: on air, late, fixed, questions; the stop line."""
    from . import calls as cm

    calls = calls or []
    s = cm.summary(calls)
    late = [
        line.get("late_by_s")
        for call in calls
        for line in call.radio
        if line.get("status") == "late" and is_num(line.get("late_by_s"))
    ]
    questions = [c for c in calls if c.event_type == "driver_question"]
    answered = [
        c for c in questions if any(r["status"] in ("on_time", "late") for r in c.radio)
    ]
    instant = [c for c in answered if c.route == "instant"]
    stop = _d(_d(_d(board).get("result")).get("stop"))
    stop_line = ""
    laps = [int(n) for n in stop.get("laps") or [] if is_num(n)]
    if laps:
        fuel = stop.get("fuel_added_l")
        stop_line = (
            f"{'One stop' if len(laps) == 1 else f'{len(laps)} stops'}, on lap "
            + ", ".join(str(n) for n in laps)
            + (f", {num(fuel, 1)} L of fuel added." if is_num(fuel) and fuel > 0 else ".")
        )
    return {
        "has_calls": bool(calls),
        "tiles": [
            ("on_air", integer(s["on_air"]), "calls on air", "plain"),
            (
                "late",
                integer(s["late"]),
                "aired late" + (f", worst by {integer(max(late))} s" if late else ""),
                "warn" if s["late"] else "plain",
            ),
            ("fixed", integer(s["fixed"]), "wrong numbers caught and fixed before airing",
             "plain"),
            (
                "questions",
                integer(len(answered)),
                "of your questions answered"
                + (f", {len(instant)} instantly" if instant else ""),
                "plain",
            ),
        ],
        "stop": stop_line,
    }


def corner_rows(findings: dict | None) -> list[dict]:
    """The corner table of one lap pair, worst first: time and what changed.

    Renders ``/coaching/lap-findings`` (Layer 1) as it is: the time is the corner's net
    delta, "what changed" its two biggest diagnostics (losses first, else what went well).
    """
    rows = []
    for c in _d(findings).get("corners") or []:
        if c.get("off_map"):
            continue
        diags = [d for d in c.get("diags") or [] if not d.get("variance")]
        bad = sorted(
            (d for d in diags if not d.get("good")), key=lambda d: -(d.get("time_loss") or 0)
        )
        good = [d for d in diags if d.get("good")]
        dt = c.get("net_dt")
        picked = (bad if is_num(dt) and dt > 0 else good + bad)[:2] or bad[:2]
        text = "; ".join(_driver_words(d.get("text")) for d in picked if d.get("text"))
        rows.append(
            {
                "corner": c,
                "title": corner_title(c),
                "time": signed(dt, 3),
                "tone": "bad" if is_num(dt) and dt > 0 else "good",
                "text": text[:1].upper() + text[1:] if text else "",
                "dt": dt if is_num(dt) else 0.0,
            }
        )
    rows.sort(key=lambda r: -r["dt"])
    return rows


def _driver_words(text: Any) -> str:
    out = str(text or "").replace(" than ref", " than on your best lap")
    return out.replace(" vs reference", " vs your best lap").replace(" - ref ", ", best lap ")


def corner_head(findings: dict | None, best_lap: Any = None) -> tuple[str, str]:
    """The corner table's title and meta: which lap pair, the lap delta."""
    f = _d(findings)
    main, ref = f.get("main_lap"), f.get("ref_lap")
    if not is_num(main) or not is_num(ref):
        return "Corners", ""
    against = f"your best (lap {int(ref)})" if ref == best_lap else f"lap {int(ref)}"
    title = f"Corners: lap {int(main)} vs {against}"
    net = _d(f.get("chief")).get("net_lap")
    meta = f"{signed(net, 3)} s over the lap · worst first" if is_num(net) else "worst first"
    return title, meta
