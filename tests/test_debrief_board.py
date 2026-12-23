"""The Debrief board (``rtv.debrief.board``): three things to work on, by fixed rules.

Pure: each case is a hand-built slice of the debrief inputs, so every rule is pinned
without a store. The endpoint is covered in ``tests/test_debrief.py``.
"""

from __future__ import annotations

from rtv.debrief.board import board, driver_reason, offs_by_corner


def _laps():
    rows = []
    for n, t in enumerate([149.2, 143.9, 141.7, 140.6, 141.0, 146.2, 163.9, 140.9, 141.0], 1):
        rows.append(
            {
                "lap": n,
                "lap_time_s": t,
                "clean": n not in (6, 7),
                "in_lap": n == 6,
                "out_lap": n == 7,
                "to_best_s": None if n in (6, 7) else round(t - 140.6, 3),
            }
        )
    rows.append(
        {
            "lap": 10,
            "lap_time_s": None,
            "clean": False,
            "in_lap": False,
            "out_lap": False,
            "to_best_s": None,
        }
    )
    return rows


def _event(etype, lap, corner="T4", name="Speaker's Corner", provisional=False):
    return {"type": etype, "lap": lap, "corner": corner, "name": name, "provisional": provisional}


RECURRING = [
    {
        "corner": "T7",
        "name": "Campus",
        "laps_losing": 6,
        "laps": [1, 2, 3, 5, 8, 9],
        "total_loss_s": 2.4,
        "mean_loss_s": 0.4,
        "worst_lap": 2,
        "worst_loss_s": 1.1,
        "top_reason": "Full throttle 28 m later than ref",
    },
    {
        "corner": "T4",
        "name": "Speaker's Corner",
        "laps_losing": 3,
        "laps": [1, 3, 5],
        "total_loss_s": 2.9,
        "mean_loss_s": 0.97,
        "worst_lap": 3,
        "worst_loss_s": 1.4,
        "top_reason": "Min speed -8 km/h vs reference",
    },
    {
        "corner": "T1",
        "name": "La Source",
        "laps_losing": 1,
        "laps": [1],
        "total_loss_s": 9.0,
        "mean_loss_s": 9.0,
        "worst_lap": 1,
        "worst_loss_s": 9.0,
        "top_reason": "Brake point 46 m early",
    },
]


def _inputs(events=None, recurring=None, stints=None):
    det = {
        "result": {
            "start_position": 10,
            "finish_position": 5,
            "laps": 9,
            "clean_laps": 7,
            "best_lap": 4,
            "best_time": 140.6,
            "median_time": 141.0,
            "pit_stops": 1,
            "incidents": 2,
        },
        "laps": _laps(),
        "stints": stints
        if stints is not None
        else [
            {
                "stint": 1,
                "from_lap": 1,
                "to_lap": 6,
                "clean_laps": 5,
                "median_time": 141.75,
                "stdev_time": 2.5,
            },
            {
                "stint": 2,
                "from_lap": 7,
                "to_lap": 9,
                "clean_laps": 2,
                "median_time": 140.95,
                "stdev_time": 1.1,
            },
        ],
        "fuel": {"added_l": 20.99},
        "notes": [],
    }
    inputs = {
        "run": {"session_type": "race"},
        "events": events
        if events is not None
        else [
            _event("offtrack", 3),
            _event("offtrack", 5),
            _event("incident", 5),
            _event("offtrack", 8, "T7", "Campus"),
            _event("offtrack", 2, "C19", None, True),
            {"type": "track_limits", "lap": 5},
        ],
        "findings": {
            "reference_lap": 4,
            "laps": [{"lap": n, "net_lap_s": 0.5 if n != 2 else 3.3} for n in (1, 2, 3, 5, 8, 9)],
            "recurring": RECURRING if recurring is None else recurring,
        },
        "corner_names": {"T4": "Speaker's Corner", "T7": "Campus"},
    }
    return inputs, det


def test_offs_count_only_settled_corners_of_the_map():
    rows = offs_by_corner(_inputs()[0]["events"])
    assert [(r["corner"], r["offs"], r["incidents"]) for r in rows] == [
        ("T4", 2, 1),
        ("T7", 1, 0),
    ]
    assert rows[0]["off_laps"] == [3, 5] and rows[0]["incident_laps"] == [5]


def test_the_three_things_come_from_offs_then_time_loss_then_a_steadier_stint():
    b = board(*_inputs())
    first, second, third = b["focus"]
    assert first["kind"] == "most_repeated" and first["corner"] == "T4"
    assert first["meta"] == "2 offs · 1 incident"
    assert first["body"].startswith("You went off here twice (laps 3 and 5).")
    assert "min speed -8 km/h vs your best lap" in first["body"]
    assert first["lap"] == 3  # the comparison's worst lap at that corner
    # T4 is taken and T1 lost time on a single lap only: Campus is the biggest loss.
    assert second["kind"] == "time_loss" and second["corner"] == "T7"
    # A name alone: the T label is RTV's own count, not the official turn number.
    assert second["title"] == "Campus" and second["corner"] == "T7"
    assert "on 6 of 6 laps" in second["body"]
    assert "full throttle 28 m later than on your best lap" in second["body"]
    assert "You also went off here once." in second["body"]
    assert second["lap"] == 2
    assert third["title"] == "Stint 2 was twice as steady"
    assert third["meta"] == "after the stop"
    assert "from 2.5 s in stint 1 to 1.1 s in stint 2" in third["body"]
    assert "0.8 s quicker (2:20.950 vs 2:21.750)" in third["body"]
    assert b["compare_lap"] == 2 and b["reference_lap"] == 4
    assert b["session_type"] == "race"


def test_header_and_bars():
    b = board(*_inputs())
    res = b["result"]
    assert (res["offs"], res["incidents"]) == (4, 2)  # a provisional off still counts
    assert res["stop"] == {"count": 1, "laps": [6], "fuel_added_l": 21.0}
    bars = b["laps"]
    assert [bar["lap"] for bar in bars] == list(range(1, 10))  # the untimed lap 10 is no bar
    assert [bar["tag"] for bar in bars][:7] == ["start", None, None, "best", None, "in", "out"]
    assert bars[6]["delta_s"] == 23.3 and bars[6]["to_best_s"] is None
    assert bars[4]["offs"] == 1 and bars[4]["incidents"] == 1


def test_without_offs_the_two_biggest_losses_lead():
    b = board(*_inputs(events=[]))
    assert [f["corner"] for f in b["focus"][:2]] == ["T4", "T7"]
    assert all(f["kind"] == "time_loss" for f in b["focus"][:2])


def test_no_better_stint_falls_back_to_laps_close_to_the_best():
    flat = [
        {
            "stint": 1,
            "from_lap": 1,
            "to_lap": 9,
            "clean_laps": 7,
            "median_time": 141.0,
            "stdev_time": 1.0,
        },
    ]
    third = board(*_inputs(stints=flat))["focus"][2]
    assert third["title"] == "Your best lap: 2:20.600"
    assert third["body"] == "4 of your 7 clean laps were within 0.5 s of it."


def test_nothing_to_say_is_an_empty_list_not_an_invention():
    inputs, det = _inputs(events=[], recurring=[], stints=[])
    det["laps"] = []
    b = board(inputs, det)
    assert b["focus"] == [] and b["laps"] == []


def test_driver_reason_reads_ref_as_your_best_lap():
    assert driver_reason("Brake point 9 m early") == "brake point 9 m early"
    assert driver_reason("Min speed -3 km/h vs reference") == "min speed -3 km/h vs your best lap"
    assert driver_reason(None) is None
