"""The race sheet: the per-track cut of the lap, the split of a lap time, and the endpoint."""

from __future__ import annotations

import json
from types import SimpleNamespace

import numpy as np
import pytest

from rtv.coaching.race_sheet import (
    RaceSheetService,
    lap_kinds,
    race_rows,
    segments,
    split_times,
    yellow_laps,
)

GRID = 1000
LAP_M = 5000.0


def _speed(*slow: tuple[float, float]) -> np.ndarray:
    """A lap at 60 m/s that brakes over 100 m into each apex and takes 100 m to recover."""
    x = np.arange(GRID) / GRID
    out = np.full(GRID, 60.0)
    for apex, low in slow:
        out = np.minimum(out, low + (60.0 - low) * np.abs(x - apex) * LAP_M / 100)
    return out


def _corner(label: str, at: float, name: str | None = None) -> dict:
    return {"label": label, "name": name, "lap_dist_pct": at}


def _ends(segs: list[dict]) -> dict[str, tuple[float, float]]:
    return {s["id"]: (s["from"], s["to"]) for s in segs}


def test_a_corner_runs_from_its_braking_point_to_the_next_one():
    segs = segments(
        [_corner("T1", 0.1, "First"), _corner("T2", 0.2), _corner("T3", 0.9)],
        _speed((0.1, 20.0), (0.2, 30.0), (0.9, 20.0)),
        LAP_M,
    )
    assert [s["id"] for s in segs] == ["T1", "T2", "to-T3", "T3"]
    ends = _ends(segs)
    # T2 starts where the car lifts for it, 100 m (0.02 of the lap) before its apex.
    assert ends["T1"] == (0.0, pytest.approx(0.18, abs=0.002))
    # The way to T3 is long: T2 keeps 600 m after its apex, the rest is its own stretch.
    assert ends["T2"][1] == pytest.approx(0.2 + 600 / LAP_M, abs=1e-4)
    assert ends["to-T3"][1] == pytest.approx(0.88, abs=0.002)
    assert segs[0] == {"id": "T1", "kind": "corner", "label": "T1", "name": "First",
                       "near": None, "from": 0.0, "to": segs[1]["from"]}
    assert segs[2]["kind"] == "run"


def test_segments_cover_the_lap_once_whatever_the_corners():
    rng = np.random.default_rng(7)
    for _ in range(30):
        at = np.sort(rng.uniform(0.01, 0.99, rng.integers(1, 12)))
        corners = [_corner(f"T{i}", float(a)) for i, a in enumerate(at, 1)]
        segs = segments(corners, _speed(*[(a, 25.0) for a in at]), LAP_M)
        assert segs[0]["from"] == 0.0 and segs[-1]["to"] == 1.0
        for a, b in zip(segs, segs[1:], strict=False):
            assert a["to"] == b["from"] and a["to"] > a["from"]
        assert len({s["id"] for s in segs}) == len(segs)


def test_the_run_to_the_line_and_to_a_late_first_corner():
    segs = segments([_corner("T1", 0.5)], _speed((0.5, 20.0)), LAP_M)
    assert [s["id"] for s in segs] == ["to-T1", "T1", "to-line"]
    assert segs[2]["label"] is None and segs[2]["name"] is None


def test_no_corners_no_segments():
    assert segments([], _speed(), LAP_M) == []
    assert segments([_corner("T1", 0.5)], _speed(), 0.0) == []


def test_a_split_adds_up_to_the_lap_time():
    times: list[float | None] = [500.0 + 90.0 * (i + 0.5) / GRID for i in range(GRID)]
    split = split_times(times, [0.0, 0.25, 0.75, 1.0], 500.0, 90.0)
    assert split == pytest.approx([22.5, 45.0, 22.5], abs=0.002)
    times[10:20] = [None] * 10  # a short gap is bridged
    assert sum(split_times(times, [0.0, 0.25, 1.0], 500.0, 90.0)) == pytest.approx(90.0)
    times[100:200] = [None] * 100  # a long one is not guessed at
    assert split_times(times, [0.0, 1.0], 500.0, 90.0) is None
    assert split_times([None] * GRID, [0.0, 1.0], 500.0, 90.0) is None


def _lap(n: int, time_s: float | None, **flags) -> dict:
    return {"lap": n, "lap_time": time_s, "is_valid": True, "is_in_lap": False,
            "is_out_lap": False, "start_session_time": 100.0 * n, **flags}


def test_only_laps_that_can_be_compared_are_clean():
    laps = [
        _lap(1, 100.0), _lap(2, 90.0), _lap(3, 95.0, is_in_lap=True),
        _lap(4, 110.0, is_out_lap=True), _lap(5, 140.0), _lap(6, 91.0), _lap(7, 105.0),
        _lap(8, 30.0, is_valid=False),
    ]
    # Lap 5 was slow under a yellow; lap 6 saw one too but was not slowed by it; lap 7 was a
    # spin, which is the driver's own time to win back.
    assert lap_kinds(laps, {5, 6}) == {
        1: "start", 2: "clean", 3: "in", 4: "out", 5: "caution", 6: "clean", 7: "clean",
        8: "partial",
    }


def _state(lap: int, **groups) -> dict:
    player = {"lap": lap, "position": 4, "incidents": 0, "lap_dist_pct": 0.5}
    return {"kind": "state", "session_time": 100.0 * lap + 1,
            "data": {"player": player, **groups}}


def _plan(stops: int, stop_lap: int | None) -> dict:
    return {"stop_count": {"value": stops}, "next_stop_lap": {"value": stop_lap},
            "fuel_to_add_l": {"value": 20.0}}


def test_the_race_per_lap_comes_from_the_last_snapshot_of_each_lap():
    fuel = {"laps_remaining": 5.0, "laps_to_finish": 8.5, "pit_window_earliest_lap": 2,
            "pit_window_latest_lap": 6}
    rows = race_rows([
        {"kind": "race_event", "data": {}},
        _state(0),
        _state(2, fuel={**fuel, "laps_remaining": 5.9}, plan=_plan(1, 5)),
        _state(2, fuel=fuel, plan=_plan(1, 4)),
        _state(3, fuel=fuel, plan=_plan(0, None)),
        _state(4, lifecycle={"player_finished": True}),
    ])
    assert [r["lap"] for r in rows] == [2, 3, 4]
    assert rows[0]["fuel_laps"] == 5.0 and rows[0]["stop_lap"] == 4
    assert rows[0]["window"] == [2, 6] and rows[0]["laps_total"] == 10
    # No stop left to make: the engine still computes a window, but there is nothing to show.
    assert rows[1]["window"] is None and rows[1]["fuel_to_add_l"] is None
    assert rows[2]["finished"] and rows[2]["laps_total"] is None


def test_yellow_and_red_laps():
    records = [_state(2, flags={"phase": "green"}), _state(3, flags={"phase": "yellow"}),
               _state(4, flags={"phase": "red"}), {"kind": "radio", "data": {}}]
    assert yellow_laps(records) == {3, 4}


class _Repo:
    """Three laps of an even lap; lap 3 loses a second in the corner at half distance."""

    def __init__(self) -> None:
        self.asked: list[list[int]] = []
        self.laps = [_lap(1, 100.0), _lap(2, 90.0), _lap(3, 91.0)]
        self.have = {1, 2, 3}

    def get_session(self, sid):
        return {"track_name": "Test track"} if sid == "s" else None

    def get_session_info(self, _sid):
        return {"DriverInfo": {"DriverCarIdx": 1, "Drivers": [
            {"CarIdx": 0, "CarScreenName": "Pace car"}, {"CarIdx": 1, "CarScreenName": "GT3"}]}}

    def get_laps(self, _sid):
        return self.laps

    def valid_columns(self, _sid):
        return {"SessionTime", "Speed", "LapDist"}

    def compare(self, _sid, name, laps, *, grid):
        x = (np.arange(grid) + 0.5) / grid
        out = {}
        for lap in laps:
            if lap not in self.have:
                continue
            if name == "Speed":
                out[str(lap)] = list(np.interp(x, [0, 0.45, 0.5, 0.55, 1], [60, 60, 20, 60, 60]))
            elif name == "LapDist":
                out[str(lap)] = list(x * 2000)
            else:
                lost = np.clip((x - 0.45) / 0.1, 0, 1) if lap == 3 else 0.0
                out[str(lap)] = list(100.0 * lap + 90.0 * x + lost)
        if name == "SessionTime":
            self.asked.append(laps)
        return {"laps": out}


def _service(repo: _Repo) -> RaceSheetService:
    corners = {"lap": 2, "agreed": True, "corners": [_corner("T1", 0.2), _corner("T2", 0.5)]}
    return RaceSheetService(repo, SimpleNamespace(corner_map=lambda _sid: corners))


def test_the_sheet_says_where_a_slow_lap_lost_its_time():
    repo = _Repo()
    service = _service(repo)
    sheet = service.sheet("s")
    assert sheet["track"] == "Test track" and sheet["car"] == "GT3" and sheet["race"] == []
    laps = {r["lap"]: r for r in sheet["laps"]}
    assert laps[1]["kind"] == "start" and laps[1]["split"] is None
    lost = {
        s["id"]: b - a
        for s, a, b in zip(sheet["segments"], laps[2]["split"], laps[3]["split"], strict=True)
    }
    assert lost == {"T1": pytest.approx(0.0, abs=0.02), "T2": pytest.approx(1.0, abs=0.02)}
    for n in (2, 3):
        assert sum(laps[n]["split"]) == pytest.approx(laps[n]["time_s"], abs=0.002)


def test_finished_laps_are_timed_once_and_a_late_one_is_tried_again():
    repo = _Repo()
    repo.have = {1, 2}  # lap 3 is in the lap table, its telemetry not yet on disk
    service = _service(repo)
    assert service.sheet("s")["laps"][2]["split"] is None
    repo.have = {1, 2, 3}
    assert service.sheet("s")["laps"][2]["split"] is not None
    service.sheet("s")
    assert repo.asked == [[2, 3], [3]]


def test_a_run_covers_only_its_own_laps(tmp_path):
    path = tmp_path / "run.jsonl"
    # Laps 1 and 2 of three: a replay stopped early.
    path.write_text("".join(json.dumps(_state(n)) + "\n" for n in (1, 2)), "utf-8")
    sheet = _service(_Repo()).sheet("s", path, "run")
    assert sheet["run_id"] == "run"
    assert [r["lap"] for r in sheet["race"]] == [1, 2]
    assert [r["lap"] for r in sheet["laps"]] == [1, 2]


def test_an_unknown_session_is_refused():
    with pytest.raises(KeyError):
        _service(_Repo()).sheet("nope")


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
            services = client.app.state.services
            url = "/api/v1/sessions/s/race-sheet"
            assert client.get(url).status_code == 404  # no such session
            services.race_sheet = _service(_Repo())
            body = client.get(url).json()  # laps but no journal: still a sheet
            assert body["run_id"] is None and len(body["laps"]) == 3
            assert client.get(url, params={"run": "nope"}).status_code == 404
    finally:
        get_settings.cache_clear()
