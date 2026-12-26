"""How one call was made: the six steps from the car to the driver and back.

Pure Python, no Qt. :func:`build` takes a call (:mod:`rtv.desktop.model.calls`), the race
sheet it belongs to and, when the run's journal has them, its records with whole tool
results and drafts (``GET /sessions/{id}/pitwall-log``). Without them the steps are the
same, only with less detail: the live feed carries neither drafts nor looked-up numbers.

1. The car: what a fixed rule noticed. 2. Who takes it. 3. Write the call. 4. Check the
facts. 5. On the radio. 6. What the driver did, read from the next lap.

Everything is a sentence a driver can read. Checker text, payload keys, tool names and ids
stay in Diagnostics.
"""

from __future__ import annotations

import re
from typing import Any

from . import sheet as sm
from .activity import AGENTS
from .board import into_lap
from .calls import BLOCK_REASONS, Call, sentence, tool_label
from .format import humanise, integer, is_num, num

HEARD = ("on_time", "late")
#: The journal kinds :func:`build` reads. ``run_start`` is left out: it holds the model's
#: whole input, hundreds of kilobytes a run.
KINDS = (
    "race_event", "dispatch", "tool_call", "llm_call_end", "validate", "run_end",
    "radio_queued", "radio_held", "radio_aired", "radio_expired", "radio_superseded",
)
#: Parts of the wait shorter than this are not drawn (s).
PART_S = 0.5
#: Session seconds per wall second from which a replay is called fast.
FAST_REPLAY = 1.3
#: Words of a call used as its name.
NAME_WORDS = 5

#: What the rule that fired looks for.
RULES = {
    "pit_window_open": "A fixed rule works out which laps you can stop on.",
    "pit_window_closing": "A fixed rule spots that the last safe lap to stop is close.",
    "fuel_margin_low": "A fixed rule compares your fuel with the laps left.",
    "fuel_critical": "A fixed rule spots that the tank is nearly empty.",
    "offtrack": "The car itself reports when it leaves the track.",
    "incident": "The sim counted an incident point.",
    "lockup": "A fixed rule compares wheel speed with car speed under braking.",
    "wheelspin": "A fixed rule compares wheel speed with car speed on the throttle.",
    "recurring_issue": "A fixed rule counts the same mistake in the same place.",
    "track_limits": "A fixed rule counts how often you left the track.",
    "flag_change": "The flag comes straight from the sim.",
    "tyre_out_of_band": "A fixed rule watches tyre temperature and pressure.",
    "car_health_warning": "A fixed rule watches the car's warning lights and temperatures.",
    "driver_question": "You asked, so the pit wall has to answer.",
    "lap_completed": "Every finished lap is looked at.",
    "stint_lap_milestone": "A fixed rule counts the laps on this set of tyres.",
    "car_alongside": "The sim says when a car is next to you.",
    "penalty": "The flag comes straight from the sim.",
}
#: Whose subject is what.
SUBJECTS = {
    "strategist": "Fuel and stops are the strategist's subject",
    "vehicle_engineer": "The car and its tyres are the engineer's subject",
    "spotter": "Flags and other cars are the spotter's subject",
    "coach": "Driving is the coach's subject",
    "race_control": "Track limits and penalties are race control's subject",
}
RELEASED = {
    "straight": "until you were on a straight",
    "idle": "until the car was slow",
    "deadline": "as long as it could",
    "max_wait": "as long as it is allowed to",
}


def _d(value: Any) -> dict:
    return value if isinstance(value, dict) else {}


def line(text: str, tone: str = "text", marks: list[str] | None = None) -> dict:
    """One line of a step. ``tone``: text | strong | quiet | said | problem. ``marks``: the
    parts of ``text`` to highlight as wrong."""
    return {"text": text, "tone": tone, "marks": marks or []}


def _quoted(text: str) -> str:
    return f"\u201c{text}\u201d"


def _whole(seconds: float) -> str:
    n = max(1, int(seconds + 0.5))
    return f"{n} second{'' if n == 1 else 's'}"


#: ``slip 0.1742``: a share of one, said as a percentage.
_SHARE = re.compile(r"\b(slip|throttle|brake|worst)( of)? 0?\.(\d+)(?![\d.])")
_RAW = re.compile(r"(?<![\w.:/])(-?\d+\.\d{2,})(?![\d.])(\s?s\b)?")


def figures(text: str) -> str:
    """The figures of a written reason, rounded the way the screens show them."""
    def share(m: re.Match) -> str:
        return f"{m.group(1)}{m.group(2) or ''} {num(float(f'0.{m.group(3)}') * 100, 0)}%"

    def rounded(m: re.Match) -> str:
        value = float(m.group(1))
        tenths = abs(value) >= (0.1 if m.group(2) else 1)
        return f"{num(value, 1 if tenths else 2)}{m.group(2) or ''}"

    return _RAW.sub(rounded, _SHARE.sub(share, text))


def plain(text: Any) -> str:
    """An agent's written reason without tool names, payload keys, corner numbers and raw
    figures."""
    def words(m: re.Match) -> str:
        name = m.group(0).split(".")[-1]
        return tool_label(name) if name.startswith(("get_", "simulate_")) else humanise(
            re.sub(r"_(?:l|s|c|pct|kpa|kph)$", "", name)  # the unit is not a word
        )

    out = re.sub(r"\b(?:[a-z]+_?)+\.(?:[a-z]+_)*[a-z]+\b(?=[^\w]|$)|\b[a-z]+(?:_[a-z]+)+\b", words,
                 str(text or ""))
    out = re.sub(r"\bT\d+ (?=[A-Z])", "", out)
    return sentence(figures(re.sub(r"\s+", " ", out).strip()))


# --- which part of a call is shown ----------------------------------------------------


def main_entry(call: Call) -> dict | None:
    """The radio line the page is about: the first one heard, else the first one waiting."""
    for wanted in (HEARD, ("held", "queued")):
        for entry in call.radio:
            if entry["status"] in wanted:
                return entry
    return call.radio[0] if call.radio else None


def _main_run(call: Call, entry: dict | None) -> dict | None:
    if entry is not None:
        found = next((r for r in call.runs if r["message_id"] == entry["message_id"]), None)
        if found is not None or entry["instant"]:
            return found
    return call.runs[0] if call.runs else None


def name(call: Call, entry: dict | None = None) -> str:
    """The first words of a call, to call it by: ``Box this lap``."""
    entry = entry or main_entry(call)
    text = (entry or {}).get("text") or ""
    text = re.sub(r"^T\d+ (?=[A-Z])", "", text.strip())
    first = re.split(r"\s[\u2013\u2014-]\s|[,.;:!?\u2014](?:\s|$)", text, maxsplit=1)[0]
    words = first.split()
    return " ".join(words[:NAME_WORDS]) + ("\u2026" if len(words) > NAME_WORDS else "")


def of_call(records: list[dict] | None, call: Call) -> list[dict]:
    """The journal records that belong to one call, oldest first."""
    runs = {r["run_id"] for r in call.runs if r["run_id"]}
    messages = {r["message_id"] for r in call.radio}
    out = []
    for r in records or []:
        data = _d(r.get("data"))
        if r.get("run_id"):
            mine = r["run_id"] in runs
        elif str(r.get("kind")).startswith("radio"):
            mine = data.get("message_id") in messages
        else:
            mine = r.get("event_key") == call.event_key and r.get("session_time") == (
                call.session_time
            )
        if mine:
            out.append(r)
    return sorted(out, key=lambda r: r.get("seq") or 0)


# --- 1 and 2 --------------------------------------------------------------------------


def _car_step(data: dict, call: Call) -> list[dict]:
    lines = [line(f"{sm.happened(call)}.".replace("?.", "?"), "strong")]
    place = _d(call.payload.get("place"))
    segment = next(
        (s for s in data.get("segments") or []
         if call.event_type in sm.PLACED and s["id"] == sm.segment_at(data, _pct(call))), None,
    )
    where = sm.off_map_name(call) or (
        sm.segment_name(segment) if segment else place.get("name")
    )
    at = [str(where)] if where else []
    if is_num(call.lap) and call.lap >= 1:
        at.append(f"lap {call.lap}")
    if at:
        lines.append(line(sentence(", ".join(at)), "quiet"))
    rule = RULES.get(call.event_type, "A fixed rule spotted this.")
    ai = "" if call.event_type == "driver_question" else " No AI here."
    lines.append(line(rule + ai))
    return lines


def _pct(call: Call) -> Any:
    place = _d(call.payload.get("place"))
    at = place.get("lap_dist_pct")
    return at if is_num(at) else call.payload.get("lap_dist_pct")


def _who_step(call: Call) -> list[dict]:
    took = [a["agent"] for a in call.agents if a["status"] in ("took", "instant")]
    took += [r["agent"] for r in call.radio if r["agent"] and r["agent"] not in took]
    lines = [line(sm.voice(a), "said" if a in took else "quiet") for a in AGENTS]
    for item in lines:
        if item["tone"] == "said":
            item["bold"] = True
    if not took:
        if call.blocked:
            why = sentence(BLOCK_REASONS.get(call.blocked) or humanise(call.blocked))
            return [*lines, line(f"{why}, so nobody was asked.")]
        away = [a for a in call.agents if a["status"] in ("skipped", "dropped")]
        told = next((a for a in away if a["reason"] == "already_told"), None)
        if told:
            return [*lines, line(f"The {sm.voice(told['agent']).lower()} had already told you "
                                 "about this, so nobody took it.")]
        return [*lines, line("Nobody took it." if away else "This needs no words, so nobody was "
                                                          "asked.")]
    if len(took) == 1:
        why = SUBJECTS.get(took[0], "This is their subject")
        lines.append(line(f"{why}, so nobody else was asked."))
    else:
        names = [sm.voice(a).lower() for a in took]
        both = "both" if len(took) == 2 else "all"
        lines.append(line(f"The {', '.join(names[:-1])} and the {names[-1]} {both} have "
                          "something to say about this."))
    for a in call.agents:
        if a["status"] == "skipped" and a["reason"] == "cooldown":
            lines.append(line(f"The {sm.voice(a['agent']).lower()} had only just spoken, so it "
                              "was left out."))
    return lines


# --- 3: looking up and writing --------------------------------------------------------


def _span(values: list, digits: int = 0) -> str:
    known = [v for v in values if is_num(v)]
    if not known:
        return ""
    low, high = num(min(known), digits), num(max(known), digits)
    return low if low == high else f"{low} to {high}"


def _diagnostic(text: str) -> str:
    """A Layer-1 finding in plain words: ``lowest speed 8 km/h down``."""
    m = re.match(r"min speed ([+-])(\d+) km/h vs reference", text, re.IGNORECASE)
    if m:
        return f"lowest speed {m.group(2)} km/h {'down' if m.group(1) == '-' else 'up'}"
    return text[:1].lower() + text[1:]


def looked_up(tool: str, result: dict | None) -> str:  # noqa: C901 - one sentence per tool
    """What one lookup said, in a sentence; its plain name when the numbers are not here."""
    r = _d(result)
    if tool == "get_fuel_projection" and is_num(r.get("level_l")):
        per = f", {num(r['per_lap_l'], 2)} a lap" if is_num(r.get("per_lap_l")) else ""
        return f"{num(r['level_l'], 1)} litres on board{per}."
    if tool == "simulate_pit_outcome" and is_num(r.get("stop_lap")):
        parts = []
        if is_num(r.get("fuel_to_add_l")):
            parts.append(f"needs {num(r['fuel_to_add_l'], 1)} litres")
        if is_num(r.get("effective_loss_s")):
            parts.append(f"costs {integer(r['effective_loss_s'])} seconds")
        if is_num(r.get("rejoin_position")):
            parts.append(f"puts you out in P{integer(r['rejoin_position'])}")
        if parts:
            return f"A stop on lap {integer(r['stop_lap'])} {' and '.join(parts)}."
    if tool == "get_car_health" and (is_num(r.get("oil_temp")) or is_num(r.get("water_temp"))):
        parts = [
            f"{word} {integer(r[key])} degrees"
            for key, word in (("oil_temp", "oil"), ("water_temp", "water")) if is_num(r.get(key))
        ]
        lights = len(r.get("engine_warnings") or [])
        parts.append(f"{lights} warning light{'' if lights == 1 else 's'} on" if lights
                     else "no warning lights")
        return f"{sentence(', '.join(parts))}."
    if tool == "get_tyre_trend":
        temps = _span(list(_d(r.get("temps_c")).values()))
        press = _span(list(_d(r.get("pressures_kpa")).values()))
        if temps:
            more = f", {press} kPa" if press else ""
            return f"Tyres {temps} degrees{more}."
    if tool == "get_corner_detail":
        live = _d(r.get("live"))
        corner = _d(_d(r.get("telemetry")).get("corner"))
        parts = []
        if is_num(live.get("count")):
            n = live["count"]
            times = "once" if n == 1 else f"{integer(n)} times"
            parts.append(f"Something went wrong there {times} so far.")
        found = [d["text"] for d in corner.get("diagnostics") or [] if not _d(d).get("good")
                 and d.get("text")]
        if found:
            parts.append(f"Against your best lap: {_diagnostic(found[0])}.")
        if parts:
            return " ".join(parts)
    if tool == "get_recent_detector_events" and is_num(r.get("returned")):
        return f"Read the last {integer(r['returned'])} things that happened."
    if tool == "get_standings_around_player":
        cars = r.get("cars")
        if isinstance(cars, list):
            return f"{len(cars)} cars around you." if cars else "No other cars in the data."
    return f"{sentence(tool_label(tool))}."


def _drafts(call: Call, run: dict, mine: list[dict]) -> list[dict]:
    """The drafts of a run: ``[{text, ok, marks, why: [..], seconds, trimmed}]``."""
    records = [r["data"] for r in mine if r["kind"] == "validate" and r["run_id"] == run["run_id"]]
    out: list[dict] = []
    if records:
        for d in records:
            if d.get("trimmed") and out:  # the same words with a sentence cut from the notes
                out[-1]["trimmed"] = True
                continue
            output = _d(d.get("output_full"))
            out.append(_draft(
                output.get("spoken_text") or "", bool(d.get("ok")),
                [*(d.get("unsupported_detail") or []), *(d.get("contradictions") or [])],
                d.get("unsupported") or [], bool(d.get("over_word_limit")), d.get("word_count"),
                bool(d.get("policy")),
            ))
    else:
        for c in run["checks"]:
            out.append(_draft("", c["ok"], c["reasons"], c["unsupported"], c["too_long"], None,
                              False))
    if out and not out[-1]["text"]:
        entry = next((r for r in call.radio if r["message_id"] == run["message_id"]), None)
        out[-1]["text"] = entry["text"] if entry and out[-1]["ok"] else ""
    seconds, spent = [], 0.0
    for r in mine:
        if r["kind"] != "llm_call_end" or r["run_id"] != run["run_id"]:
            continue
        spent += (r["data"].get("latency_ms") or 0) / 1000
        if r["data"].get("answered"):
            seconds.append(spent)
            spent = 0.0
    for draft, s in zip(out, seconds, strict=False):
        draft["seconds"] = s
    return out


def _marks(text: str, figures: list) -> list[str]:
    """The words of a draft that hold the figures the check refused: ``lap 14``."""
    out = []
    for figure in figures:
        found = re.search(r"\d+(?:\.\d+)?", str(figure))
        if not found:
            continue
        number = re.escape(found.group(0).removesuffix(".0"))
        m = re.search(rf"\b(?:lap |P)?{number}(?:\.0)?(?![\d.]*\d)", text, re.IGNORECASE)
        if m and m.group(0) not in out:
            out.append(m.group(0))
    return out


def reason(detail: Any) -> str:
    """Why the check refused one thing, without its own jargon."""
    text = str(detail or "")
    what = re.split(r"\s\((?!s\))", text, maxsplit=1)[0].strip()
    what = re.sub(r"(\d)\.0\b", r"\1", what)
    if "every lap" in text:
        return "It did not happen on every lap."
    if "figure from the radio" in text:
        return f"{what} is the strategist's number, not one it looked up itself."
    named = re.search(r"names '(.+?)', which is", text)
    if named:
        return f"It names {named.group(1)}, but this was about another corner."
    if "matches" in text and what:
        what = f"Lap {what}" if "(lap number)" in text else sentence(what)
        return f"{what} is in none of the data it looked up."
    return "Something in it did not match the data."


def _draft(
    text: str, ok: bool, details: list, figures: list, too_long: bool, words: Any, policy: bool
) -> dict:
    why = []
    if not ok:
        why = list(dict.fromkeys(reason(d) for d in details))
        if policy:
            why.append("It broke a rule for this kind of call.")
    marks = [] if ok else _marks(text, figures)
    if too_long and not why:
        count = f" at {integer(words)} words" if is_num(words) else ""
        why.append(f"Too long for the radio{count}.")
    elif not ok and not why:
        why.append("Something in it did not match the data.")
    elif why and text and figures and not marks:
        why.append("That was in the notes for the screen, not in the words for you.")
    return {"text": text, "ok": ok and not (too_long and why), "marks": marks, "why": why,
            "seconds": None, "trimmed": False}


def _write_step(run: dict | None, drafts: list[dict], mine: list[dict], entry: dict | None):
    if run is None:
        if entry is not None:
            return [line("Nothing to write", "strong"),
                    line("These are fixed words filled in with numbers from the car. No AI, no "
                         "waiting.")]
        return [line("Nothing was written.", "quiet")]
    results = {}
    for r in mine:
        if r["kind"] == "tool_call" and r["run_id"] == run["run_id"]:
            results.setdefault(r["data"].get("tool"), r["data"].get("result_full"))
    lines = []
    tools = list(dict.fromkeys([*results, *run["tools"]]))
    if tools:
        lines.append(line("Looks up the numbers first", "strong"))
        lines.append(line(" ".join(looked_up(t, results.get(t)) for t in tools)))
        lines.append(line("Then writes", "strong"))
    timed = [d["seconds"] for d in drafts if d["seconds"] is not None]
    if run["status"] == "working":
        lines.append(line("Writing now."))
    elif len(timed) > 1:
        lines.append(line(f"First draft in {_whole(timed[0])}, second in {integer(timed[1])}."))
    elif timed:
        lines.append(line(f"One draft, in {_whole(timed[0])}."))
    elif is_num(run["latency_ms"]):
        lines.append(line(f"Done in {_whole(run['latency_ms'] / 1000)}."))
    else:
        lines.append(line("No draft came back.", "quiet"))
    return lines


# --- 4, 5 and 6 -----------------------------------------------------------------------


def _check_step(run: dict | None, drafts: list[dict], entry: dict | None) -> list[dict]:
    if run is None:
        if entry is None:
            return [line("Nothing to check.", "quiet")]
        return [line("Nothing to check", "strong"),
                line("The numbers come straight from the car, so they cannot be made up.")]
    if not drafts:
        return [line("Waiting for a draft." if run["status"] == "working" else "No draft to check.",
                     "quiet")]
    lines = []
    for i, d in enumerate(drafts, 1):
        which = f"Draft {i}" if len(drafts) > 1 else "The draft"
        if d["ok"]:
            lines.append(line(f"{which}{',' if len(drafts) > 1 else ''} passed", "strong"))
            lines.append(line("Every number in it is in the data it looked up."))
        else:
            last = i == len(drafts)
            gone = run["fact_check"] in ("withheld", "failed") and last
            verdict = "not said" if gone else "sent back" if not last else "trimmed"
            comma = "," if len(drafts) > 1 else ""
            lines.append(line(f"{which}{comma} {verdict}", "problem"))
            if d["text"]:
                lines.append(line(_quoted(d["text"]), "text", d["marks"]))
            lines += [line(w) for w in d["why"]]
        if d["trimmed"]:
            lines.append(line("One sentence was cut from the notes on the screen. The words for "
                              "you did not change."))
    return lines


def _radio_step(call: Call, entry: dict | None, start: tuple[int, float] | None) -> list[dict]:
    if entry is None:
        if call.status == "working":
            return [line("Not said yet.", "quiet")]
        return [line("Nothing was said.", "quiet")]
    lines = []
    if entry["text"] and entry["status"] != "withheld":
        lines.append({**line(_quoted(entry["text"]), "said"), "bold": True})
    status = entry["status"]
    into = into_lap(entry["air_time"], start)
    if status == "late":
        lines.append(line(f"Late: {into}" if into else "Said late", "strong"))
        if is_num(entry["late_by_s"]):
            lines.append(line(f"The words were {_whole(entry['late_by_s'])} old by then."))
    elif status == "on_time":
        lines.append(line(sentence(into) if into else "Said on time", "strong"))
    elif status == "held":
        lines.append(line("Waiting for the straight", "strong"))
    elif status == "queued":
        lines.append(line("Next on the radio", "strong"))
    elif status == "withheld":
        lines.append(line("Not said", "strong"))
        lines.append(line("It could not be made to match the data, so it was held back."))
    else:
        lines.append(line("Never said", "strong"))
        lines.append(line("It was out of date before the radio was free."))
    if is_num(entry["held_s"]) and entry["held_s"] >= PART_S:
        until = RELEASED.get(entry["released_by"], "for a better moment")
        lines.append(line(f"It waited {_whole(entry['held_s'])}, {until}."))
    for other in call.radio:
        if other is not entry and other["status"] in HEARD and other["text"]:
            lines.append(line(f"{sm.voice(other['agent'])} also said: {_quoted(other['text'])}",
                              "quiet"))
    return lines


def _did_step(data: dict, calls: list[Call], call: Call, entry: dict | None, lap: int | None):
    if entry is None or entry["status"] not in HEARD:
        return [line("Nothing to act on, because nothing was said.", "quiet")]
    heard = sm.lap_at(data, entry["air_time"]) or call.lap
    topic_list = sm.topics(data, calls)
    topic = next((t for t in topic_list if t["call"].id == call.id), None)
    said = next(
        (s for s in (topic or {}).get("said") or [] if s["message_id"] == entry["message_id"]),
        None,
    )
    if not is_num(heard):
        return [line("Too early to tell.", "quiet")]
    sheet = sm.build(data, calls, lap)
    if re.match(r"\W*box\b", entry["text"] or "", re.IGNORECASE):
        return _stopped(data, calls, sheet, int(heard), lap)
    # What the call is about: where its event happened, else the corner its words name.
    row = next((r for r in sheet["rows"] if said and r["id"] == said["subject"]), None)
    if said and said["advice"] and row and row["kind"] in ("corner", "run"):
        known = {item["lap"] for item in sheet["laps"] if item["known"]}
        after = [c for c in row["cells"] if c["lap"] > heard and c["lap"] in known]
        if not after:
            text = "The race ended before you came back here." if lap is None else (
                "The next lap will show whether it helped.")
            return [line(text, "quiet")]
        made = sm.repeats(data, topic_list, row["id"], said["mistakes"])
        about = said["mistakes"]
        rest = sm.repeats(data, topic_list, row["id"], [k for k in sm.ISSUES if k not in about])
        first = after[0]["lap"]
        lines = [line(_next_time(after[0], row["name"], made.get(first, []), rest.get(first, []),
                                 bool(about)), "strong")]
        again = [c for c in after[1:] if c["tone"] or c["lap"] in made]
        since = "It has not gone wrong there since."
        if any(c["lap"] in rest for c in after[1:]):
            since = ("That has not happened there since." if about
                     else "No time was lost there since.")
        if len(after) > 1:
            lines.append(line(
                f"It went wrong again on {len(again)} of the {len(after) - 1} laps after that."
                if again else since
            ))
        return lines
    return [line("Nothing to measure.", "strong"),
            line("This call did not ask you to change how you drive.")]


def _did(kinds: list[str]) -> list[str]:
    """``["locked up", "spun the wheels"]``."""
    return [sm.ISSUES[k][:1].lower() + sm.ISSUES[k][1:] for k in sm.ISSUES if k in kinds]


def _next_time(cell: dict, where: str, made: list[str], rest: list[str], about: bool) -> str:
    """The first lap after a call. ``made``: the mistakes the call was about (``about``: it was
    about any) that happened on it; ``rest``: the other ones that did."""
    again = _did(made)
    if cell["tone"] == "off" and "offtrack" not in made:
        again.insert(0, "ran wide")
    if cell["tone"] == "loss":
        lost = f"lost {cell['mark'].lstrip('+')} seconds there"
        return f"Lap {cell['lap']}: {' and '.join([lost, *(f'{a} again' for a in again)])}."
    if again:
        return f"Lap {cell['lap']}: {' and '.join(again)} there again."
    if rest:
        fine = "it did not happen again" if about else "no time lost"
        return f"Lap {cell['lap']}: {fine}, but you {' and '.join(_did(rest))} there."
    return f"Lap {cell['lap']}: no problem at {where}." if not where.startswith("Run ") else (
        f"Lap {cell['lap']}: no problem there.")


def _stopped(data: dict, calls: list[Call], sheet: dict, heard: int, lap: int | None):
    fuel = sheet["rows"][0]
    stops = [c["lap"] for c in fuel["cells"] if c["tone"] == "stop" and (lap is None or
                                                                       c["lap"] < lap)]
    stop = next((n for n in stops if n >= heard), None)
    if stop is None:
        if lap is not None and lap <= heard:
            return [line("The lap is not over yet.", "quiet")]
        return [line(f"You did not stop on lap {heard}.", "strong")]
    lines = [line(f"Pitted at the end of lap {stop}.", "strong")]
    entry = next((c.payload.get("fuel") for c in calls if c.event_type == "pit_entry"
                  and c.lap == stop), None)
    left = next((c.payload.get("fuel") for c in calls if c.event_type == "pit_exit"
                 and is_num(c.lap) and c.lap in (stop, stop + 1)), None)
    if is_num(left):
        took = f"{integer(left - entry)} litres went in. " if is_num(entry) else ""
        after = next((r for r in data.get("race") or [] if r["lap"] == stop + 1), None)
        enough = (
            after is not None and is_num(after.get("fuel_laps")) and is_num(after.get("laps_total"))
            and after["fuel_laps"] >= after["laps_total"] - after["lap"]
        )
        lines.append(line(f"{took}You left with {integer(left)}"
                          f"{', enough to finish' if enough else ''}."))
    return lines


# --- where the time went --------------------------------------------------------------


def _wall(records: list[dict], kind: str, first: bool = True, **data: Any) -> float | None:
    found = [
        r["wall_ms"] / 1000
        for r in records
        if r["kind"] == kind and is_num(r.get("wall_ms"))
        and all(_d(r.get("data")).get(k) == v for k, v in data.items())
    ]
    return (found[0] if first else found[-1]) if found else None


def time_spent(call: Call, entry: dict | None, run: dict | None, drafts: list[dict],
               mine: list[dict]) -> dict | None:
    """``{total, parts: [{name, seconds, bad}], rest, note}`` in real seconds, or ``None``."""
    if entry is None or entry["status"] not in HEARD:
        return None
    began = _wall(mine, "race_event") or _wall(mine, "dispatch")
    aired = _wall(mine, "radio_aired", message_id=entry["message_id"])
    if began is None or aired is None or aired <= began:
        return None
    total = aired - began
    parts = []
    timed = [d for d in drafts if d["seconds"] is not None]
    if run is not None and timed:
        writing = sum(d["seconds"] for d in timed)
        ended = _wall([r for r in mine if r["run_id"] == run["run_id"]], "run_end")
        if ended is not None:
            busy = ended - (run["latency_ms"] or writing * 1000) / 1000 - began
            if busy >= PART_S:
                who = sm.voice(run["agent"]).lower()
                parts.append({"name": f"The {who} was busy", "seconds": busy, "bad": False})
        names = ["First draft", "Second draft", "Third draft"] if len(timed) > 1 else ["Writing"]
        for i, d in enumerate(timed):
            parts.append({"name": names[min(i, len(names) - 1)], "seconds": d["seconds"],
                          "bad": i > 0})
        if ended is not None and aired - ended >= PART_S:
            held = is_num(entry["held_s"]) and entry["held_s"] > 0
            what = "Waiting for the straight" if held else "Waiting for the radio"
            parts.append({"name": what, "seconds": aired - ended, "bad": False})
    if run is None and total >= PART_S:
        held = is_num(entry["held_s"]) and entry["held_s"] > 0
        parts.append({"name": "Waiting for the straight" if held else "Waiting for the radio",
                      "seconds": total, "bad": False})
    note = ""
    if is_num(entry["air_time"]) and is_num(call.session_time):
        rate = (entry["air_time"] - call.session_time) / total
        if rate >= FAST_REPLAY and total >= 1:
            times = "double" if 1.7 <= rate <= 2.3 else f"{num(rate, 1)} times real"
            note = (f"This replay ran at {times} speed, which made the call later than it would "
                    "be in a live race.")
    return {"total": total, "parts": parts,
            "rest": max(0.0, total - sum(p["seconds"] for p in parts)), "note": note}


def _rest_text(spent: dict, run: dict | None) -> str:
    if run is None:
        return "Fixed words need no thinking time."
    if spent["rest"] < 0.1:
        return "Everything else took less than a tenth of a second."
    return f"Everything else took {num(spent['rest'], 1)} seconds."


# --- not every problem goes round -----------------------------------------------------


def others(data: dict | None, calls: list[Call], call: Call, lap: int | None = None) -> list[dict]:
    """Up to four real moments of this race that stopped earlier in the loop:
    ``[{where, title, text}]``, the ones nearest in time to ``call``."""
    data = data or {}
    topic_list = sm.topics(data, calls)
    near = call.lap if is_num(call.lap) else 0

    def closest(items: list) -> Any:
        return min(items, key=lambda i: (abs((i[0] or 0) - near), i[0] or 0), default=None)

    def where(t: dict) -> str:
        c = t["call"]
        segment = next((s for s in data.get("segments") or [] if s["id"] == t["subject"]), None)
        what = sm.off_map_name(c) or (
            sm.segment_name(segment) if segment else sm.happened(c)
        )
        return f"Lap {c.lap}, {what[:1].lower() + what[1:] if not segment else what}"

    seen = [t for t in topic_list if t["call"].id != call.id and is_num(t["lap"]) and t["lap"] >= 1]
    out = []
    held = closest([
        (t["lap"], t) for t in seen
        if t["call"].route == "skipped" and t["call"].agents[0]["reason"] == "cooldown"
    ])
    if held:
        why = sm.held_back(held[1], topic_list).removeprefix("Held back. ")
        out.append({"where": where(held[1]), "title": "Held back",
                    "text": f"{sm.happened(held[1]['call'])}, but {why[:1].lower()}{why[1:]}. "
                            "It waits so it doesn't talk over you."})
    asked = closest([
        (t["lap"], t) for t in seen
        if t["call"].event_type == "driver_question" and t["call"].route == "instant"
        and t["call"].radio[0]["text"]
    ])
    if asked:
        c = asked[1]["call"]
        out.append({"where": f"Lap {c.lap}, {_quoted(c.payload.get('text') or 'a question')}",
                    "title": "Answered with no AI",
                    "text": f"A plain number lookup: {_quoted(c.radio[0]['text'])}"})
    fixed = closest([
        (t["lap"], t) for t in seen
        if t["call"].route == "instant" and t["call"].event_type != "driver_question"
        and t["call"].radio[0]["text"]
    ])
    if fixed:
        out.append({"where": where(fixed[1]), "title": "Fixed words, no AI",
                    "text": f"{_quoted(fixed[1]['call'].radio[0]['text'])} Flags and incidents "
                            "skip the drafting step."})
    nobody = []
    for row in sm.build(data, calls, lap)["rows"]:
        for r in sm.rounds(data, calls, row["id"], lap) if row["kind"] in ("corner", "run") else ():
            if r["silent"] == sm.NO_RULE:
                cell = next(c for c in row["cells"] if c["lap"] == r["lap"])
                nobody.append((float(cell["mark"].lstrip("+") or 0), r["lap"], row["name"], r))
    if nobody:
        _, n, segment, r = max(nobody, key=lambda i: i[0])
        out.append({"where": f"Lap {n}, {segment}", "title": "Nobody was asked",
                    "text": f"{r['saw']}. No rule watches for that yet, so it only shows on the "
                            "sheet."})
    return out


# --- the page -------------------------------------------------------------------------


def build(
    data: dict | None,
    calls: list[Call] | None,
    call: Call,
    records: list[dict] | None = None,
    lap: int | None = None,
) -> dict:
    """The page for one call.

    ``{title, sub, sent_back, steps: [{key, title, lines}], spent, spent_text, reason,
    others}``. ``lap`` is the lap the car is on (``None``: the race is over), as in
    :func:`rtv.desktop.model.sheet.build`. ``records`` are journal records; those of other
    calls are ignored.
    """
    data, calls = data or {}, calls or []
    mine = of_call(records, call)
    entry = main_entry(call)
    run = _main_run(call, entry)
    drafts = _drafts(call, run, mine) if run else []
    sent_back = sum(1 for d in drafts[:-1] if not d["ok"])
    heard_lap = sm.lap_at(data, entry["air_time"]) if entry else None
    row = next((r for r in data.get("laps") or [] if r["lap"] == heard_lap), None)
    start = (heard_lap, row["start_s"]) if row and is_num(row.get("start_s")) else None
    if start is None and heard_lap is not None:  # the lap being driven is not in the sheet yet
        before = next((r for r in data.get("laps") or [] if r["lap"] == heard_lap - 1), None)
        if before and is_num(before.get("start_s")) and is_num(before.get("time_s")):
            start = (heard_lap, before["start_s"] + before["time_s"])
    spent = time_spent(call, entry, run, drafts, mine)

    words = name(call, entry)
    if words and entry["status"] != "withheld":
        title = f"How {_quoted(words)} was made"
    elif call.status == "working":
        title = "A call in the making"
    else:
        title = "Why nothing was said"
    total = spent["total"] if spent else None
    if total is None and entry and entry["status"] in HEARD and is_num(call.session_time):
        total = entry["air_time"] - call.session_time if is_num(entry["air_time"]) else None
    noticed = "you asking" if call.event_type == "driver_question" else "the car noticing"
    if total is not None:
        took = _whole(total) if total >= 1 else "Less than a second"
        sub = f"{took} from {noticed} to the words in your ear."
    elif call.status == "working":
        sub = "It has not been said yet."
    else:
        sub = "It never reached the radio."
    if sent_back:
        sub += f" {'One draft was' if sent_back == 1 else f'{sent_back} drafts were'} sent back."
    out = {
        "title": title,
        "sub": sub,
        "sent_back": sent_back,
        "steps": [
            {"key": "car", "title": "1. The car", "lines": _car_step(data, call)},
            {"key": "who", "title": "2. Who takes it", "lines": _who_step(call)},
            {"key": "write", "title": "3. Write the call",
             "lines": _write_step(run, drafts, mine, entry)},
            {"key": "check", "title": "4. Check the facts",
             "lines": _check_step(run, drafts, entry)},
            {"key": "radio", "title": "5. On the radio",
             "lines": _radio_step(call, entry, start)},
            {"key": "did", "title": "6. What you did",
             "lines": _did_step(data, calls, call, entry, lap)},
        ],
        "spent": spent,
        "spent_text": f"{_rest_text(spent, run)} {spent['note']}".rstrip() if spent else "",
        "reason": _reason(run, mine),
        "others": others(data, calls, call, lap),
    }
    return out


def _reason(run: dict | None, mine: list[dict]) -> dict | None:
    """The agent's own written reason: ``{title, text, risks}``; ``None`` without one."""
    if run is None:
        return None
    outputs = [
        _d(r["data"].get("output_full")) for r in mine
        if r["kind"] == "validate" and r["run_id"] == run["run_id"]
    ]
    if not outputs or run["fact_check"] in ("withheld", "failed"):
        return None
    text = plain(outputs[-1].get("rationale") or outputs[-1].get("detail_text"))
    if not text:
        return None
    risks = [plain(r).rstrip(".") + "." for r in outputs[-1].get("risks") or [] if r]
    who = sm.voice(run["agent"])
    who = who if who == "Pit wall" else f"The {who.lower()}"
    return {"title": f"{who}'s full reason", "text": _quoted(text), "risks": risks}
