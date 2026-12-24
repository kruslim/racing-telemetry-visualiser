"""Real telemetry end to end: a 42-minute iRacing GT3 race at Spa.

Import, lap detection, coaching findings and replay-as-live, all on a real
``.ibt`` rather than generated data. The file is too large to commit; fetch it
with ``python scripts/fetch_fixtures.py`` (CI caches it). Without it, this module
skips, so the default suite stays offline.

Expected values come from the file itself (iRacing's own ``LapLastLapTime`` and
``OnPitRoad``), not from anything RTV computed.
"""

from __future__ import annotations

import os
import time
from pathlib import Path

import pytest

pytest.importorskip("irsdk")
pytest.importorskip("duckdb")
pytest.importorskip("pyarrow")

FIXTURE = Path(
    os.environ.get(
        "RTV_REAL_IBT",
        Path(__file__).parent / "fixtures" / "real" / "audir8lmsevo2gt3_spa_race.ibt",
    )
)
pytestmark = pytest.mark.skipif(
    not FIXTURE.is_file(), reason="real .ibt fixture absent; run scripts/fetch_fixtures.py"
)

#: iRacing's official lap times for a few laps, read straight from the file.
OFFICIAL = {2: 143.965, 6: 140.618, 11: 141.030, 17: 140.722}
IN_LAP, OUT_LAP = 12, 13


@pytest.fixture(scope="module")
def client(tmp_path_factory):
    monkeypatch = pytest.MonkeyPatch()
    monkeypatch.setenv("RTV_DATA_DIR", str(tmp_path_factory.mktemp("real")))
    monkeypatch.setenv("RTV_AUTOSTART_LIVE", "false")
    monkeypatch.setenv("RTV_PITWALL", "true")
    from rtv.config import get_settings

    get_settings.cache_clear()
    from fastapi.testclient import TestClient

    from rtv.ingest.ibt import import_ibt
    from rtv.main import create_app

    try:
        with TestClient(create_app()) as c:
            services = c.app.state.services
            c.session_id = import_ibt(  # type: ignore[attr-defined]
                str(FIXTURE), services.writer, flatten_max=services.settings.array_flatten_max
            )
            yield c
    finally:
        monkeypatch.undo()
        get_settings.cache_clear()


def _laps(client) -> dict[int, dict]:
    rows = client.get(f"/api/v1/sessions/{client.session_id}/laps").json()["laps"]
    return {row["lap"]: row for row in rows}


def test_laps_carry_iracings_official_times(client):
    laps = _laps(client)
    assert len(laps) == 19
    for lap, official in OFFICIAL.items():
        assert laps[lap]["lap_time"] == pytest.approx(official, abs=1e-3), lap


def test_pit_laps_and_partial_segments_are_flagged(client):
    laps = _laps(client)
    assert laps[IN_LAP]["is_in_lap"] and not laps[IN_LAP]["is_out_lap"]
    assert laps[OUT_LAP]["is_out_lap"] and not laps[OUT_LAP]["is_in_lap"]
    assert not any(laps[n]["is_in_lap"] or laps[n]["is_out_lap"]
                   for n in laps if n not in (IN_LAP, OUT_LAP))
    # Lap 0 is the grid; the last segment never crossed the line.
    assert laps[0]["is_valid"] is False
    assert laps[max(laps)]["is_valid"] is False
    assert all(laps[n]["is_valid"] for n in range(1, max(laps)))


def test_coaching_findings_on_real_laps(client):
    r = client.get(
        "/api/v1/coaching/lap-findings",
        params={"session_id": client.session_id, "main_lap": 8, "ref_lap": 6},
    )
    assert r.status_code == 200, r.text
    f = r.json()
    assert 6900 < f["lap_length_m"] < 7100  # Spa GP is 7.004 km
    assert len(f["corners"]) >= 5
    la_source = f["corners"][0]
    assert la_source["distance"] < 600 and la_source["min_main"] < 80  # the hairpin
    assert f["main_time"] - f["ref_time"] == pytest.approx(2.818, abs=1e-2)
    # Every KPI is computable: this file logs steering, pedals and gear.
    for side in ("main", "ref"):
        assert all(v is not None for v in f["kpis"][side].values())
    # Lap-time spread is over clean laps, not the grid segment or the pit stop.
    assert f["chief"]["time_spread"] < 10


def test_session_track_names_spas_corners_in_lap_order(client):
    r = client.get(f"/api/v1/sessions/{client.session_id}/track")
    assert r.status_code == 200, r.text
    t = r.json()
    header = t["header"]
    assert header["config_name"] == "Grand Prix Pit"
    assert header["num_turns"] == 21 and header["pit_speed_limit_kph"] == 80.0
    assert header["sector_starts_pct"][0] == 0.0 and len(header["sector_starts_pct"]) == 5
    assert t["reference"]["key"] == "spa"
    names = [c["name"] for c in t["corners"]]
    # The circuit's real order, read off its own Lat/Lon trace.
    expected = ["La Source", "Eau Rouge", "Raidillon", "Kemmel", "Les Combes", "Bruxelles",
                "Double Gauche", "Fagnes", "Campus", "Blanchimont", "Chicane"]
    assert [n for n in names if n in expected] == expected


def test_layer1_corners_carry_the_circuits_names(client):
    r = client.get(
        "/api/v1/coaching/lap-findings",
        params={"session_id": client.session_id, "main_lap": 6, "ref_lap": 11},
    )
    corners = r.json()["corners"]
    assert corners[0]["name"] == "La Source"
    assert corners[-1]["name"] == "Chicane"  # the Bus Stop
    assert sum(1 for c in corners if c["name"]) >= len(corners) - 1


def test_replay_runs_the_real_race_through_the_live_path(client):
    seen_speeds: list[float] = []
    with client.websocket_connect("/ws/live") as ws:
        ws.send_json({"op": "subscribe", "channels": ["Speed"], "rate_hz": 60})
        r = client.post(
            "/api/v1/replay/start", json={"session_id": client.session_id, "speed": 0}
        )
        assert r.status_code == 200, r.text
        for _ in range(500):
            msg = ws.receive_json()
            if msg["type"] == "data" and msg["v"].get("Speed") is not None:
                seen_speeds.append(msg["v"]["Speed"])
                if len(seen_speeds) >= 3:
                    break
    assert seen_speeds  # /ws/live streams the replay like a live session

    deadline = time.time() + 300
    status = {}
    while time.time() < deadline:
        status = client.get("/api/v1/replay/status").json()
        if status["finished"]:
            break
        time.sleep(0.2)
    assert status["finished"] and status["error"] is None
    assert status["frames"] == status["total"] == 151_892

    state = client.get("/api/v1/racestate").json()
    caps = state["capabilities"]
    assert caps["fuel"] and caps["tyres"] and caps["pit"]
    # The .ibt does not record every car's track position, so there are no
    # standings: reported as missing rather than invented.
    assert caps["standings"] is False and "CarIdxLapDistPct" in caps["missing"]
    assert 3.5 < state["fuel"]["per_lap"] < 4.5  # litres per green lap
    assert state["player"]["best_lap_time"] == pytest.approx(OFFICIAL[6], abs=1e-3)

    events = client.get("/api/v1/racestate/events", params={"limit": 500}).json()["events"]
    by_key: dict[str, list[dict]] = {}
    for event in events:
        by_key.setdefault(event["key"].split(":")[0], []).append(event)
    assert [e["lap"] for e in by_key["pit_entry"]] == [IN_LAP]
    assert [e["lap"] for e in by_key["pit_exit"]] == [OUT_LAP]
    assert by_key.get("stint_lap_milestone")  # the strategist's wake-up fires
    laps = {e["payload"]["lap"]: e["payload"]["lap_time"] for e in by_key["lap_completed"]}
    assert laps[2] == pytest.approx(OFFICIAL[2], abs=0.05)


def _replayed(client) -> None:
    """The replay above has run; run it here when this test is selected on its own."""
    if client.get("/api/v1/replay/status").json().get("finished"):
        return
    r = client.post("/api/v1/replay/start", json={"session_id": client.session_id, "speed": 0})
    assert r.status_code == 200, r.text
    deadline = time.time() + 300
    while time.time() < deadline and not client.get("/api/v1/replay/status").json()["finished"]:
        time.sleep(0.2)


def test_live_corner_labels_match_the_review(client):
    """E1: the replayed race names places with the review's own corner labels."""
    from rtv.desktop.model.review import default_laps

    _replayed(client)
    track = client.get("/api/v1/racestate").json()["track"]
    assert track["provisional"] is False
    # Lap 1 (the start) has an extra apex at Raidillon and laps 3-4 ran under yellow, so the
    # first two clean laps that agree are 2 and 5.
    assert track["corner_map_lap"] == 5

    laps = client.get(f"/api/v1/sessions/{client.session_id}/laps").json()["laps"]
    picks = default_laps(laps)  # the laps the desktop review opens on
    f = client.get(
        "/api/v1/coaching/lap-findings",
        params={
            "session_id": client.session_id, "main_lap": picks["main"], "ref_lap": picks["ref"],
        },
    ).json()
    review = [(c["label"], c["name"]) for c in f["corners"]]
    live = [(c["label"], c["name"]) for c in track["corners"]]
    assert live == review
    assert live[0] == ("T1", "La Source") and live[-1] == ("T8", "Chicane")

    events = client.get("/api/v1/racestate/events", params={"limit": 500}).json()["events"]
    placed = [e for e in events if "place" in (e.get("payload") or {})]
    assert placed
    labels = {c["label"] for c in track["corners"]}
    for e in placed:
        place = e["payload"]["place"]
        if place["provisional"]:
            assert place["label"].startswith("C") and place["name"] is None
        elif place.get("off_map"):
            assert place["label"] not in labels
        else:
            assert place["label"] in labels
    recurring = [e for e in placed if e["key"].startswith("recurring_issue")]
    assert recurring and all(not e["payload"]["place"]["provisional"] for e in recurring)
    assert recurring[0]["payload"]["place"]["name"] == "Speaker's Corner"
    # The offs of laps 12 and 14 are just past Blanchimont, 450 m before the Chicane.
    away = {
        (e["lap"], e["payload"]["place"]["name"])
        for e in placed
        if e["key"].startswith("offtrack") and e["payload"]["place"].get("off_map")
    }
    assert away == {(12, "Blanchimont"), (14, "Blanchimont")}


def test_a_corner_keeps_its_label_on_every_lap_pair(client):
    """R3: Layer 1 labels corners from the session corner map, not per lap pair.

    Detected on its own, lap 8 misses Speaker's Corner and lap 1 has an extra dip at
    Raidillon, so a per-pair "T4" was Double Gauche on lap 8 and Bruxelles on lap 1. Every
    pair now uses one numbering, the one the live events use.
    """
    _replayed(client)
    track = client.get("/api/v1/racestate").json()["track"]
    live = {c["label"]: c["name"] for c in track["corners"]}
    laps = [
        r["lap"] for r in client.get(f"/api/v1/sessions/{client.session_id}/laps").json()["laps"]
        if r["is_valid"] and r["lap_time"]
    ]
    seen: dict[str, set] = {}
    where: dict[str, list[float]] = {}
    for main in laps:
        ref = 6 if main != 6 else 11
        f = client.get(
            "/api/v1/coaching/lap-findings",
            params={"session_id": client.session_id, "main_lap": main, "ref_lap": ref},
        ).json()
        assert f["corner_map_lap"] is not None
        labels = [c["label"] for c in f["corners"]]
        assert len(labels) == len(set(labels)), (main, labels)
        for c in f["corners"]:
            seen.setdefault(c["label"], set()).add(c["name"])
            where.setdefault(c["label"], []).append(c["distance"] / f["lap_length_m"])
        assert {p["label"] for p in f["chief"]["top3"]} <= set(labels)
    for label, name in live.items():
        assert seen[label] == {name}, (label, seen[label])
        assert max(where[label]) - min(where[label]) < 0.03, label
    # Off the map, numbered after it: lap 1's dip at Raidillon and the out-lap's pit exit.
    extra = set(seen) - set(live)
    assert extra == {"T9"} and seen["T9"] == {"Raidillon", None}
    f8 = client.get(
        "/api/v1/coaching/lap-findings",
        params={"session_id": client.session_id, "main_lap": 8, "ref_lap": 6},
    ).json()
    assert [c["label"] for c in f8["corners"]] == ["T1", "T2", "T3", "T5", "T6", "T7", "T8"]
    assert any("T4 (Speaker's Corner)" in n and "lap 8" in n for n in f8["notes"])


def _journal_run(client) -> dict:
    """The replay's journal run (replaying the race first if no test has yet)."""
    _replayed(client)
    services = client.app.state.services
    deadline = time.time() + 30
    while time.time() < deadline and services.recorder.active:
        time.sleep(0.05)  # the run closes on the replay thread's lifecycle callback
    assert services.on_session_end.wait(timeout=60)
    return client.get(f"/api/v1/sessions/{client.session_id}/pitwall-runs").json()["runs"][-1]


def test_the_real_race_is_one_segment_that_arms_and_ends_itself(client):
    """Stage 07 on real telemetry: SessionNum 3 is the race, green at the start."""
    run = _journal_run(client)
    assert run["session_num"] == 3 and run["session_type"] == "race"
    assert run["end_reason"] == "replay_finished" and run["complete"]
    records = client.get(
        f"/api/v1/sessions/{client.session_id}/pitwall-log",
        params={"run": run["run_id"], "kinds": "race_event"},
    ).json()["records"]
    events = [r["data"] for r in records]
    keys = [e["key"] for e in events]
    assert keys.count("session_start") == 1 and keys.count("session_end") == 1
    states = [
        e["payload"]["to"] for e in events if e["key"] == "session_state_change"
    ]
    assert states == ["get_in_car", "warmup", "parade_laps", "racing", "checkered"]
    # The engine is off while the driver gets in the car, and never stalls in this
    # race: no "engine stalled" call (both real races used to raise one).
    assert "car_health_warning" not in keys

    green = next(e for e in events if e["key"] == "session_green")
    first_lap = next(e for e in events if e["key"] == "lap_completed")
    # The start: SessionState goes racing at 98.7 % of the formation lap, so the
    # green is given at the line that starts lap 1 (iRacing's Lap is still 0).
    assert green["lap"] in (0, 1) and green["session_time"] == pytest.approx(79.42, abs=0.1)
    assert green["session_time"] < first_lap["session_time"]

    flag = next(e for e in events if e["key"] == "session_checkered")
    assert flag["payload"]["player_finished"] is True
    assert flag["lap"] == 18  # the player's crossing after the leader's flag
    assert flag["payload"]["checkered_at"] == pytest.approx(2490.27, abs=0.1)

    summary = client.get(
        f"/api/v1/sessions/{client.session_id}/summary", params={"run": run["run_id"]}
    ).json()
    assert summary["session_type"] == "race" and summary["run_id"] == run["run_id"]
    # One segment, so every lap row of the file is this run's.
    from rtv.racestate.summary import race_summary
    from rtv.store import journal

    services = client.app.state.services
    rows = services.repo.get_laps(client.session_id)
    path = journal.run_path(services.settings.journal_dir, client.session_id, run["run_id"])
    kept = journal.laps_for_run(rows, list(journal.iter_records(path)))
    assert len(rows) == len(kept) == 19
    assert summary["laps"] == race_summary(rows, None)["laps"]
    assert summary["best_time"] == pytest.approx(OFFICIAL[6], abs=1e-3)


@pytest.mark.parametrize(("main_lap", "ref_lap"), [(12, 6), (8, 6), (5, 3), (10, 6), (3, 6)])
def test_prose_check_accepts_the_findings_own_words(client, main_lap, ref_lap):
    """No false alarms on real data: a plan written in the findings' own words is fully grounded."""
    from evals.checks import cross_check

    f = client.get(
        "/api/v1/coaching/lap-findings",
        params={"session_id": client.session_id, "main_lap": main_lap, "ref_lap": ref_lap},
    ).json()
    priorities = [
        {"corner": p["label"], "why": p["why"], "gain_s": p["gain"]} for p in f["chief"]["top3"]
    ]
    advices = [
        {
            "corner": c["label"],
            "diagnosis": ". ".join(d["text"] for d in c["diags"]),
            "cues": [f"{d['text']} at {d['distance']:.0f} m" for d in c["diags"]],
            "est_gain_s": c["net_dt"],
        }
        for c in f["corners"]
        if c["label"] in {p["corner"] for p in priorities}
    ]
    result = {
        "clean": False,
        "plan": {"headline": f"{f['chief']['lost']:.2f} s available.", "one_lap_focus": "",
                 "priorities": priorities},
        "advices": advices,
    }
    score = cross_check(result, f)
    assert score["issues"] == []
    assert score["prose_claims"] > len(priorities)


def test_prose_check_catches_the_kimi_t8_brake_advice(client):
    """The orchestrator's real lap-12 plan moved the T7 brake point the wrong way.

    That plan was written when lap 12 had its own numbering (it misses Speaker's Corner, so
    the Bus Stop was its T7). On the session corner map the Bus Stop is T8 on every lap.
    """
    from evals.checks import cross_check

    f = client.get(
        "/api/v1/coaching/lap-findings",
        params={"session_id": client.session_id, "main_lap": IN_LAP, "ref_lap": 6},
    ).json()
    t8 = next(c for c in f["corners"] if c["label"] == "T8")
    plan = {
        "headline": "",
        "one_lap_focus": "T8: move your brake point from 6540 m to ~6570 m.",
        "priorities": [{"corner": "T8", "why": "", "gain_s": t8["net_dt"]}],
    }
    result = {"clean": False, "plan": plan, "advices": []}
    score = cross_check(result, f)
    assert score["claim_factuality"] < 1.0
    assert any("brake later at T8" in i and "6508 m" in i for i in score["prose_issues"])


def test_stage08_projection_and_plan_on_the_real_race(client):
    """Stage 08: degradation fits the real laps; traffic is ungrounded (no CarIdx in an .ibt)."""
    from rtv.racestate import projection as pj
    from rtv.racestate.models import EventType, RaceState

    _replayed(client)
    state = RaceState.model_validate(client.get("/api/v1/racestate").json())
    stint1 = state.model_copy(deep=True)
    stint1.player.stint = 1
    deg = pj.lap_time_degradation(stint1)
    assert deg.grounded and deg.stint == 1
    # Laps 3-4 ran under yellow, 12 is the in-lap; lap 1 (the start) is an outlier.
    assert deg.samples == len(deg.laps_used) >= 6
    assert not {3, 4, 12} & set(deg.laps_used) and 1 in deg.outlier_laps
    assert abs(deg.loss_per_lap_s) < 0.5 and 139.0 < deg.current_lap_time_s < 143.0

    traffic = pj.traffic_projection(state)
    assert not traffic.grounded and "gap basis" in traffic.reason

    # The plan: a baseline from lap 2, the stop moved to lap 12 (the lap the driver
    # pitted on), consumed at the stop, then no further stop.
    revised = [
        e for e in client.app.state.services.engine.bus.history()
        if e.event_type is EventType.PLAN_REVISED
    ]
    assert revised and revised[0].payload["old_version"] is None
    planned = [
        e.payload["changes"]["next_stop_lap"]["to"]
        for e in revised
        if "next_stop_lap" in e.payload["changes"]
    ]
    assert 12 in planned
    assert state.plan is not None and state.plan.stops_done == 1
    assert state.plan.stop_count is not None and state.plan.stop_count.value == 0


def test_findings_place_the_venue_names_on_the_real_lap(client):
    """Task A4: the names the prose check resolves against, from the real Spa trace."""
    from rtv.coaching.agent.prose import check_prose

    f = client.get(
        "/api/v1/coaching/lap-findings",
        params={"session_id": client.session_id, "main_lap": 8, "ref_lap": 6},
    ).json()
    assert f["venue"] == "spa"
    places = {p["name"]: p for p in f["places"]}
    t1 = f["corners"][0]
    assert t1["name"] == "La Source" and places["La Source"]["corner"] == t1["label"]
    assert places["Kemmel"]["kind"] == "straight" and places["Kemmel"]["corner"] is None
    named = [c for c in f["corners"] if c["name"]]
    right = [(f"advice[{c['label']}]", c["label"], f"{c['name']} again.") for c in named]
    assert check_prose(right, f).issues == []
    other = named[1]
    wrong = [(f"advice[{t1['label']}]", t1["label"], f"{other['name']} again.")]
    assert check_prose(wrong, f).kinds == ["name"]

def test_stage09_race_control_on_the_real_race(client):
    """Stage 09 part A: an unlimited race with no driver flag, and blue flags as a blind spot."""
    from rtv.pitwall.agents.race_control import RACE_CONTROL
    from rtv.pitwall.framework import AgentRuntime
    from rtv.racestate.models import EventType, RaceState

    _replayed(client)
    state = RaceState.model_validate(client.get("/api/v1/racestate").json())
    rc, caps = state.race_control, state.capabilities
    # WeekendOptions.IncidentLimit is "unlimited" in this race: no limit, said so.
    assert rc.incident_limit is None and rc.limit_source == "unlimited"
    assert caps.incidents and not caps.incident_limit
    assert rc.missing["incident_limit"] == [
        "WeekendInfo.WeekendOptions.IncidentLimit: unlimited"
    ]
    # No CarIdx arrays in an .ibt: blue-flag compliance is a stated blind spot.
    assert caps.blue_flag_compliance is False
    assert "CarIdxLapDistPct" in rc.missing["blue_flag_compliance"]
    assert caps.penalties and caps.track_limits

    history = client.app.state.services.engine.bus.history()
    incidents = [e for e in history if e.event_type is EventType.INCIDENT]
    # Every rise of the counter is one incident event, and they add up to the total.
    assert incidents and rc.incidents == state.player.incidents
    assert sum(e.payload["delta"] for e in incidents) == incidents[-1].payload["incidents"]
    assert incidents[-1].payload["incidents"] == rc.incidents
    assert all("incident_limit" not in e.payload for e in incidents)
    kinds = {e.event_type for e in history}
    assert EventType.INCIDENT_LIMIT not in kinds and EventType.BLUE_FLAG_IGNORED not in kinds
    # The recorded race: 4x in all, no driver flag ever shown, and two separate runs of
    # three offs inside three laps (template read-outs only).
    assert rc.incidents == 4
    assert EventType.PENALTY not in kinds
    assert sum(1 for e in history if e.event_type is EventType.TRACK_LIMITS) == 2
    # A clean, unlimited race: the race-control agent is never woken.
    runtime = AgentRuntime(RACE_CONTROL, provider=None)
    assert [e.key for e in history if runtime.match(e, state)] == []


def test_the_no_key_debrief_of_the_real_race_references_only_recorded_laps(client, monkeypatch):
    """Stage 09 part B on real telemetry: the agents-off replay, debriefed with no key."""
    import rtv.llm
    from rtv.debrief.service import DebriefService

    run = _journal_run(client)
    services = client.app.state.services
    monkeypatch.setattr(rtv.llm, "is_configured", lambda _s=None: False)
    service = DebriefService(services.settings, services.repo, services.coaching)
    doc = service.generate(client.session_id, run["run_id"])
    assert doc["analysis"]["available"] is False and doc["note"]
    assert {s["status"] for s in doc["sections"]} == {"unavailable"}
    recorded = set(doc["references"]["laps"])
    assert IN_LAP in recorded and OUT_LAP in recorded
    det = doc["deterministic"]
    named = {r["lap"] for r in det["laps"]} | {r["lap"] for r in det["time_lost"]}
    named |= {lap for r in det["recurring"] for lap in r["laps"]} | {
        r["worst_lap"] for r in det["recurring"]
    }
    named.discard(None)
    unfinished = {r["lap"] for r in det["laps"] if r["lap_time_s"] is None}
    assert named - unfinished <= recorded
    assert det["reference_lap"] in recorded
    assert det["result"]["best_time"] == pytest.approx(140.618, abs=0.01)
    # Spa's corners carry their names into the debrief, as in the review.
    assert "La Source" in doc["references"]["corners"].values()
    assert det["recurring"], "19 laps of Spa repeat some losses"
    # One numbering on every lap: the session corner map the live events use, so a label
    # in the debrief is the same corner on every lap (Layer-1 numbers each lap pair anew).
    track = client.get("/api/v1/racestate").json()["track"]
    session_map = {c["label"]: c["name"] for c in track["corners"]}
    for row in det["recurring"]:
        assert session_map.get(row["corner"]) == row["name"], row
    for lap in det["time_lost"]:
        for top in lap["top"]:
            assert session_map.get(top["corner"]) == top["name"], top


def test_the_race_sheet_of_the_real_race(client):
    sid = client.session_id
    sheet = client.get(f"/api/v1/sessions/{sid}/race-sheet").json()
    laps = {row["lap"]: row for row in sheet["laps"]}
    clean = [row for row in laps.values() if row["split"] and row["kind"] != "start"]
    assert len(clean) >= 12
    # The segments cover the lap once, and their times add up to iRacing's own lap time.
    segments = sheet["segments"]
    assert all(a["to"] == b["from"] for a, b in zip(segments, segments[1:], strict=False))
    for row in clean:
        assert sum(row["split"]) == pytest.approx(row["time_s"], abs=0.1)
    # Campus cost about two seconds on laps 2 and 8, against the usual lap there.
    campus = next(i for i, s in enumerate(segments) if s["name"] == "Campus")
    usual = sorted(row["split"][campus] for row in clean)[len(clean) // 4]
    assert laps[2]["split"][campus] - usual == pytest.approx(1.9, abs=0.4)
    assert laps[8]["split"][campus] - usual == pytest.approx(2.1, abs=0.4)
    assert laps[12]["kind"] == "in" and laps[13]["kind"] == "out"


def test_tyre_temperatures_are_dated_to_the_stop(client):
    """The carcass channels change once in this race, in the pit box: never steady, just old."""
    _replayed(client)
    tyres = client.get("/api/v1/racestate").json()["tyres"]
    assert tyres["temps_live"] is False
    assert tyres["temps_read_lap"] == OUT_LAP
    assert tyres["temps"]["LF"] == pytest.approx(82.3, abs=0.1)
    assert tyres["temp_trend"] == {} and tyres["pressure_trend"]
