"""What a corner is called in front of a driver (rtv.tracks.naming)."""

from __future__ import annotations

from types import SimpleNamespace

import numpy as np

from rtv.debrief.board import offs_by_corner
from rtv.debrief.checks import section_corners
from rtv.desktop.model.format import corner_words as view_words
from rtv.pitwall.questions import answer_time_loss
from rtv.pitwall.validator import FactSet, validate_output
from rtv.tracks import get
from rtv.tracks.live import LiveCornerMap
from rtv.tracks.naming import corner_title, corner_words, near_phrase

#: Phillip Island as the F4 race measured it: apexes and named stretches (lap fractions).
LENGTH = 4407.0
APEXES = {"T1": 0.2263, "T2": 0.431, "T3": 0.4997, "T4": 0.7037, "T5": 0.7537}
MAPPED = [
    {"name": name, "kind": kind, "start_pct": a, "end_pct": b, "mid_pct": (a + b) / 2}
    for name, kind, a, b in (
        ("Gardner Straight", "straight", 0.035, 0.0603),
        ("Doohan Corner", "corner", 0.1323, 0.1537),
        ("Stoner Corner", "corner", 0.3363, 0.3623),
        ("Honda corner", "corner", 0.4057, 0.4463),
        ("MG Corner", "corner", 0.739, 0.7617),
    )
]


def _near(label: str, apexes=APEXES) -> str | None:
    others = [p for k, p in apexes.items() if k != label]
    return near_phrase(apexes[label], others, MAPPED, LENGTH)


def test_phillip_islands_unnamed_corners_are_placed_by_their_neighbours():
    assert _near("T1") == "after Doohan Corner"  # Southern Loop
    assert _near("T3") == "after Honda corner"  # Siberia
    assert _near("T4") == "before MG Corner"  # Lukey Heights


def test_a_neighbour_too_far_or_past_another_corner_does_not_place_it():
    # Only a straight within reach, and Honda more than 400 m back.
    assert near_phrase(0.6, [], MAPPED, LENGTH) is None
    assert near_phrase(0.09, [], MAPPED[:1], LENGTH) is None
    # With another corner detected in between, "after Honda corner" would mean that one.
    assert near_phrase(0.52, [0.4997], MAPPED, LENGTH) is None
    assert near_phrase(0.5, [], MAPPED, 0.0) is None


def test_the_neighbour_may_be_across_the_line():
    mapped = [{"name": "Last", "kind": "corner", "start_pct": 0.96, "end_pct": 0.99,
               "mid_pct": 0.975}]
    assert near_phrase(0.02, [0.5], mapped, LENGTH) == "after Last"


def test_the_words_prefer_name_then_neighbour_then_label():
    assert corner_title("T2", "Honda corner", "after X") == "Honda corner"
    assert corner_title("T3", None, "after Honda corner") == "After Honda corner"
    assert corner_words("T3", None, "after Honda corner") == "the corner after Honda corner"
    assert corner_title("T4") == corner_words("T4") == "T4"


def test_the_live_map_carries_near_on_the_corner_and_its_place():
    corners = [
        {"label": "T2", "name": "Honda corner", "lap_dist_pct": 0.431},
        {"label": "T3", "name": None, "near": "after Honda corner", "lap_dist_pct": 0.4997},
    ]
    built = LiveCornerMap.from_corners(corners, lap=2)
    assert built.place(0.5)["near"] == "after Honda corner"
    assert "near" not in built.place(0.43)


def test_a_lap_past_a_mapped_corner_gets_its_near_phrase():
    """A trace through Honda corner's own coordinates, with one slow dip shortly after it."""
    ref = get("phillipisland")
    honda = next(s for s in ref.segments if s.name == "Honda corner")
    lat0, lon0 = honda.polylines[0][len(honda.polylines[0]) // 2]
    n = 1500
    dist = np.linspace(0.0, 4400.0, n)
    # Sit at Honda's middle until 2000 m, then leave straight east, away from the circuit.
    lat = np.full(n, lat0)
    lon = lon0 + np.maximum(0.0, dist - 2000.0) / (111_320.0 * np.cos(np.radians(lat0)))
    speed = 60.0 - 35.0 * np.exp(-(((dist - 2250.0) / 60.0) ** 2))
    corners = LiveCornerMap(ref).candidate(speed, dist, lat, lon)
    assert [(c["label"], c["name"], c.get("near")) for c in corners] == [
        ("T1", None, "after Honda corner")
    ]


#: Spa as the GT3 race measured it.
SPA_CORNERS = [
    {"label": "T7", "name": "Campus", "lap_dist_pct": 0.7083},
    {"label": "T8", "name": "Chicane", "lap_dist_pct": 0.973},
    {"label": "T1", "name": "La Source", "lap_dist_pct": 0.0563},
]
SPA_STRETCHES = [
    {"name": "La Source", "kind": "corner", "start_pct": 0.0497, "end_pct": 0.063},
    {"name": "Kemmel", "kind": "straight", "start_pct": 0.1897, "end_pct": 0.341},
    {"name": "Campus", "kind": "corner", "start_pct": 0.697, "end_pct": 0.7183},
    {"name": "Blanchimont", "kind": "corner", "start_pct": 0.8117, "end_pct": 0.8983},
    {"name": "Chicane", "kind": "corner", "start_pct": 0.9597, "end_pct": 0.973},
]


def _spa() -> LiveCornerMap:
    return LiveCornerMap.from_corners(
        SPA_CORNERS, lap=5, stretches=SPA_STRETCHES, length_m=6930.0
    )


def test_an_off_long_before_a_corner_is_not_pinned_on_it():
    """Spa laps 12 and 14: offs at 90 % of the lap were called "Chicane", 450 m on."""
    for pct in (0.90, 0.906, 0.91):
        place = _spa().place(pct)
        assert (place["label"], place["name"], place["off_map"]) == (
            "Blanchimont", "Blanchimont", True,
        )
    assert _spa().place(0.94)["label"] == "T8"  # braking for the Chicane
    assert _spa().place(0.029)["label"] == "T1"  # wheelspin 190 m before La Source
    assert _spa().place(0.25)["name"] == "Kemmel"


def test_an_event_between_two_corners_says_which_stretch():
    corners = [{"label": k, "name": None, "lap_dist_pct": p} for k, p in APEXES.items()]
    corners[4]["name"] = "MG Corner"
    built = LiveCornerMap.from_corners(corners, lap=2, stretches=MAPPED, length_m=LENGTH)
    place = built.place(0.895)
    assert place["near"] == "after MG Corner" and place["off_map"]
    assert not place["label"].startswith("T") and not place["provisional"]
    assert view_words(place) == "the stretch after MG Corner"
    # With no names at all it stays a bucket, as before the map is built.
    bare = LiveCornerMap.from_corners(corners, lap=2, length_m=LENGTH).place(0.895)
    assert bare["label"] == "C17" and bare["provisional"]


def test_a_call_about_blanchimont_may_not_name_the_chicane():
    facts = FactSet()
    facts.add("race_state", {"track": {"corners": SPA_CORNERS}})
    facts.add("event", {"place": _spa().place(0.906)})
    assert not validate_output("Off again at Blanchimont.", "", facts).contradictions
    assert validate_output("Off again at the Chicane.", "", facts).contradictions


def test_the_debrief_counts_offs_between_corners_where_they_happened():
    events = [
        {"type": "offtrack", "lap": lap, "corner": "Blanchimont", "name": "Blanchimont",
         "off_map": True, "provisional": False}
        for lap in (12, 14)
    ]
    events.append({"type": "offtrack", "lap": 1, "corner": "C17", "provisional": True})
    assert [(r["corner"], r["offs"]) for r in offs_by_corner(events)] == [("Blanchimont", 2)]


def test_the_instant_answer_says_the_neighbour_not_the_label():
    corner = SimpleNamespace(
        label="T4", name=None, near="before MG Corner", net_dt=0.2, diags=[], off_map=False
    )
    call = answer_time_loss((SimpleNamespace(corners=[corner]), 3, 9))
    assert "the corner before MG Corner" in call.spoken_text and "T4" not in call.spoken_text


def test_a_debrief_priority_may_rest_on_a_corner_called_by_name():
    corners = {
        "T2": {"label": "T2", "name": "Honda corner"},
        "T3": {"label": "T3", "name": None, "near": "after Honda corner"},
    }
    assert section_corners("Time went at Honda corner.", corners) == {"T2"}
    assert section_corners("Time went at the corner after Honda corner.", corners) == {"T3"}
    assert section_corners("Nothing here, but T5.", corners) == {"T5"}
