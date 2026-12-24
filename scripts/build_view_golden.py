"""Build the shared view golden file from the Spa example payloads.

    python scripts/build_view_golden.py          write tests/fixtures/view_golden/
    python scripts/build_view_golden.py --check  only report, write nothing

Each case is one view-model call on real Spa payloads (``tests/spa_payloads.py``)
or a small edge case. The script runs every case through the Python desktop models
and, under node, through the JS view models, and keeps as the expected value the
fields both sides return identically. It fails, and writes nothing, when the two
sides disagree on a shared field or one side throws: that is a drift to fix in the
code, not in the golden file. Fields only one side returns are listed, not kept.

Regenerate after an intended view change, then review the diff like any test change.
Test-only: nothing at runtime reads the golden file.
"""

from __future__ import annotations

import argparse
import copy
import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from tests import spa_payloads as spa  # noqa: E402
from tests import view_golden  # noqa: E402

RUNNER = ROOT / "frontend" / "js" / "run-golden-tests.mjs"

# The journal slice: the first ten minutes of the agents-on race. State records keep
# only their clock fields, which is all the view models read from them.
JOURNAL_UNTIL_S = 600.0
STATE_EVERY_S = 30.0
# Every fifth map point is still ~280 points round Spa; enough for nearest-point cases.
TRACK_POINT_STRIDE = 5


# Task B1: the same slice as the radio would now record it. The strategist's real
# "box this lap" (computed 229.7 s, aired 317.8 s) airs tagged late, and the coach's
# real hairpin cue is dropped at its air time as no longer true. Test data only.
LATE_ID = "fd8c4e03a6c93cb1"
EXPIRED_ID = "386c95aadfe737d5"
EXPIRED_REASON = "lap 3 has passed (now lap 4)"
# Task B3: an engineer "box now" queued at the same yellow is replaced by the
# strategist's real critical box call when that is published. Test data only.
SUPERSEDED_BY_ID = "13dfdf18da914f37"
SUPERSEDED_ID = "b3e0c2d9f1a7e440"
SUPERSEDED_REASON = "replaced by the strategist's critical pit_stop call"
SUPERSEDED_AT = 540.0


def _air_journal(journal: list[dict]) -> list[dict]:
    out = []
    aired = {
        (r.get("data") or {}).get("message_id"): r["session_time"]
        for r in journal
        if r["kind"] == "radio_aired"
    }
    for rec in journal:
        rec = copy.deepcopy(rec)
        data = rec.get("data") or {}
        mid = data.get("message_id")
        if rec["kind"] == "radio_aired" and mid == EXPIRED_ID:
            out.append({**rec, "kind": "radio_expired", "data": {
                **data, "reason": EXPIRED_REASON, "age_s": round(rec["session_time"] - 367.7, 1),
            }})
            continue
        if rec["kind"] == "radio_aired" and mid == LATE_ID:
            out.append({**rec, "kind": "radio_late", "data": {**data, "late_by_s": 88.1,
                                                                "max_age_s": 30.0}})
            rec["data"] = {**data, "late": True, "late_by_s": 88.1}
        if rec["kind"] == "radio" and mid == LATE_ID:
            data.update(
                late=True,
                late_by_s=round(aired[mid] - data["session_time"], 1),
                max_age_s=30.0,
                air_session_time=aired[mid],
                spoken_text="Late call: " + data["spoken_text"],
            )
        if rec["kind"] == "radio" and mid == EXPIRED_ID:
            data.update(
                expired=True,
                expired_reason=EXPIRED_REASON,
                speak=False,
                air_session_time=aired[mid],
            )
        out.append(rec)
    template = next(
        r for r in out if r["kind"] == "radio" and r["data"]["message_id"] == SUPERSEDED_BY_ID
    )
    seq = max(r.get("seq") or 0 for r in out)
    engineer = copy.deepcopy(template)
    engineer["seq"] = seq + 1
    engineer["agent"] = "vehicle_engineer"
    engineer["data"].update(
        agent="vehicle_engineer",
        priority="advisory",
        subject="damage_stop",
        spoken_text="Box this lap, the front-left is losing pressure.",
        detail_text="Front-left pressure falling.",
        data={"finding": "damage", "pit_request": "box_now"},
        message_id=SUPERSEDED_ID,
        superseded=True,
        superseded_by=SUPERSEDED_BY_ID,
        superseded_reason=SUPERSEDED_REASON,
        speak=False,
        air_session_time=SUPERSEDED_AT,
    )
    out.append(engineer)
    out.append({
        **{k: template.get(k) for k in ("wall_ms", "tick", "event_key")},
        "seq": seq + 2,
        "session_time": SUPERSEDED_AT,
        "kind": "radio_superseded",
        "agent": "vehicle_engineer",
        "data": {
            "agent": "vehicle_engineer", "message_id": SUPERSEDED_ID, "priority": "advisory",
            "subject": "damage_stop", "by_message_id": SUPERSEDED_BY_ID,
            "by_agent": "strategist", "by_priority": "critical", "rule": "critical",
            "group": "pit_stop", "reason": SUPERSEDED_REASON,
        },
    })
    return out


def _refusal_records() -> list[dict]:
    """One coach run the validator refused twice, as the journal records it (A3)."""
    base = {"agent": "coach", "run_id": "coach-1", "event_key": "offtrack", "tick": 201300}
    detail = "27.74091339111328 km/h (no speed figure in the data matches)"
    return [
        {**base, "seq": 1, "wall_ms": 1000, "session_time": 367.7, "kind": "run_start",
         "data": {"model": "kimi-k3"}},
        {**base, "seq": 2, "wall_ms": 1100, "session_time": 367.7, "kind": "validate",
         "data": {"ok": False, "unsupported": ["4.66", "4.6610630306531675"],
                  "unsupported_detail": [detail, "4.6610630306531675 (no figure in the data "
                                                 "matches)"],
                  "word_count": 17, "repaired": False}},
        {**base, "seq": 3, "wall_ms": 1200, "session_time": 367.7, "kind": "validate",
         "data": {"ok": False, "unsupported": ["4.66"], "unsupported_detail": [detail],
                  "word_count": 15, "repaired": True}},
        {**base, "seq": 4, "wall_ms": 1300, "session_time": 367.7, "kind": "run_end",
         "data": {"outcome": "refused", "latency_ms": 12000.5}},
    ]


# The final agents-on Spa run (all five agents, schema 3: template calls, late radio,
# inbox superseding), cut to the fields the call model reads. See _call_cases.
CALLS_JOURNAL = ROOT / "tests" / "fixtures" / "journals" / "spa-final-calls.jsonl"
# The race state at lap 12 of that run (the Race screen), and its clock then.
RACE_STATE = ROOT / "tests" / "fixtures" / "race" / "spa-final-state-lap12.json"
RACE_NOW = 1654.4
# The Debrief board of that run (GET /sessions/{id}/debrief/board, as exported for Pages).
BOARD = ROOT / "tests" / "fixtures" / "journals" / "spa-final-board.json"
# GET /race-sheet of the same run, as the server answered it.
SHEET = ROOT / "tests" / "fixtures" / "journals" / "spa-final-sheet.json"
# Whole journal records of two of its calls: the drafts and what the agent looked up.
TWO_CALLS = ROOT / "tests" / "fixtures" / "journals" / "spa-final-two-calls.jsonl"
# GET /corner-study answers of that race, every fourth point, without the map.
STUDIES = ROOT / "tests" / "fixtures" / "race"


def _waiting_records() -> list[dict]:
    """A blocked event and an accepted one whose agent has not started: edge cases."""
    base = {"wall_ms": 1000, "tick": 1, "agent": None, "run_id": None}
    return [
        {**base, "seq": 1, "session_time": 10.0, "kind": "race_event", "event_key": "flag_change",
         "data": {"event_type": "flag_change", "lap": 1, "severity": "info", "payload": {}}},
        {**base, "seq": 2, "session_time": 10.0, "kind": "dispatch", "event_key": "flag_change",
         "data": {"event_type": "flag_change", "accepted": [], "skipped": {},
                  "blocked": "budget_exhausted"}},
        {**base, "seq": 3, "session_time": 20.0, "kind": "race_event",
         "event_key": "fuel_margin_low",
         "data": {"event_type": "fuel_margin_low", "lap": 2, "severity": "advisory",
                  "payload": {}}},
        {**base, "seq": 4, "session_time": 20.0, "kind": "dispatch",
         "event_key": "fuel_margin_low",
         "data": {"event_type": "fuel_margin_low", "accepted": ["strategist"], "skipped": {},
                  "blocked": None}},
        {**base, "seq": 5, "session_time": 21.0, "kind": "race_event",
         "event_key": "session_paused",
         "data": {"event_type": "session_paused", "lap": 2, "payload": {}}},
        {**base, "seq": 6, "session_time": 21.0, "kind": "dispatch",
         "event_key": "session_paused",
         "data": {"event_type": "session_paused", "accepted": [], "skipped": {},
                  "blocked": "new_reason"}},
    ]


def _held_records() -> list[dict]:
    """Two calls held for a straight, one aired since and one still waiting; test data only."""
    base = {"wall_ms": 1000, "tick": 1, "agent": "strategist", "run_id": None}

    def one(seq: int, t: float, kind: str, key: str, **data) -> dict:
        return {**base, "seq": seq, "session_time": t, "kind": kind, "event_key": key,
                "data": data}

    out = []
    for i, key in enumerate(("pit_window_closing", "fuel_critical")):
        t, mid = 10.0 + 20 * i, f"held-{i}"
        out += [
            one(len(out) + 1, t, "race_event", key, event_type=key, lap=3, severity="critical",
                payload={"laps_remaining": 2.1}),
            one(len(out) + 2, t, "radio_queued", key, message_id=mid, priority="critical"),
            one(len(out) + 3, t, "radio_held", key, message_id=mid, priority="critical",
                spoken_text="Box this lap.", held_reason="braking", airtime_s=1.6, max_hold_s=40.0),
        ]
    out.append(one(7, 41.5, "radio_aired", "pit_window_closing", message_id="held-0",
                   priority="critical", held_s=7.5, released_by="straight"))
    return out


def _inputs() -> dict:
    running = spa.load("racestate_running.json")
    findings = spa.load("lap_findings.json")
    race_state = json.loads(RACE_STATE.read_text("utf-8"))
    calls_journal = [
        json.loads(line) for line in CALLS_JOURNAL.read_text("utf-8").splitlines() if line
    ]
    journal = []
    last_state = None
    for rec in spa.journal():
        t = rec.get("session_time")
        if t is not None and t > JOURNAL_UNTIL_S:
            continue
        if rec["kind"] == "state":
            if last_state is not None and t - last_state < STATE_EVERY_S:
                continue
            last_state = t
            rec = {k: rec.get(k) for k in ("seq", "wall_ms", "session_time", "tick", "kind")}
            rec["data"] = {}
        journal.append(rec)

    status_on = spa.load("agents-on/pitwall-status.json")
    tripped = copy.deepcopy(status_on)
    tripped["budget_exhausted"] = True
    tripped["enabled"] = False
    tripped["agents"][0]["degraded"] = True

    # A field around the player for the tower, built from the running state's own
    # player so the numbers stay Spa's; .ibt replays carry no CarIdx field.
    field_state = copy.deepcopy(running)
    player = field_state["player"]
    cars = []
    for i, (pos, gap) in enumerate(
        [
            (1, -20.4),
            (2, -11.0),
            (3, -4.2),
            (4, -1.1),
            (5, None),
            (6, 0.9),
            (7, 3.3),
            (8, 7.75),
            (9, 12.0),
            (10, 30.5),
        ]
    ):
        is_player = gap is None
        cars.append(
            {
                "idx": 30 if is_player else 40 - i,
                "position": pos,
                "lap": player["lap"],
                "laps_completed": player["lap"] - 1,
                "last_lap_time": player["last_lap_time"] + i * 0.1,
                "best_lap_time": player["best_lap_time"] if is_player else 0,
                "gap_to_player": 0.0 if is_player else gap,
                "is_player": is_player,
                "on_pit_road": pos == 9,
                "track_surface": "on_track",
            }
        )
    field_state["standings"] = {
        "cars": cars,
        "player_idx": 30,
        "gap_basis": "reference_lap",
        "lap_length_m": 6930.0,
        "reference_lap_time": player["best_lap_time"],
    }
    field_state["capabilities"] = {**field_state["capabilities"], "standings": True}
    field_later = copy.deepcopy(field_state)
    field_later["session_time"] += 4.0
    for car in field_later["standings"]["cars"]:
        if car["idx"] == 37:  # P4 closing
            car["gap_to_player"] = -0.5
        if car["idx"] == 35:  # P7 opening
            car["gap_to_player"] = 4.5

    return {
        "state_idle": spa.load("racestate_idle.json"),
        "state_running": running,
        "state_end": spa.load("racestate_end.json"),
        "state_field": field_state,
        "state_field_later": field_later,
        "status_idle": spa.load("pitwall_status_idle.json"),
        "status_on": status_on,
        "status_tripped": tripped,
        "radio": spa.load("agents-on/pitwall-radio.json")["messages"],
        "events": spa.load("racestate_events_end.json")["events"],
        "activity": spa.load("agents-on/pitwall-activity.json")["records"],
        "refusal": _refusal_records(),
        "laps": spa.load("laps.json")["laps"],
        "corners": spa.load("lap_findings.json")["corners"],
        "track_points": spa.load("trackmap.json")["points"][::TRACK_POINT_STRIDE],
        "journal": journal,
        "journal_air": _air_journal(journal),
        "replay_running": spa.load("replay_status_running.json"),
        "calls_journal": calls_journal,
        "waiting": _waiting_records(),
        "held": _held_records(),
        "findings": {
            **{k: findings[k] for k in ("main_lap", "ref_lap")},
            "chief": {"net_lap": findings["chief"]["net_lap"]},
            "corners": findings["corners"],
        },
        "board": json.loads(BOARD.read_text("utf-8")),
        "race_sheet": json.loads(SHEET.read_text("utf-8")),
        "sheet_live": _live_sheet(json.loads(SHEET.read_text("utf-8")), 9),
        "sheet_two_stops": _two_stop_sheet(),
        "sheet_events": _sheet_events(),
        "race_state": race_state,
        "board_states": _board_states(race_state),
        "two_calls": [json.loads(r) for r in TWO_CALLS.read_text("utf-8").splitlines() if r],
        "studies": {p.stem.removeprefix("spa-final-corner-"): json.loads(p.read_text("utf-8"))
                    for p in sorted(STUDIES.glob("spa-final-corner-*.json"))},
        "race_states": _race_variants(race_state),
        "race_events": [
            r["data"]
            for r in reversed(calls_journal)
            if r["kind"] == "race_event" and (r["session_time"] or 0) <= RACE_NOW
        ],
        "live_feeds": _live_feeds(calls_journal),
    }


def _race_variants(state: dict) -> dict:
    """The lap-12 state bent into the Race screen's other branches. Test data only."""

    def bent(**changes):
        out = copy.deepcopy(state)
        for path, value in changes.items():
            node = out
            keys = path.split("__")
            for key in keys[:-1]:
                node = node.setdefault(key, {})
            node[keys[-1]] = value
        return out

    return {
        "lap9": bent(player__lap=9),
        "lap11": bent(player__lap=11),
        "pit": bent(player__on_pit_road=True),
        "yellow": bent(flags__phase="yellow"),
        "penalty": bent(race_control__penalty=["black"], race_control__serve_in_pit=True),
        "over": bent(flags__phase="checkered"),
        "no_plan": bent(plan={}),
        "no_stop": bent(plan={"version": 2, "stop_count": {"value": 0},
                              "pace_target_s": {"value": 141.2}}),
        "no_session": bent(capabilities={}),
        "old_temps": bent(tyres__temps_live=False, tyres__temps_read_lap=13),
        "old_temps_before": bent(
            tyres__temps_live=False,
            tyres__temps={"LF": 70.0, "RF": 80.0, "LR": 72.0, "RR": 71.0},
        ),
        "uneven": bent(tyres__temps={"LF": 70.0, "RF": 80.0, "LR": 72.0, "RR": 71.0}),
        "warning": bent(car_health__engine_warnings=["oil_pressure"]),
        "short": bent(fuel__margin_laps=0.4),
        "plenty": bent(fuel__margin_laps=2.6),
        "learning": bent(fuel__margin_laps=None),
        "laps_race": bent(session__laps_remaining=5, session__laps_total=20),
    }


def _live_feeds(journal: list[dict]) -> dict:
    """The journal split back into the three live feeds the socket pushes (merge_live)."""
    acts, events, radio = [], [], []
    for rec in journal:
        if (rec.get("session_time") or 0) > 900:
            break
        if rec["kind"] == "race_event":
            events.append({**rec["data"], "session_time": rec["session_time"]})
        elif rec["kind"] == "radio":
            radio.append(rec["data"])
        elif rec["kind"] != "state":
            acts.append(rec)
    return {"activity": acts, "events": events, "radio": radio}


def _ref(name: str, **at: object) -> dict:
    return {"$input": name, **at}


def _cases(inputs: dict) -> dict[str, list[dict]]:
    def case(module, name, fn, *args, **kwargs):
        out = {"name": name, "module": module, "fn": fn, "args": list(args)}
        if kwargs:
            out["kwargs"] = kwargs
        return out

    fmt = []
    for name, fn, args in [
        ("num of a real fuel level", "num", [5.137364864349365, 2]),
        ("num rounds a half up like toFixed", "num", [2.5, 0]),
        ("num rounds 0.125 up like toFixed", "num", [0.125, 2]),
        ("num of a negative half", "num", [-2.5, 0]),
        ("num of 1.005 (binary below the half)", "num", [1.005, 2]),
        ("num of negative zero", "num", [-0.0, 2]),
        ("num of a tiny negative", "num", [-0.0001, 2]),
        ("num of null", "num", [None]),
        ("num of a string", "num", ["3.2"]),
        ("num of a bool", "num", [True]),
        ("num with suffix", "num", [82.30874633789062, 1, " °C"]),
        ("integer rounds a half up", "integer", [2.5]),
        ("integer of a negative half", "integer", [-2.5]),
        ("integer of rpm", "integer", [1249.9979248046875, " rpm"]),
        ("lapTime of the best Spa lap", "lapTime", [140.61790466308594]),
        ("lapTime under a minute", "lapTime", [52.104]),
        ("lapTime that rounds to the minute", "lapTime", [59.9996]),
        ("lapTime of zero", "lapTime", [0]),
        ("clock of time remaining", "clock", [154.71901666026497]),
        ("clock with hours", "clock", [3753.2]),
        ("clock of a negative", "clock", [-1]),
        ("gap positive", "gap", [0.9]),
        ("gap negative uses a real minus", "gap", [-1.1]),
        ("gap zero", "gap", [0]),
        ("gap of null", "gap", [None]),
        ("signed fuel margin", "signed", [-0.706, 2]),
        ("signed with suffix", "signed", [1.25, 1, " L"]),
        ("trendArrow up", "trendArrow", [0.6, 0.5]),
        ("trendArrow inside the deadband", "trendArrow", [-0.4, 0.5]),
        ("trendArrow down", "trendArrow", [-0.51, 0.5]),
        ("trendArrow of null", "trendArrow", [None]),
        ("humanise an event key", "humanise", ["pit_window_open"]),
        ("humanise a dispatch key", "humanise", ["offtrack:lap:5"]),
        ("humanise null", "humanise", [None]),
        ("agentBadge", "agentBadge", ["vehicle_engineer"]),
        ("agentBadge of nothing", "agentBadge", [""]),
        ("stamp falls back to the session clock", "stamp", [None, 2554.2166666730686]),
        ("stamp with nothing", "stamp", [None, None]),
    ]:
        fmt.append(case("format", name, fn, *args))

    vm = []
    for state in ("state_idle", "state_running", "state_end", "state_field"):
        vm.append(case("view_model", f"statusView of {state}", "statusView", _ref(state)))
        vm.append(case("view_model", f"strategyView of {state}", "strategyView", _ref(state)))
        vm.append(case("view_model", f"tyreView of {state}", "tyreView", _ref(state)))
        vm.append(case("view_model", f"towerView of {state}", "towerView", _ref(state)))
    vm += [
        case(
            "view_model",
            "statusView with agents on",
            "statusView",
            _ref("state_running"),
            {"$opts": {"socket": True, "pitwall_status": _ref("status_on")}},
        ),
        case(
            "view_model",
            "connectionView with the socket down",
            "connectionView",
            _ref("state_running"),
            {"$opts": {"socket": False, "socket_detail": "code 1006"}},
        ),
        case(
            "view_model",
            "connectionView while a replay runs",
            "connectionView",
            _ref("state_running"),
            {"$opts": {"socket": True, "replay": _ref("replay_running")}},
        ),
        case(
            "view_model",
            "connectionView of a stale state",
            "connectionView",
            {"stale": True, "stale_reason": "no frames for 3 s"},
        ),
        case(
            "view_model",
            "connectionView of a live state",
            "connectionView",
            {"session": {"source": "live"}, "metrics": {"frames": 1234}},
        ),
        case("view_model", "connectionView of nothing", "connectionView", None),
        case("view_model", "llmView of nothing", "llmView", None),
        case("view_model", "llmView with agents off", "llmView", _ref("status_idle")),
        case("view_model", "llmView with agents on", "llmView", _ref("status_on")),
        case("view_model", "llmView tripped", "llmView", _ref("status_tripped")),
        case("view_model", "marginBand red", "marginBand", -0.706),
        case("view_model", "marginBand amber", "marginBand", 0.5),
        case("view_model", "marginBand green", "marginBand", 1.0),
        case("view_model", "marginBand unknown", "marginBand", None),
        case("view_model", "towerView expanded", "towerView", _ref("state_field"), expanded=True),
        case(
            "view_model",
            "towerView with trends and warnings",
            "towerView",
            _ref("state_field_later"),
            trends={"$trends": [_ref("state_field"), _ref("state_field_later")]},
            warnings={
                "$warnings": {
                    "events": [
                        {
                            "event_type": "traffic_close",
                            "session_time": inputs["state_field_later"]["session_time"] - 2,
                            "payload": {"car_idx": 37, "gap": -0.5, "side": "ahead"},
                        },
                        {
                            "event_type": "blue_flag",
                            "session_time": inputs["state_field_later"]["session_time"] - 30,
                            "payload": {"car_idx": 34, "gap": 3.3},
                        },
                    ],
                    "clock": inputs["state_field_later"]["session_time"],
                }
            },
        ),
        case(
            "view_model",
            "FuelHistory over the race states",
            "FuelHistory.points",
            [_ref("state_idle"), _ref("state_running"), _ref("state_running"), _ref("state_end")],
        ),
    ]
    for i, message in enumerate(inputs["radio"]):
        vm.append(
            case(
                "view_model",
                f"recommendationView of radio {i} ({message['agent']})",
                "recommendationView",
                {"$input": "radio", "index": i},
            )
        )
    vm.append(case("view_model", "recommendationView of nothing", "recommendationView", None))
    for i, event in enumerate(inputs["events"]):
        vm.append(
            case(
                "view_model",
                f"eventLine {i} ({event['event_type']})",
                "eventLine",
                {"$input": "events", "index": i},
            )
        )
    vm.append(
        case(
            "view_model",
            "eventLine of an unknown type",
            "eventLine",
            {"event_type": "new_kind", "severity": "advisory", "payload": {"a": 1, "b": "x"}},
        )
    )
    vm.append(case("view_model", "eventLine of nothing", "eventLine", None))

    act = [
        case("activity", "reduce the agents-on activity", "reduce", _ref("activity")),
        case("activity", "reduce up to 600 s", "reduce", _ref("activity"), 600),
        case("activity", "reduce the journal slice", "reduce", _ref("journal")),
        case("activity", "reduce the journal with a superseded call", "reduce",
             _ref("journal_air")),
        case("activity", "recentRuns", "recentRuns", {"$model": _ref("activity")}, 5),
        case("activity", "meanLatency", "meanLatency", {"$model": _ref("activity")}),
        case("activity", "meanLatency of nothing", "meanLatency", {"$model": []}),
    ]
    seen = set()
    for rec in inputs["activity"]:
        kind = rec["kind"]
        key = (kind, bool((rec.get("data") or {}).get("context_radio")))
        if key in seen:
            continue
        seen.add(key)
        act.append(case("activity", f"edgesFor {kind} #{rec['seq']}", "edgesFor", rec))
    act.append(
        case(
            "activity",
            "edgesFor a blocked dispatch",
            "edgesFor",
            {"kind": "dispatch", "data": {"blocked": True}},
        )
    )
    act.append(
        case(
            "activity",
            "edgesFor the driver's own call",
            "edgesFor",
            {"kind": "radio_aired", "agent": "driver", "data": {}},
        )
    )
    act.append(case("activity", "edgesFor nothing", "edgesFor", None))
    # Task A3: the validator's figures and reasons are shown rounded.
    for name, text in [
        ("a raw float", "withheld 4.66, 4.6610630306531675"),
        ("a reason", "27.74091339111328 km/h (no speed figure in the data matches)"),
        ("a lap time stays", "1:32.418 and 0.9674"),
        ("short decimals stay", "2.5 laps, 0.97 and 12"),
        ("a tiny negative", "-0.0001 s"),
        ("nothing", None),
    ]:
        act.append(case("activity", f"roundFigures of {name}", "roundFigures", text))
    act.append(case("activity", "reduce a refused run with reasons", "reduce", _ref("refusal")))

    rev = [
        case("review", "defaultLaps of the Spa laps", "defaultLaps", _ref("laps")),
        case("review", "defaultLaps of nothing", "defaultLaps", []),
        case("review", "lapAt mid-race", "lapAt", _ref("laps"), 1200.0),
        case("review", "lapAt before the start", "lapAt", _ref("laps"), 0.0),
        case("review", "bounds from laps", "bounds", None, _ref("laps")),
        case("review", "bounds of nothing", "bounds", None, []),
        case("review", "laneItems of the journal", "laneItems", _ref("journal"), _ref("laps")),
        case("review", "auditRows of the journal", "auditRows", _ref("journal")),
        case("review", "auditRows of a refused run with reasons", "auditRows", _ref("refusal")),
        case("review", "radioUpTo 400 s", "radioUpTo", _ref("journal"), 400.0, 5),
        case("review", "radioUpTo everything", "radioUpTo", _ref("journal"), None),
        case("review", "eventsUpTo 300 s", "eventsUpTo", _ref("journal"), 300.0),
        case("review", "laneItems with late and dropped calls", "laneItems",
             _ref("journal_air"), _ref("laps")),
        case("review", "radioUpTo with late and dropped calls", "radioUpTo",
             _ref("journal_air"), None),
        case("review", "radioUpTo 420 s, before the dropped call's air time", "radioUpTo",
             _ref("journal_air"), 420.0),
        case("review", "airBadge of a late call", "airBadge",
             {"late": True, "late_by_s": 88.1}),
        case("review", "airBadge rounds a half up", "airBadge",
             {"late": True, "late_by_s": 2.5}),
        case("review", "airBadge of a late call without its age", "airBadge", {"late": True}),
        case("review", "airBadge of a dropped call", "airBadge",
             {"expired": True, "expired_reason": EXPIRED_REASON}),
        case("review", "airBadge of a dropped call without a reason", "airBadge",
             {"expired": True}),
        case("review", "airBadge of a superseded call", "airBadge",
             {"superseded": True, "superseded_reason": SUPERSEDED_REASON}),
        case("review", "airBadge of a superseded call without a reason", "airBadge",
             {"superseded": True}),
        case("review", "radioUpTo 530 s, before the superseded call was dropped", "radioUpTo",
             _ref("journal_air"), 530.0),
        case("review", "airBadge of an ordinary call", "airBadge", {"late": False}),
        case("review", "airBadge of nothing", "airBadge", None),
        case("review", "toMetres", "toMetres", [0, 0.25, 0.5, 1], 6930.0),
        case("review", "toMetres without a length", "toMetres", [0, 0.5], 0),
        case("review", "cornerSpan without bounds", "cornerSpan", {"distance": 400.0}),
        case("review", "cornerSpan of nothing", "cornerSpan", None),
        case("review", "trackEvents of the journal", "trackEvents", _ref("journal")),
        case("review", "pointAtPct mid-lap", "pointAtPct", _ref("track_points"), 0.5),
        case("review", "pointAtPct across the line", "pointAtPct", _ref("track_points"), 0.9999),
    ]
    for lap in inputs["laps"][:3] + [{"is_valid": True, "lap_time": 0}]:
        rev.append(case("review", f"isClean lap {lap.get('lap')}", "isClean", lap))
    for corner in inputs["corners"][:3]:
        rev.append(case("review", f"cornerSpan {corner['label']}", "cornerSpan", corner))
    for agent, outcome, sort in [
        ("", "", "time"),
        ("strategist", "", "latency"),
        ("", "radio", "calls"),
        ("", "unfinished", "time"),
    ]:
        rev.append(
            case(
                "review",
                f"filterAudit agent={agent or 'any'} outcome={outcome or 'any'} sort={sort}",
                "filterAudit",
                {"$auditRows": _ref("journal")},
                agent=agent,
                outcome=outcome,
                sort=sort,
            )
        )
    return {
        "format": fmt,
        "view_model": vm,
        "activity": act,
        "review": rev,
        "calls": _call_cases(inputs, case),
        "pitwall": _pitwall_cases(case),
        "debrief": _debrief_cases(case),
        "race": _race_cases(case),
        "sheet": _sheet_cases(inputs, case),
        "now": _now_cases(case),
        "board": _board_cases(inputs, case),
        "loop": _loop_cases(inputs, case),
        "after": _after_cases(inputs, case),
        "corner": _corner_cases(inputs, case),
        "shell": _shell_cases(case),
    }


def _board_states(state: dict) -> dict[str, dict]:
    """The recorded state on lap 12, and changes to it that race never had; test data only."""

    def but(base: dict | None = None, **parts: dict) -> dict:
        out = copy.deepcopy(base or state)
        for name, values in parts.items():
            if isinstance(values, dict):
                out.setdefault(name, {})
                out[name] = {**(out[name] or {}), **values}
            else:
                out[name] = values
        return out

    def plan(**values: object) -> dict:
        return {**(state.get("plan") or {}), "revisions": [],
                **{k: {"value": v} for k, v in values.items()}}

    settled = {"laps_remaining": 5.4, "laps_to_finish": 5.2, "margin_laps": 0.2, "level": 21.6,
               "samples": 8}
    short = {"laps_remaining": 3.1, "laps_to_finish": 9.4, "margin_laps": -6.3, "level": 12.4}
    ahead = but(plan=plan(next_stop_lap=20, stop_count=1, fuel_to_add_l=31.5), fuel=short)
    no_stop = but(plan=plan(next_stop_lap=None, stop_count=0), fuel=settled)
    cars = [
        {"idx": 1, "position": 3, "last_lap_time": 140.2},
        {"idx": 0, "position": 4, "is_player": True, "gap_ahead": 4.2, "gap_behind": 0.7},
        {"idx": 2, "position": 5, "last_lap_time": 142.9},
    ]
    field = but(no_stop, capabilities={"standings": True},
                standings={"gap_basis": "est_time", "cars": cars}, player={"last_lap_time": 141.0})
    pitted = copy.deepcopy(field)
    pitted["standings"]["cars"][2]["on_pit_road"] = True
    return {
        "recorded": state,
        "nothing": {},
        "before lap 1": but(player={"lap": 0}),
        "practice": but(lifecycle={"session_type": "practice"}, plan=None),
        "stop ahead": ahead,
        "stop next lap": but(ahead, plan=plan(next_stop_lap=13, stop_count=1)),
        "stop moved": but(ahead, plan={**plan(next_stop_lap=15, stop_count=1, fuel_to_add_l=28.2),
                                       "revisions": [{"lap": 12, "accepted": True, "changes": {
                                           "next_stop_lap": {"from": 13, "to": 15}}}]}),
        "first plan": but(ahead, fuel={"samples": 2}, plan={
            **plan(next_stop_lap=15, stop_count=1, fuel_to_add_l=28.2),
            "revisions": [{"lap": 12, "changes": {"next_stop_lap": {"from": None, "to": 15}}}]}),
        "will not last the lap": but(ahead, fuel={"laps_remaining": 0.6}),
        "in the pits": but(player={"on_pit_road": True}),
        "in the pits, enough": but(no_stop, player={"on_pit_road": True}),
        "enough": no_stop,
        "just stopped": but(no_stop, player={"stint_start_lap": state["player"]["lap"]},
                            plan={**no_stop["plan"], "stops_done": 1}),
        "short, no plan": but(no_stop, fuel=short),
        "last lap": but(no_stop, fuel={"laps_to_finish": 0.8}),
        "learning": but(no_stop, fuel={"laps_remaining": None, "laps_to_finish": None}),
        "no fuel data": but(no_stop, fuel={"laps_remaining": None, "level": None},
                            capabilities={"fuel": False}),
        "over": but(lifecycle={"player_finished": True}),
        "stale": but(stale=True),
        "yellow": but(flags={"phase": "yellow", "since_session_time": 1650.0}),
        "red, stop due": but(flags={"phase": "red"}),
        "engine stopped": but(no_stop, car_health={"engine_warnings": ["engine_stalled"]}),
        "black flag": but(no_stop, race_control={"penalty": ["furled", "black"]}),
        "cars": field,
        "cars, one in the pits": pitted,
        "cars, no gaps yet": but(field, standings={"gap_basis": None}),
    }


def _now_cases(case) -> list[dict]:
    """The one thing to do now (model/now.py, shared/now-model.js)."""
    out = []
    for name in _board_states({"player": {"lap": 12}}):
        state = _ref("board_states", index=name)
        out.append(case("now", f"instruction {name}", "instruction", state,
                        {"$calls": _ref("calls_journal"), "up_to": RACE_NOW}))
        out.append(case("now", f"lapsToStop {name}", "lapsToStop", state))
    out.append(case("now", "instruction without calls", "instruction", _ref("race_state"), None))
    for side in ("car_left", "two_cars_right", "off"):
        event = {"seq": 1, "session_time": 1650.0, "kind": "race_event",
                 "event_key": "car_alongside",
                 "data": {"event_type": "car_alongside", "lap": 12, "payload": {"side": side}}}
        for now in (1652.0, 1671.0):
            out.append(case("now", f"{side} at {now}", "instruction", _ref("race_state"),
                            {"$calls": [event]}, now))
    for text in (
        "Box this lap, fuel only, 17.4 litres. Rejoin traffic unknown.",
        "Box, box, box this lap! Take fuel.",
        "Box now.",
        "Box next lap.",
        "Boxing day",
        "Box this lap, we are taking fuel and tyres because the front left has gone away badly.",
        "",
    ):
        out.append(case("now", f"stopWords {text[:30]!r} {len(text)}", "stopWords", text))
    return out


def _board_cases(inputs: dict, case) -> list[dict]:
    """The top of the Race screen (model/board.py, shared/board-model.js)."""
    from rtv.desktop.model import calls

    spa = _ref("race_sheet")
    out = []
    for name in inputs["board_states"]:
        state = _ref("board_states", index=name)
        now = {"$calls": _ref("calls_journal"), "up_to": RACE_NOW}
        out.append(case("board", f"board {name}", "board", spa, state, now, None, now=RACE_NOW))
        out.append(case("board", f"board {name}, no calls", "board", spa, state, []))
        out.append(case("board", f"facts {name}", "facts", spa, state))
        out.append(case("board", f"cars {name}", "cars", state))
    out.append(case("board", "facts of nothing", "facts", None, None))
    out.append(case("board", "cars with a rejoin", "cars", _ref("board_states", index="cars"),
                    None, 9))
    calm = _ref("board_states", index="enough")
    for kind in ("held", "waiting"):
        records = {"$calls": _ref(kind)}
        out.append(case("board", f"board with {kind} calls", "board", spa, calm, records))
        out.append(case("board", f"workingLine {kind}", "workingLine", records))
        for call in calls.build(inputs[kind]):
            one = {"$call": _ref(kind), "id": call.id}
            out.append(case("board", f"about {kind} {call.id}", "about", one))
            for i in range(len(call.radio)):
                entry = {"$entry": one, "index": i}
                out.append(case("board", f"radioLine {kind} {call.id} {i}", "radioLine", one,
                                entry, [2, 100.0]))
    seen = set()
    for call in calls.build(inputs["calls_journal"]):
        one = {"$call": _ref("calls_journal"), "id": call.id}
        for i, r in enumerate(call.radio):
            if (r["agent"], r["status"], call.event_type) in seen:
                continue
            seen.add((r["agent"], r["status"], call.event_type))
            entry = {"$entry": one, "index": i}
            start = [call.lap, (call.session_time or 0) - 30.5]
            for label, at in (("", None), (" on air", (r["air_time"] or 0) + 1)):
                out.append(case("board", f"radioLine {call.id} {i}{label}", "radioLine", one,
                                entry, start, at))
            out.append(case("board", f"radioLine {call.id} {i} speaking", "radioLine", one, entry,
                            None, None, r["message_id"]))
            out.append(case("board", f"cue {call.id} {i}", "cue", r["text"]))
    race = inputs["race_sheet"]["laps"]
    for lap in (3, 8, 11, 14, 16):
        end = next(r["start_s"] for r in race if r["lap"] == lap + 1) - 1
        state = {"player": {"lap": lap, "lap_dist_pct": 0.95}, "capabilities": {"session": True},
                 "session_time": end}
        now = {"$calls": _ref("calls_journal"), "up_to": end}
        out.append(case("board", f"driving at the end of lap {lap}", "driving", spa, state, now))
        out.append(case("board", f"board at the end of lap {lap}", "board", spa, state, now))
    for text in ("Don't brake earlier, carry the speed.", "No need to brake earlier.",
                 "Get to full throttle sooner, then brake earlier.", "Tyres are fine.", None):
        out.append(case("board", f"cue {text}", "cue", text))
    for t in (99.0, 100.0, 101.0, 159.6, 182.4, None):
        out.append(case("board", f"intoLap {t}", "intoLap", t, [2, 100.0]))
    for t in (140.6123, 59.97, 0, None):
        out.append(case("board", f"shortTime {t}", "shortTime", t))
    for status in (None, {"available": True}, {"available": False},
                   {"available": True, "enabled": False},
                   {"available": True, "budget_exhausted": True}):
        out.append(case("board", f"offNote {status}", "offNote", status))
    return out


def _loop_cases(inputs: dict, case) -> list[dict]:
    """How a call was made (model/loop.py, shared/loop-model.js)."""
    from rtv.desktop.model import calls

    spa = _ref("race_sheet")
    all_calls = {"$calls": _ref("calls_journal")}
    whole = {(r["session_time"], r["event_key"]) for r in inputs["two_calls"]
             if r["kind"] == "race_event"}
    out, seen = [], set()
    for call in calls.build(inputs["calls_journal"]):
        one = {"$call": _ref("calls_journal"), "id": call.id}
        full = (call.session_time, call.event_key) in whole
        if full:
            out.append(case("loop", f"build {call.id} with its records", "build", spa, all_calls,
                            one, _ref("two_calls")))
        key = (call.event_type, call.route, call.fact_check, len(call.radio))
        if key in seen and not full:
            continue
        seen.add(key)
        out.append(case("loop", f"build {call.id} ({call.event_type})", "build", spa, all_calls,
                        one, _ref("calls_journal")))
        out.append(case("loop", f"build {call.id} live", "build", spa,
                        {**all_calls, "up_to": (call.session_time or 0) + 40}, one, None,
                        call.lap))
    for kind in ("held", "waiting"):
        for call in calls.build(inputs[kind]):
            out.append(case("loop", f"build {kind} {call.id}", "build", spa,
                            {"$calls": _ref(kind)}, {"$call": _ref(kind), "id": call.id},
                            _ref(kind), 2))
    for text in (
        "fuel.laps_remaining is 2.1, see get_fuel_projection and T7 Speaker's Corner.",
        "margin_laps fell below the fuel_to_add_l figure", "Plain words.", None,
    ):
        out.append(case("loop", f"plain {text}", "plain", text))
    for text in (
        "14 (lap number) (no lap in the data matches)", "27.0 km/h (no speed figure matches)",
        "17.4 (that is a figure from the radio)",
        "the text names 'Campus', which is not the corner of this event", "contradiction", None,
    ):
        out.append(case("loop", f"reason {text}", "reason", text))
    for tool, result in (
        ("get_fuel_projection", {"level_l": 8.4, "per_lap_l": 3.975}),
        ("get_fuel_projection", None),
        ("simulate_pit_outcome", {"stop_lap": 12, "fuel_to_add_l": 17.44, "effective_loss_s": 25.2,
                                  "rejoin_position": 9}),
        ("get_car_health", {"oil_temp": 101.4, "water_temp": 88.6, "engine_warnings": ["x"]}),
        ("get_car_health", {"oil_temp": 101.4, "engine_warnings": []}),
        ("get_tyre_trend", {"temps_c": {"LF": 80.2, "RF": 91.7}, "pressures_kpa": {"LF": 180}}),
        ("get_corner_detail", {"live": {"count": 2}, "telemetry": {"corner": {"diagnostics": [
            {"text": "Good", "good": True},
            {"text": "Min speed -8 km/h vs reference (71 vs 79)", "good": False}]}}}),
        ("get_recent_detector_events", {"returned": 6}),
        ("get_standings_around_player", {"cars": []}),
        ("get_something_new", {"a": 1}),
    ):
        out.append(case("loop", f"lookedUp {tool} {json.dumps(result)[:40]}", "lookedUp", tool,
                        result))
    return out


def _after_cases(inputs: dict, case) -> list[dict]:
    """After the race (model/after.py, shared/after-model.js)."""
    spa, live, made_up = _ref("race_sheet"), _ref("sheet_live"), _ref("sheet_two_stops")
    final = {"$calls": _ref("calls_journal")}
    summary = {"start_position": 10, "finish_position": 5, "incidents": 9, "fuel_used_l": 67.3}
    out = [
        case("after", "headline", "headline", spa, summary),
        case("after", "headline without a summary", "headline", spa, None),
        case("after", "headline, same place", "headline", spa,
             {"start_position": 5, "finish_position": 5, "incidents": 0}),
        case("after", "headline, one point", "headline", spa, {"incidents": 1}),
        case("after", "headline so far", "headline", live, None),
        case("after", "headline of nothing", "headline", None, None),
        case("after", "helped", "helped", spa, final),
        case("after", "helped, no pit wall", "helped", spa, []),
        case("after", "helped, two stops", "helped", made_up, final),
    ]
    for name, data in (("spa", spa), ("live", live), ("two stops", made_up), ("nothing", None)):
        out.append(case("after", f"where {name}", "where", data))
        out.append(case("after", f"workOn {name}", "workOn", data, final))
        out.append(case("after", f"workOn {name}, six", "workOn", data, final, 6))
        out.append(case("after", f"finished {name}", "finished", data))
    for segment in inputs["race_sheet"]["segments"]:
        out.append(case("after", f"lapToOpen {segment['id']}", "lapToOpen", spa, final,
                        segment["id"]))
    for session in ({"track_name": "Spa", "started_at": "2026-11-01T18:54:32+00:00"}, None):
        out.append(case("after", f"raceLabel {session}", "raceLabel", session))
    return out


def _corner_cases(inputs: dict, case) -> list[dict]:
    """One corner (model/corner.py, shared/corner-model.js)."""
    out = []
    for name, study in inputs["studies"].items():
        ref = _ref("studies", index=name)
        off = {"cells": [{"lap": study["lap"], "tone": "off"}]}
        for label, row in (("", None), (", ran wide", off)):
            out.append(case("corner", f"words {name}{label}", "words", ref, row))
            out.append(case("corner", f"lapBars {name}{label}", "lapBars", ref, row))
        out.append(case("corner", f"ticks {name}", "ticks", ref))
        out.append(case("corner", f"speedTicks {name}", "speedTicks", ref))
        for i in range(0, len(study["x_m"]), max(1, len(study["x_m"]) // 6)):
            out.append(case("corner", f"reading {name} {i}", "reading", ref, i))
    out.append(case("corner", "ticks of nothing", "ticks", {}))
    out.append(case("corner", "speedTicks of nothing", "speedTicks", {}))
    return out


def _shell_cases(case) -> list[dict]:
    """The header (model/shell.py, shared/shell-model.js)."""
    spa, live = _ref("race_sheet"), _ref("sheet_live")
    out = [case("shell", "recorded", "recorded", spa),
           case("shell", "recorded nothing", "recorded", None)]
    for name in ("recorded", "nothing", "before lap 1", "practice", "over"):
        state = _ref("board_states", index=name)
        out.append(case("shell", f"shell header {name}", "header", state, spa))
        out.append(case("shell", f"shell header {name}, live", "header", state, live))
        out.append(case("shell", f"shell header {name}, no sheet", "header", state, None))
        out.append(case("shell", f"currentLap {name}", "currentLap", state))
    return out


def _live_sheet(sheet: dict, lap: int) -> dict:
    """The payload as a live client gets it on ``lap``: nothing after it exists yet."""
    return {
        **sheet,
        "laps": [r for r in sheet["laps"] if r["lap"] < lap],
        "race": [r for r in sheet["race"] if r["lap"] <= lap],
    }


def _two_stop_sheet() -> dict:
    """A made-up race for the rules Spa never reaches; test data only.

    Two stops (the second still to make), a caution, a lap with no split, unnamed corners
    and no known race length.
    """
    segments = [
        {"id": "to-T1", "kind": "run", "label": "T1", "name": None, "near": "before Hairpin",
         "from": 0.0, "to": 0.3},
        {"id": "T1", "kind": "corner", "label": "T1", "name": None, "near": "before Hairpin",
         "from": 0.3, "to": 0.6},
        {"id": "T2", "kind": "corner", "label": "T2", "name": "Hairpin", "from": 0.6, "to": 0.8},
        {"id": "to-line", "kind": "run", "label": None, "name": None, "from": 0.8, "to": 1.0},
    ]
    kinds = ["start", "clean", "clean", "in", "out", "clean", "caution", "clean", "clean"]
    splits = {2: [20.0, 30.0, 20.0, 20.0], 3: [20.1, 30.6, 21.2, 20.0], 6: [20.0, 30.7, 19.9, 20.0],
              9: [20.0, 32.5, 20.0, 20.3]}
    times = [98.0, 90.0, 91.9, 95.0, 112.0, 90.6, 130.0, 91.0, 92.8]
    laps, start = [], 100.0
    for n, (kind, time_s) in enumerate(zip(kinds, times, strict=True), 1):
        laps.append({"lap": n, "kind": kind, "time_s": time_s, "start_s": start,
                     "split": splits.get(n)})
        start += time_s

    def row(lap: int, window: list | None, stop: int | None) -> dict:
        return {"lap": lap, "position": 3, "incidents": 0, "fuel_laps": 6.0, "window": window,
                "stop_lap": stop, "stops_left": 1, "fuel_to_add_l": None, "laps_total": None,
                "finished": False}

    return {
        "schema": 1, "session_id": "made-up", "run_id": None, "track": "Test track",
        "car": None, "segments": segments, "laps": laps, "notes": ["A note."],
        "race": [row(2, [2, 5], 4), row(3, [3, 5], 4), row(4, [4, 4], 4), row(5, [5, 11], 9),
                 row(6, None, None), row(7, [7, 12], 8), row(8, [8, 12], 9)],
    }


def _sheet_events() -> list[dict]:
    """One made-up event per sentence Spa has no example of; test data only."""
    events = [
        ("lockup", {}), ("recurring_issue", {"issue": "lockup"}),
        ("recurring_issue", {"issue": "late_braking", "occurrences": 1, "window_laps": 1}),
        ("track_limits", {}), ("incident", {}), ("fuel_margin_low", {"margin_laps": 0.44}),
        ("fuel_margin_low", {}), ("pit_exit", {}), ("stint_lap_milestone", {}),
        ("flag_change", {"from": "red", "to": "green"}), ("flag_change", {}),
        ("tyre_out_of_band", {"measure": "tyre_temp_trend", "corner": "LF", "value": -2.04}),
        ("tyre_out_of_band", {"measure": "tyre_axle_imbalance"}),
        ("car_health_warning", {"measure": "oil_temp"}), ("car_health_warning", {}),
        ("driver_question", {}), ("traffic_close", {}), ("lap_completed", {}),
    ]
    return [
        {"seq": i, "kind": "race_event", "session_time": 100.0 + i, "agent": None,
         "event_key": f"{name}-{i}",
         "data": {"event_type": name, "key": f"{name}-{i}", "lap": 2, "payload": payload}}
        for i, (name, payload) in enumerate(events, 1)
    ]


def _sheet_cases(inputs: dict, case) -> list[dict]:
    """The race sheet (model/sheet.py, shared/sheet-model.js)."""
    from rtv.desktop.model import calls

    spa, live, made_up = _ref("race_sheet"), _ref("sheet_live"), _ref("sheet_two_stops")
    final = {"$calls": _ref("calls_journal")}
    at = {lap: {"$calls": _ref("calls_journal"), "up_to": t}
          for lap, t in ((2, 372.0), (9, 1300.0), (12, 1720.0))}
    out = [
        case("sheet", "the race over", "build", spa, final),
        case("sheet", "lap 1 of the recording", "build", spa, {"$calls": []}, 1),
        case("sheet", "lap 2 of the recording", "build", spa, at[2], 2),
        case("sheet", "lap 12 of the recording", "build", spa, at[12], 12),
        case("sheet", "lap 9 as a live client sees it", "build", live, at[9], 9),
        case("sheet", "two stops, the second overdue", "build", made_up, None, 10),
        case("sheet", "two stops, lap 5", "build", made_up, None, 5),
        case("sheet", "two stops, lap 7", "build", made_up, None, 7),
        case("sheet", "two stops, over", "build", made_up, None),
        case("sheet", "nothing yet", "build", None, None),
        case("sheet", "nothing yet on lap 1", "build", None, None, 1),
        case("sheet", "ledger of the race", "ledger", spa),
        case("sheet", "ledger on lap 12", "ledger", spa, 12),
        case("sheet", "ledger with two stops and a caution", "ledger", made_up),
        case("sheet", "ledger of nothing", "ledger", None),
        case("sheet", "verdicts of the race", "verdicts", spa, final),
        case("sheet", "verdicts without calls", "verdicts", made_up, None),
        case("sheet", "verdicts of nothing", "verdicts", None, None),
        case("sheet", "rounds of nothing", "rounds", None, None, "fuel"),
        case("sheet", "rounds of T7 on lap 7", "rounds", spa, final, "T7", 7),
    ]
    for subject in ["fuel", "car"] + [s["id"] for s in inputs["race_sheet"]["segments"]]:
        out.append(case("sheet", f"rounds of {subject}", "rounds", spa, final, subject))
    for pct in (0.0, 0.48, 0.9004, 0.99999, 1.0, None):
        out.append(case("sheet", f"segmentAt {pct}", "segmentAt", spa, pct))
    for t in (0.0, 81.8, 1797.0, 2600.0, None):
        out.append(case("sheet", f"lapAt {t}", "lapAt", spa, t))
    for text in ("Brake earlier for Speaker\u2019s corner, then Campus.", "T3: too fast", "T33",
                 "Nothing named", None):
        out.append(case("sheet", f"segmentInText {text}", "segmentInText", spa, text))
    for text in ("Slow into the corner before Hairpin.", "Slow into Hairpin."):
        out.append(case("sheet", f"segmentInText {text}", "segmentInText", made_up, text))
    for agent in ("vehicle_engineer", "race_control", None):
        out.append(case("sheet", f"voice {agent}", "voice", agent))
    seen = set()
    for call in calls.build(inputs["calls_journal"]):
        key = (call.event_type, call.payload.get("to"), call.payload.get("issue"))
        if key not in seen:
            seen.add(key)
            out.append(case("sheet", f"happened {call.id} ({call.event_type})", "happened",
                            {"$call": _ref("calls_journal"), "id": call.id}))
    for call in calls.build(inputs["sheet_events"]):
        out.append(case("sheet", f"happened, made up {call.id} ({call.event_type})", "happened",
                        {"$call": _ref("sheet_events"), "id": call.id}))
    return out


def _repeat(
    issue: str, occurrences: int, label: str, name: str | None, near: str | None = None
) -> dict:
    place = {"label": label, "name": name, "lap_dist_pct": 0.42, "provisional": not (name or near)}
    if near:
        place["near"] = near
    return {
        "event_type": "recurring_issue",
        "payload": {"issue": issue, "occurrences": occurrences, "window_laps": 5,
                    "place": place},
    }  # fmt: skip


# Recurring problems for the watch list, shaped like the detector's payloads (test data):
# a newer lockup announcement replaces the first, offtrack repeats are counted from the
# offtrack events instead, and an unknown issue is ignored.
_REPEATS = [
    _repeat("lockup", 3, "T2", "Honda corner"),
    _repeat("wheelspin", 3, "T2", "Honda corner"),
    _repeat("lockup", 5, "T2", "Honda corner"),
    _repeat("lockup", 4, "C14", None),
    _repeat("offtrack", 3, "T5", "MG Corner"),
    _repeat("lockup", 3, "T3", None, "after Honda corner"),
    _repeat("wheelspin", 3, "C17", None, "after MG Corner"),
    _repeat("toString", 3, "T6", None),
]


def _single(issue: str, lap: int, label: str, name: str | None) -> dict:
    place = {"label": label, "name": name, "lap_dist_pct": 0.42, "provisional": name is None}
    return {"event_type": issue, "lap": lap, "payload": {"place": place}}


def _pattern(issue: str, laps: list[int], label: str, name: str | None) -> dict:
    event = _repeat(issue, len(laps), label, name)
    event["payload"] |= {"laps": laps, "last_lap": laps[-1]}
    return event


# The same card late in a race, newest event first as the screens hold them: a pattern
# still going on is counted up to now, a cured one has left the list (test data).
_REPEATS_LATE = [
    _single("lockup", 10, "T2", "Honda corner"),
    _single("lockup", 9, "T2", "Honda corner"),
    _single("wheelspin", 9, "T2", "Honda corner"),
    _pattern("lockup", [4, 6, 7, 8], "T2", "Honda corner"),
    _pattern("wheelspin", [2, 3, 4], "T2", "Honda corner"),
    _pattern("lockup", [1, 2, 3], "T5", "MG Corner"),
    _pattern("lockup", [2, 3, 4], "T2", "Honda corner"),
]


def _race_cases(case) -> list[dict]:
    """The Race screen (model/race.py, shared/race-model.js)."""
    calls = {"$calls": _ref("calls_journal"), "up_to": RACE_NOW}
    state = _ref("race_state")
    out = [
        case("race", "header at lap 12", "header", state),
        case("race", "header of nothing", "header", None),
        case("race", "nextAction at lap 12 with the calls", "nextAction", state, calls, RACE_NOW),
        case("race", "nextAction without calls", "nextAction", state),
        case("race", "fuelCard at lap 12", "fuelCard", state),
        case("race", "tyreCard at lap 12", "tyreCard", state),
        case("race", "carCard at lap 12", "carCard", state),
        case("race", "watch at lap 12", "watch", state, _ref("race_events"), calls),
        case("race", "watch without calls", "watch", state, _ref("race_events")),
        case("race", "watch of nothing", "watch", None, None),
        case("race", "watch with repeated lockups and wheelspin", "watch", None, _REPEATS),
        case("race", "watch late in a race", "watch", {"player": {"lap": 10}}, _REPEATS_LATE),
        case("race", "fieldNote at lap 12", "fieldNote", state),
        case("race", "working at lap 12", "working", calls, RACE_NOW),
        case("race", "working of the whole run", "working", {"$calls": _ref("calls_journal")}),
        case("race", "agentChips agents on", "agentChips", calls, _ref("status_on"), RACE_NOW),
        case("race", "agentChips agents off", "agentChips", calls, _ref("status_idle")),
        case("race", "agentChips tripped", "agentChips", calls, _ref("status_tripped")),
        case("race", "onAir at lap 12", "onAir", calls),
        case("race", "onAir of the whole run, 20", "onAir", {"$calls": _ref("calls_journal")}, 20),
        case("race", "agentsOffNote on", "agentsOffNote", _ref("status_on")),
        case("race", "agentsOffNote idle", "agentsOffNote", _ref("status_idle")),
        case("race", "agentsOffNote tripped", "agentsOffNote", _ref("status_tripped")),
        case("race", "agentsOffNote of nothing", "agentsOffNote", None),
        case("race", "agentName", "agentName", "vehicle_engineer"),
        case("race", "agentName unknown", "agentName", "pit_crew"),
    ]
    for name in ("lap9", "lap11", "pit", "yellow", "penalty", "over", "no_plan", "no_stop",
                 "no_session", "short", "plenty", "learning", "laps_race"):
        variant = {"$input": "race_states", "index": name}
        out.append(case("race", f"nextAction {name}", "nextAction", variant))
        out.append(case("race", f"header {name}", "header", variant))
        out.append(case("race", f"fuelCard {name}", "fuelCard", variant))
    for name in ("old_temps", "old_temps_before"):
        variant = {"$input": "race_states", "index": name}
        out.append(case("race", f"tyreCard {name}", "tyreCard", variant))
    for name in ("uneven", "warning", "no_session"):
        variant = {"$input": "race_states", "index": name}
        out.append(case("race", f"tyreCard {name}", "tyreCard", variant))
        out.append(case("race", f"carCard {name}", "carCard", variant))
    out.append(case("calls", "mergeLive of the first 15 minutes", "mergeLive",
                    {"$input": "live_feeds", "index": "activity"},
                    {"$input": "live_feeds", "index": "events"},
                    {"$input": "live_feeds", "index": "radio"}))
    out.append(case("calls", "mergeLive of nothing", "mergeLive", None, None, None))
    return out


def _pitwall_cases(case) -> list[dict]:
    """The Pitwall screen (model/pitwall.py, shared/pitwall-model.js)."""
    final = {"$calls": _ref("calls_journal")}
    early = {"$calls": _ref("calls_journal"), "up_to": 1660.0}
    out = [
        case("pitwall", "cards of the final run", "cards", final),
        case("pitwall", "cards at 1660 s", "cards", early),
        case("pitwall", "cards of the old journal", "cards", {"$calls": _ref("journal_air")}),
        case("pitwall", "cards of nothing", "cards", {"$calls": []}),
        case("pitwall", "lanes of the final run", "lanes", final),
        case("pitwall", "lanes of the old journal", "lanes", {"$calls": _ref("journal_air")}),
        case("pitwall", "lapMarks of the final run", "lapMarks", final),
        case("pitwall", "lapMarks of the edge journal", "lapMarks", {"$calls": _ref("waiting")}),
        case("pitwall", "topicCounts of the final run", "topicCounts", final),
        case("pitwall", "topicCounts of the old journal", "topicCounts",
             {"$calls": _ref("journal_air")}),
    ]
    for topic in ("all", "strategist", "spotter", "questions", "trouble"):
        out.append(case("pitwall", f"filterCalls {topic}", "filterCalls", final, topic))
    return out


def _debrief_cases(case) -> list[dict]:
    """The Debrief board helpers (model/debrief.py, review/debrief-model.js)."""
    final = {"$calls": _ref("calls_journal")}
    board = _ref("board")
    return [
        case("debrief", "boardHeader of the final run", "boardHeader", board,
             "Circuit de Spa-Francorchamps"),
        case("debrief", "boardHeader of nothing", "boardHeader", None),
        case("debrief", "focusCards with the calls", "focusCards", board, final),
        case("debrief", "focusCards without calls", "focusCards", board),
        case("debrief", "lapBars of the final run", "lapBars", board),
        case("debrief", "pitwallStats of the final run", "pitwallStats", final, board),
        case("debrief", "pitwallStats of nothing", "pitwallStats", {"$calls": []}),
        case("debrief", "mentions of Speaker's Corner", "mentions", final, "T4",
             "Speaker's Corner"),
        case("debrief", "mentions of nothing", "mentions", final, None, None),
        case("debrief", "cornerRows of lap 9 vs 6", "cornerRows", _ref("findings")),
        case("debrief", "cornerRows of nothing", "cornerRows", None),
        case("debrief", "cornerRows names an unnamed corner by its neighbour", "cornerRows",
             {"corners": [{"label": "T4", "name": None, "near": "before MG Corner",
                           "net_dt": 0.1, "diags": []}]}),
        case("debrief", "cornerHead against the best lap", "cornerHead", _ref("findings"), 6),
        case("debrief", "cornerHead against another lap", "cornerHead", _ref("findings"), 3),
        case("debrief", "cornerHead of nothing", "cornerHead", None),
    ]


def _call_cases(inputs: dict, case) -> list[dict]:
    """The call strips (model/calls.py, shared/call-model.js)."""
    from rtv.desktop.model import calls

    final = _ref("calls_journal")
    out = [
        case("calls", "build the old journal with late, dropped and replaced calls", "build",
             _ref("journal_air")),
        case("calls", "build a refused run", "build", _ref("refusal")),
        case("calls", "build a blocked and a waiting call", "build", _ref("waiting")),
        case("calls", "build a call held for a straight, then aired, and one still held",
             "build", _ref("held")),
        case("calls", "visible calls of the final run", "visible", {"$calls": final}),
        case("calls", "visible calls the coach was in", "visible", {"$calls": final}, "coach"),
        case("calls", "summary of the final run", "summary", {"$calls": final}),
        case("calls", "summary at 1660 s", "summary", {"$calls": final, "up_to": 1660.0}),
        case("calls", "summary of the old journal", "summary", {"$calls": _ref("journal_air")}),
        case("calls", "summary of nothing", "summary", {"$calls": []}),
        case("calls", "build nothing", "build", None),
    ]
    for name, text in [("an event", "pit_window_closing"), ("empty", ""), ("null", None)]:
        out.append(case("calls", f"sentence of {name}", "sentence",
                        None if text is None else text.replace("_", " ")))
    for tool in ("get_fuel_projection", "simulate_pit_outcome", "get_corner_detail", None):
        out.append(case("calls", f"toolLabel {tool}", "toolLabel", tool))

    def strips(records_ref, records, up_to=None, label=""):
        for call in calls.visible(calls.build(records, up_to)):
            marker = {"$call": records_ref, "id": call.id}
            if up_to is not None:
                marker["up_to"] = up_to
            out.append(case("calls", f"strip {label}{call.id} ({call.event_type})", "strip",
                            marker))

    strips(final, inputs["calls_journal"])
    strips(final, inputs["calls_journal"], 1660.0, "at 1660 s ")
    strips(_ref("journal_air"), _air_journal(inputs["journal"]), label="old journal ")
    strips(_ref("refusal"), inputs["refusal"], label="refused ")
    strips(_ref("waiting"), inputs["waiting"], label="edge ")
    strips(_ref("held"), inputs["held"], label="held ")
    return out


def _node_outputs(inputs: dict, cases: list[dict]) -> dict:
    node = shutil.which("node")
    if node is None:
        sys.exit("node is not on PATH; the JS side cannot be checked")
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "cases.json"
        path.write_text(json.dumps({"inputs": inputs, "cases": cases}), "utf-8")
        out = subprocess.run(
            [node, str(RUNNER), "--emit", str(path)], capture_output=True, text=True, check=True
        )
    return json.loads(out.stdout)


def _common(py, js, path, problems, one_sided):
    """The fields both sides return identically; differences go to ``problems``."""
    if isinstance(py, dict) and isinstance(js, dict):
        out = {}
        for key in py.keys() | js.keys():
            if key not in js or key not in py:
                one_sided.add(f"{path}.{key} ({'python' if key in py else 'js'} only)")
                continue
            out[key] = _common(py[key], js[key], f"{path}.{key}", problems, one_sided)
        return {k: out[k] for k in py if k in out}
    if isinstance(py, list) and isinstance(js, list) and len(py) == len(js):
        return [
            _common(p, j, f"{path}[{i}]", problems, one_sided)
            for i, (p, j) in enumerate(zip(py, js, strict=True))
        ]
    if view_golden.mismatch(py, js, path) is not None:
        problems.append(f"{path}: python {json.dumps(py)[:200]} vs js {json.dumps(js)[:200]}")
    return py


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--check", action="store_true", help="report only, write nothing")
    args = parser.parse_args()

    inputs = _inputs()
    groups = _cases(inputs)
    flat = [c for group in groups.values() for c in group]
    js_out = _node_outputs(inputs, flat)

    problems: list[str] = []
    one_sided: set[str] = set()
    expected: dict[str, object] = {}
    for c in flat:
        name = f"{c['module']}: {c['name']}"
        try:
            py = view_golden.neutral(view_golden.call(c, inputs))
        except Exception as err:  # noqa: BLE001 - reported, not hidden
            problems.append(f"{name}: python threw {err!r}")
            continue
        js = js_out[c["name"]]
        if not js["ok"]:
            problems.append(f"{name}: js threw {js['error'].splitlines()[0]}")
            continue
        expected[c["name"]] = _common(py, js["value"], name, problems, one_sided)

    for line in sorted(one_sided):
        print(f"one side only: {line}")
    if problems:
        print(f"\n{len(problems)} disagreements:")
        for line in problems:
            print(f"  {line}")
        return 1
    print(f"{len(flat)} cases agree.")
    if args.check:
        return 0

    out_dir = ROOT / "tests" / "fixtures" / "view_golden"
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "inputs.json").write_text(json.dumps(inputs, indent=None) + "\n", "utf-8")
    for module, group in groups.items():
        cases = [{**c, "expect": expected[c["name"]]} for c in group]
        (out_dir / f"{module}.json").write_text(
            json.dumps({"module": module, "cases": cases}, indent=1, ensure_ascii=False) + "\n",
            "utf-8",
        )
    print(f"wrote {out_dir.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
