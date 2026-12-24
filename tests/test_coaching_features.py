"""Deterministic coaching feature-extraction tests (offline, no iRacing / no LLM).

Builds two synthetic laps that differ on purpose — the 'main' lap is slower through
the single corner and brakes later — then asserts the ported coach.js heuristics
recover those facts. The synthetic catalog has no ``LatAccel``, so it also checks the
grip diagnostic degrades gracefully.
"""

from __future__ import annotations

import math
import time
from types import SimpleNamespace

import pytest

from rtv.coaching.models import ChiefSummary, CornerFinding, Diagnostic
from rtv.domain.models import Session, SessionKind
from rtv.ingest.frame import FrameBuffer
from rtv.ingest.normalize import LapTracker
from rtv.store.duck import Database
from rtv.store.repository import Repository
from rtv.store.writer import TelemetryWriter
from tests.helpers import synthetic_catalog

pytest.importorskip("pyarrow")
pytest.importorskip("duckdb")
pytest.importorskip("numpy")

from rtv.coaching.features import CoachingService  # noqa: E402

LAP_LEN = 5000.0
TICKS = 300
DDIST = LAP_LEN / TICKS  # metres per tick

V_HI = 70.0  # straight-line speed (m/s)
APEX = 0.75  # corner apex as a fraction of the lap
WIDTH = 0.03  # corner sharpness (Gaussian sigma in lap-fraction)

# (corner_min_speed m/s, brake_onset_pct): lap 1 is the slower 'main' lap that
# also brakes later; laps 2 & 3 are the quicker reference.
LAP_SPECS = [(17.0, 0.72), (20.0, 0.70), (20.0, 0.70)]


def _values(lap: int, i: int, vmin: float, brake_onset: float) -> dict:
    pct = i / TICKS
    # high-speed lap with one sharp braking zone + slow corner at APEX
    speed = V_HI - (V_HI - vmin) * math.exp(-(((pct - APEX) / WIDTH) ** 2))
    brake = 1.0 if brake_onset <= pct < 0.76 else 0.0
    throttle = 1.0 if (pct < brake_onset or pct > 0.80) else 0.0
    return {
        "SessionTime": 0.0,  # overwritten by caller with the integrated time
        "SessionTick": 0,
        "Lap": lap,
        "LapDist": pct * LAP_LEN,
        "LapDistPct": pct,
        "Speed": speed,
        "RPM": 6000.0,
        "Throttle": throttle,
        "Brake": brake,
        "Gear": 3,
        "Lat": 52.0 + 0.01 * math.sin(pct * 2 * math.pi),
        "Lon": -1.0 + 0.01 * math.cos(pct * 2 * math.pi),
        "OnPitRoad": False,
        "LapLastLapTime": 0.0,
        "SessionState": 4,
        "SessionFlags": 0x4,
        "TyrePressure": [165.0, 165.5, 164.0, 164.5],
        "CarIdxLapDistPct": [pct] + [0.0] * 63,
    }


@pytest.fixture()
def service(tmp_path):
    catalog = synthetic_catalog()  # note: no LatAccel channel
    db = Database(tmp_path / "telemetry.duckdb")
    parquet_dir = tmp_path / "parquet"
    writer = TelemetryWriter(db, parquet_dir)
    repo = Repository(db, parquet_dir)

    writer.begin_session(
        Session(session_id="coach-1", kind=SessionKind.IBT, car_id="ir18",
                track_id="spa", track_name="Spa", schema_hash=catalog.schema_hash,
                started_at=time.time()),
        catalog,
    )
    tracker = LapTracker("coach-1")
    buf = FrameBuffer(catalog)
    tick = 0
    t = 0.0  # session time, advanced by Δdist/speed so a slower lap takes longer
    for lap, (vmin, onset) in enumerate(LAP_SPECS, start=1):
        for i in range(TICKS):
            v = _values(lap, i, vmin, onset)
            v["SessionTime"] = t
            v["SessionTick"] = tick
            tracker.update(v, tick=tick, session_time=t)
            buf.append(v, tick=tick, session_time=t, lap=lap)
            t += DDIST / max(v["Speed"], 0.1)
            tick += 1
    tracker.finalize(tick=tick - 1, session_time=t)
    writer.write_telemetry("coach-1", buf.to_arrow())
    writer.write_laps("coach-1", tracker.laps)
    writer.end_session("coach-1", sample_count=tick, ended_at=time.time())
    yield CoachingService(repo)
    db.close()


def test_detects_the_single_corner_near_apex(service):
    f = service.lap_findings("coach-1", main_lap=1, ref_lap=2)
    assert len(f.corners) >= 1
    # The sinusoid's only minimum is at pct 0.75 -> ~3750 m on a 5 km lap.
    apex = min(f.corners, key=lambda c: abs(c.distance - 3750.0))
    assert abs(apex.distance - 3750.0) < 250.0


def test_slower_main_loses_time(service):
    f = service.lap_findings("coach-1", main_lap=1, ref_lap=2)
    assert f.chief.net_lap > 0  # main is slower overall
    assert f.chief.lost > 0
    assert f.chief.losing_n >= 1
    assert f.main_time is not None and f.ref_time is not None
    assert f.main_time > f.ref_time


def test_speed_diagnostic_fires_and_is_bad(service):
    f = service.lap_findings("coach-1", main_lap=1, ref_lap=2)
    apex = min(f.corners, key=lambda c: abs(c.distance - 3750.0))
    speed = [d for d in apex.diags if d.agent == "speed"]
    assert speed, "expected a min-speed diagnostic"
    assert speed[0].good is False  # main is slower through the corner
    assert apex.min_main < apex.min_ref


def test_brake_point_diagnostic_detects_later_braking(service):
    f = service.lap_findings("coach-1", main_lap=1, ref_lap=2)
    apex = min(f.corners, key=lambda c: abs(c.distance - 3750.0))
    brake = [d for d in apex.diags if d.agent == "brake" and not d.lockup]
    assert brake, "expected a brake-point diagnostic"
    assert "late" in brake[0].text  # main brakes ~60-120 m later than reference


def test_grip_skipped_without_lataccel(service):
    f = service.lap_findings("coach-1", main_lap=1, ref_lap=2)
    agents = {d.agent for c in f.corners for d in c.diags}
    assert "grip" not in agents
    assert any("LatAccel" in n for n in f.notes)


def test_a_pit_lap_is_named_in_the_notes(service, monkeypatch):
    """Spa replay: an in-lap's pit-entry braking was coached as a late brake point."""
    real = service._repo.get_laps

    def flagged(session_id):
        rows = [dict(r) for r in real(session_id)]
        for row in rows:
            row["is_in_lap"] = row["lap"] == 1
        return rows

    monkeypatch.setattr(service._repo, "get_laps", flagged)
    f = service.lap_findings("coach-1", main_lap=1, ref_lap=2)
    assert any("Lap 1 (main) is an in-lap" in n for n in f.notes)
    assert not any("Lap 2" in n for n in f.notes)


def test_identical_laps_are_clean(service):
    f = service.lap_findings("coach-1", main_lap=2, ref_lap=3)
    assert f.chief.losing_n == 0
    assert abs(f.chief.net_lap) < 0.05
    # corner still detected, but it carries no loss diagnostics
    assert f.corners


def test_sectors_sum_to_net_lap(service):
    f = service.lap_findings("coach-1", main_lap=1, ref_lap=2)
    assert [s.name for s in f.sectors] == ["S1", "S2", "S3"]
    total = sum(s.delta for s in f.sectors)
    assert abs(total - f.chief.net_lap) < 0.05


def test_apportioned_time_loss_does_not_exceed_corner_loss(service):
    f = service.lap_findings("coach-1", main_lap=1, ref_lap=2)
    for c in f.corners:
        apportioned = sum(d.time_loss for d in c.diags)
        assert apportioned <= max(0.0, c.net_dt) + 1e-6


def test_unknown_session_and_lap_raise(service):
    with pytest.raises(KeyError):
        service.lap_findings("nope", 1, 2)
    with pytest.raises(KeyError):
        service.lap_findings("coach-1", main_lap=99, ref_lap=2)


# ---------------------------------------------------------------- Coach-worksheet parity
def test_findings_carry_kpis_agent_stats_and_windows(tmp_path):
    """What the Coach worksheet used to compute in coach.js now comes from here."""
    from evals.synthetic_session import SYNTHETIC_SESSION_ID, seed_synthetic_session

    from rtv.coaching.models import AGENT_ROSTER
    from rtv.store.duck import Database
    from rtv.store.repository import Repository
    from rtv.store.writer import TelemetryWriter

    db = Database(tmp_path / "telemetry.duckdb")
    try:
        repo = Repository(db, tmp_path / "parquet")
        seed_synthetic_session(TelemetryWriter(db, tmp_path / "parquet"))
        laps = [lap["lap"] for lap in repo.get_laps(SYNTHETIC_SESSION_ID)]
        f = CoachingService(repo).lap_findings(SYNTHETIC_SESSION_ID, laps[4], laps[0]).to_dict()
    finally:
        db.close()

    assert set(f["kpis"]) == {"main", "ref"}
    for kpi in f["kpis"].values():
        assert 0 <= kpi["avg_throttle_pct"] <= 100
        assert 0 <= kpi["throttle_smoothness"] <= 100
        assert 0 <= kpi["coasting_pct"] <= 100
        assert 0 <= kpi["trail_brake_pct"] <= 100
        assert kpi["steer_corrections"] >= 0

    assert set(f["agent_stats"]) == set(AGENT_ROSTER)
    diag_count = sum(len(c["diags"]) for c in f["corners"])
    counted = sum(v["count"] for k, v in f["agent_stats"].items() if k not in ("txt", "sector"))
    assert counted == diag_count
    assert f["agent_stats"]["sector"]["count"] == 3

    for c in f["corners"]:
        assert c["entry_m"] <= c["distance"] <= c["exit_m"]
    assert f["sectors"][0]["start_m"] == 0
    assert f["sectors"][-1]["end_m"] == pytest.approx(f["lap_length_m"])


def test_kpis_are_none_when_a_channel_is_missing():
    import numpy as np

    from rtv.coaching.features import _lap_kpis

    thr = np.linspace(0, 1, 100)
    kpi = _lap_kpis({"throttle": {"main": thr}}, "main", 4000.0)
    assert kpi.avg_throttle_pct == pytest.approx(50.0)
    assert kpi.coasting_pct is None and kpi.trail_brake_pct is None
    assert kpi.steer_corrections is None


# --------------------------------------------------------------------------
# where the recent laps lose time (time_loss)
# --------------------------------------------------------------------------
def _pair(net, corners, elsewhere=0.0):
    """What ``_pair_loss`` returns for one lap: findings (as far as time_loss reads) and rest."""
    built = [
        CornerFinding(
            index=i, label=label, distance=100.0 * i, sector=1, type="Slow corner",
            min_main=80.0, min_ref=82.0, net_dt=dt, name=name, off_map=label == "T9",
            diags=[Diagnostic("brake", why, 0.0, 1.0, time_loss=max(dt, 0.0))] if why else [],
        )
        for i, (label, name, dt, why) in enumerate(corners)
    ]
    chief = ChiefSummary(lost=0.0, net_lap=net, losing_n=0, total=0, top3=[], time_spread=None)
    return SimpleNamespace(corners=built, chief=chief), elsewhere


class _Laps:
    def __init__(self, times, **flags):
        self.rows = [
            {"lap": n, "lap_time": t, "is_valid": True, "is_in_lap": False, "is_out_lap": False,
             **flags.get(f"lap{n}", {})}
            for n, t in times.items()
        ]

    def get_laps(self, session_id):
        return self.rows


def _losses(monkeypatch, repo, pairs, before_lap=None):
    service = CoachingService(repo)
    monkeypatch.setattr(service, "_pair_loss", lambda sid, lap, ref: pairs[lap])
    return service.time_loss("s", before_lap=before_lap)


def test_time_loss_is_the_corner_that_keeps_costing_not_the_one_mistake(monkeypatch):
    """Spa, laps 7-9 against 6: the 1.84 s at Campus was one mistake, Bruxelles is every lap."""
    repo = _Laps({1: 149.0, 6: 140.6, 7: 141.0, 8: 143.4, 9: 141.0})
    out = _losses(monkeypatch, repo, {
        7: _pair(0.34, [("T3", "Bruxelles", 0.25, "Brake point 9 m early"),
                        ("T7", "Campus", 0.08, None)], -0.06),
        8: _pair(2.82, [("T3", "Bruxelles", 0.34, "Brake point 42 m early"),
                        ("T7", "Campus", 1.84, "Min speed -44 km/h vs reference")], 0.75),
        9: _pair(0.38, [("T3", "Bruxelles", 0.14, "Brake point 7 m early"),
                        ("T7", "Campus", 0.09, None), ("T9", None, 0.9, None)], 0.20),
    })
    assert (out.ref_lap, out.laps) == (6, [7, 8, 9])
    assert [(c.name, c.loss_s) for c in out.corners] == [("Bruxelles", 0.25), ("Campus", 0.09)]
    # The reason comes from the lap the figure comes from, and off-map apexes are left out.
    assert (out.corners[0].reason, out.corners[0].reason_lap) == ("Brake point 9 m early", 7)
    assert out.corners[0].per_lap_s == [0.25, 0.34, 0.14]
    assert (out.net_s, out.elsewhere_s) == (0.38, 0.20)


def test_time_loss_on_two_laps_needs_the_corner_to_cost_on_both(monkeypatch):
    out = _losses(monkeypatch, _Laps({2: 144.0, 3: 141.7, 4: 142.2}), {
        2: _pair(2.2, [("T7", "Campus", 1.37, None), ("T6", "Fagnes", 0.18, None)]),
        4: _pair(0.5, [("T6", "Fagnes", 0.08, None)]),
    })
    assert [(c.name, c.loss_s) for c in out.corners] == [("Fagnes", 0.08), ("Campus", 0.0)]


def test_time_loss_compares_clean_pace_laps_only(monkeypatch):
    repo = _Laps(
        {1: 99.0, 2: 91.0, 3: 92.0, 4: 80.0, 5: 93.0, 6: 91.5, 7: 130.0},
        lap4={"is_valid": False}, lap5={"is_in_lap": True},
    )
    out = _losses(monkeypatch, repo, {n: _pair(0.5, []) for n in (3, 6)})
    assert (out.ref_lap, out.laps) == (2, [3, 6])  # lap 7 is far off pace: a caution or a spin


def test_time_loss_never_looks_at_laps_not_driven_yet(monkeypatch):
    """A replayed race is stored whole: on lap 6 it used to compare lap 10 with lap 9."""
    repo = _Laps({n: 95.0 - 0.1 * n for n in range(1, 12)})
    pairs = {n: _pair(0.5, []) for n in range(2, 12)}
    out = _losses(monkeypatch, repo, pairs, before_lap=6)
    assert (out.ref_lap, out.laps) == (5, [2, 3, 4])
    assert _losses(monkeypatch, repo, pairs, before_lap=3) is None


def test_time_loss_says_nothing_before_there_is_something_to_compare(monkeypatch):
    assert _losses(monkeypatch, _Laps({1: 99.0, 2: 91.0}), {}) is None
    behind_the_safety_car = _Laps({2: 91.0, 3: 130.0, 4: 131.0, 5: 132.0})
    out = _losses(monkeypatch, behind_the_safety_car, {})
    assert (out.laps, out.corners) == ([], [])


def test_a_pairs_losses_in_and_outside_the_corner_add_up_to_the_lap(service):
    findings, elsewhere = service._pair_loss("coach-1", 1, 2)
    [corner] = findings.corners
    assert corner.net_dt > 0 and elsewhere > 0
    assert corner.net_dt + elsewhere == pytest.approx(findings.chief.net_lap, abs=0.01)


def test_time_loss_on_stored_laps_is_cached(tmp_path):
    from evals.synthetic_session import SYNTHETIC_SESSION_ID, seed_synthetic_session

    db = Database(tmp_path / "telemetry.duckdb")
    try:
        seed_synthetic_session(TelemetryWriter(db, tmp_path / "parquet"))
        service = CoachingService(Repository(db, tmp_path / "parquet"))
        out = service.time_loss(SYNTHETIC_SESSION_ID)
        assert out is not None and len(out.laps) == 3 and out.corners[0].loss_s > 0
        service.lap_findings = None  # a second question reads the cache
        assert service.time_loss(SYNTHETIC_SESSION_ID) == out
    finally:
        db.close()
