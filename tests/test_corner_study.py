"""One corner on one lap: what the study says cost the time, and the endpoint."""

from __future__ import annotations

from types import SimpleNamespace

import numpy as np
import pytest

from rtv.coaching.corner_study import GRID, CornerStudyService, brake_zones, title

LAP_M = 3000.0
APEX = 1500.0
BEST, TWICE, EARLY, WAY_OUT, PIT, SAME = 2, 3, 4, 5, 6, 7


def _ramp(x: np.ndarray, *points: tuple[float, float]) -> np.ndarray:
    """A trace through ``(metres from the apex, value)`` points."""
    return np.interp(x - APEX, [p[0] for p in points], [p[1] for p in points])


class _Repo:
    """Laps through one corner at half distance, each with its own mistake."""

    def __init__(self) -> None:
        x = (np.arange(GRID) + 0.5) / GRID * LAP_M
        far = LAP_M
        speed = {
            BEST: _ramp(x, (-far, 60), (-100, 60), (0, 30), (150, 60), (far, 60)),
            TWICE: _ramp(x, (-far, 60), (-100, 60), (0, 30), (32, 30), (70, 18), (300, 60),
                         (far, 60)),
            EARLY: _ramp(x, (-far, 60), (-140, 60), (0, 30), (150, 60), (far, 60)),
            WAY_OUT: _ramp(x, (-far, 60), (-100, 60), (0, 30), (350, 60), (far, 60)),
        }
        speed[PIT] = speed[SAME] = speed[BEST] * 0.9999
        press = {
            n: _ramp(x, (-far, 0), (-101, 0), (-99, 0.8), (-20, 0.3), (0, 0), (far, 0))
            for n in speed
        }
        press[EARLY] = _ramp(x, (-far, 0), (-141, 0), (-139, 0.8), (-20, 0.3), (0, 0), (far, 0))
        press[TWICE] = np.maximum(
            press[BEST], _ramp(x, (-far, 0), (25, 0), (30, 0.6), (65, 0.6), (70, 0), (far, 0))
        )
        gas = {n: _ramp(x, (-far, 1), (-105, 1), (-100, 0), (10, 0), (60, 1), (far, 1))
               for n in speed}
        self.traces = {
            "LapDist": {n: x for n in speed},
            "Speed": speed,
            "Brake": press,
            "Throttle": gas,
            "SessionTime": {
                n: 100.0 * n + np.cumsum(LAP_M / GRID / v) for n, v in speed.items()
            },
        }
        self.gps = True

    def valid_columns(self, _sid):
        return set(self.traces)

    def compare(self, _sid, name, laps, *, grid):
        assert grid == GRID
        found = self.traces[name]
        return {"laps": {str(n): list(found[n]) for n in laps if n in found}}

    def get_trackmap(self, _sid, *, lap, max_points):
        assert lap == BEST and max_points >= 100
        if not self.gps:
            return {"points": []}
        return {"points": [
            {"lat": 50.0, "lon": 5.0, "lap_dist_pct": 0.0},
            {"lat": 50.01, "lon": 5.0, "lap_dist_pct": 0.5},
            {"lat": None, "lon": 5.0, "lap_dist_pct": 0.6},
            {"lat": 50.0, "lon": 5.01, "lap_dist_pct": 0.9},
        ]}


SEGMENTS = [
    {"id": "to-T1", "kind": "run", "label": "T1", "name": "Hairpin", "near": None,
     "from": 0.0, "to": 0.45},
    {"id": "T1", "kind": "corner", "label": "T1", "name": "Hairpin", "near": None,
     "from": 0.45, "to": 0.7},
    {"id": "to-line", "kind": "run", "label": None, "name": None, "near": None,
     "from": 0.7, "to": 1.0},
]


def _service(repo: _Repo | None = None, diags: list | None = None) -> CornerStudyService:
    repo = repo or _Repo()

    def split(lap: int) -> list[float]:
        t = repo.traces["SessionTime"][lap] - 100.0 * lap
        at = [0.0, *(float(t[int(s["to"] * GRID) - 1]) for s in SEGMENTS)]
        return [b - a for a, b in zip(at, at[1:], strict=False)]

    laps = [{"lap": n, "kind": "in" if n == PIT else "clean", "time_s": sum(split(n)),
             "split": None if n == PIT else split(n)} for n in repo.traces["Speed"]]
    corner = SimpleNamespace(label="T1", off_map=False, diags=diags or [])

    def sheet(sid, _path=None, _run=None):
        if sid != "s":
            raise KeyError(sid)
        return {"segments": SEGMENTS, "laps": laps}

    coaching = SimpleNamespace(
        corner_map=lambda _sid: {"corners": [{"label": "T1", "lap_dist_pct": 0.5}]},
        lap_findings=lambda *_a: SimpleNamespace(corners=[corner]),
    )
    return CornerStudyService(repo, coaching, SimpleNamespace(sheet=sheet))


def test_a_second_brake_is_named_marked_and_answered():
    study = _service().study("s", "T1", TWICE)
    assert study["cause"] == "braked_twice" and study["best_lap"] == BEST
    assert study["headline"] == "Hairpin: you braked twice"
    assert study["what"].startswith(
        "On lap 3 you were on pace, then braked again and dropped to 65 km/h. It cost "
    )
    assert study["next"] == (
        "Brake once, about 100 metres before the slowest point. Then stay off the brake."
    )
    marks = {m["text"]: m for m in study["marks"]}
    assert set(marks) == {"109 km/h on lap 2", "65 km/h after braking again", "Second brake"}
    assert marks["Second brake"]["x_m"] == pytest.approx(26, abs=5)


def test_without_a_lap_the_most_expensive_one_is_opened():
    study = _service().study("s", "T1")
    assert study["lap"] == TWICE
    assert study["lost_s"] == max(r["lost_s"] for r in study["laps"] if r["lost_s"] is not None)


def test_the_brake_point_is_said_in_metres_when_layer_one_blames_it():
    early = SimpleNamespace(agent="brake", good=False, variance=False, lockup=False, time_loss=0.2)
    study = _service(diags=[early]).study("s", "T1", EARLY)
    assert study["cause"] == "braked_early"
    assert study["what"].startswith("On lap 4 you braked 40 metres earlier than on lap 2")
    assert study["next"] == "Brake about 100 metres before the slowest point."


def test_with_no_single_mistake_it_says_where_the_time_went():
    study = _service().study("s", "T1", WAY_OUT)
    assert study["cause"] == "way_out" and "Most of the time went after it." in study["what"]
    # What to do is about that side too, not about the speed at the slowest point.
    assert study["next"].startswith("Do it like lap 2: be at full throttle about ")


def test_laps_with_nothing_to_explain_say_so():
    service = _service()
    assert service.study("s", "T1", BEST)["cause"] == "best"
    assert service.study("s", "T1", SAME)["headline"] == "Hairpin: no time lost"
    pit = service.study("s", "T1", PIT)
    assert pit["cause"] == "not_compared" and pit["lost_s"] is None
    assert pit["what"].endswith("The lap ended in the pits, so its time is not compared.")


def test_the_traces_the_clock_and_the_map_share_the_axis():
    repo = _Repo()
    service = _service(repo)
    study = service.study("s", "T1", TWICE)
    n = len(study["x_m"])
    assert n == len(study["lap_pct"]) == len(study["clock"])
    for trace in study["traces"].values():
        assert {k: len(v) for k, v in trace.items()} == {"speed": n, "brake": n, "throttle": n}
    assert study["x_m"][0] < 0 < study["x_m"][-1] and study["zero"] == "slowest point"
    # North is up, the point without a fix is left out, one scale for both axes.
    assert [p[2] for p in study["map"]] == [0.0, 0.5, 0.9]
    assert study["map"][0][:2] == [0.0, 1.0] and study["map"][1][:2] == [0.0, 0.0]
    repo.gps = False
    assert service.study("s", "T1", TWICE)["map"] == []


def test_a_run_between_corners_has_a_study_too():
    study = _service().study("s", "to-line", WAY_OUT)
    assert study["name"] == "Run to the line" and study["zero"] == "start of the run"
    assert study["marks"] == []


def test_a_brake_zone_ends_when_the_pedal_is_let_go():
    dist = np.arange(8.0)
    zones = brake_zones(np.array([0, 0.2, 0.05, 0.4, 0, 0, 0.1, 0]), dist)
    assert zones == [{"from": 1.0, "to": 3.0, "peak": 0.4}, {"from": 6.0, "to": 6.0, "peak": 0.1}]


def test_an_unnamed_corner_is_called_like_its_row():
    seg = {"kind": "corner", "label": "T4", "name": None, "near": "after Honda corner"}
    assert title(seg) == "After Honda corner"
    assert title({**seg, "kind": "run"}) == "Run to the corner after Honda corner"
    assert title({**seg, "near": None}) == "T4"


def test_what_is_not_there_is_refused():
    service = _service()
    for args in (("nope", "T1"), ("s", "T9"), ("s", "T1", 40)):
        with pytest.raises(KeyError):
            service.study(*args)


def test_the_endpoint(tmp_path, monkeypatch):
    pytest.importorskip("duckdb")
    monkeypatch.setenv("RTV_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("RTV_AUTOSTART_LIVE", "false")
    from fastapi.testclient import TestClient

    from rtv.config import get_settings
    from rtv.main import create_app

    get_settings.cache_clear()
    try:
        with TestClient(create_app()) as client:
            url = "/api/v1/sessions/s/corner-study"
            assert client.get(url).status_code == 422  # which corner?
            assert client.get(url, params={"segment": "T1"}).status_code == 404
            client.app.state.services.corner_study = _service()
            body = client.get(url, params={"segment": "T1", "lap": TWICE}).json()
            assert body["cause"] == "braked_twice" and body["run_id"] is None
            assert client.get(url, params={"segment": "T9"}).status_code == 404
            assert client.get(url, params={"segment": "T1", "run": "no"}).status_code == 404
    finally:
        get_settings.cache_clear()
