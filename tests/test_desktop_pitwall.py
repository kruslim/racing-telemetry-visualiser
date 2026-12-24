"""The Pitwall screen: summary cards, race-long lanes and topic filters, on real data.

Built from the journal of the final Spa run (all five agents on Kimi), the same
fixture the call strips are pinned to.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from rtv.desktop.model import calls as cm
from rtv.desktop.model import pitwall as pm

JOURNAL = Path(__file__).parent / "fixtures" / "journals" / "spa-final-calls.jsonl"


@pytest.fixture(scope="module")
def records() -> list[dict]:
    return [json.loads(line) for line in JOURNAL.read_text("utf-8").splitlines() if line]


@pytest.fixture(scope="module")
def calls(records) -> list[cm.Call]:
    return cm.build(records)


def test_the_cards_follow_the_funnel_with_real_reasons(calls):
    cards = {c["key"]: c for c in pm.cards(calls)}
    assert [c["key"] for c in pm.cards(calls)] == [
        "noticed",
        "no_call",
        "instant",
        "to_agent",
        "skipped",
        "on_air",
    ]
    assert cards["noticed"]["value"] == 99
    assert cards["no_call"]["value"] == 57
    # The commonest moments that needed no call, from the data, not fixed examples.
    assert cards["no_call"]["text"].startswith("needed no call (lap completed")
    assert "average to answer" in cards["to_agent"]["text"]
    assert "the agent had just spoken on it" in cards["skipped"]["text"]
    assert cards["on_air"]["value"] == 39
    assert cards["on_air"]["late"] == 15
    assert "4 were caught by the fact check and fixed first" in cards["on_air"]["text"]


def test_nothing_gives_empty_cards_lanes_and_counts():
    assert [c["value"] for c in pm.cards([])] == [0] * 6
    assert pm.lanes([]) == []
    assert pm.lap_marks([]) == []
    assert set(pm.topic_counts([]).values()) == {0}


def test_the_lanes_hold_every_radio_call_and_every_question(calls):
    points = pm.lanes(calls)
    radio = [r for c in calls for r in c.radio if r["agent"] and r["status"] != "queued"]
    assert len([p for p in points if p["lane"] != "you"]) == len(radio)
    asked = [p for p in points if p["lane"] == "you"]
    assert len(asked) == 10 and {p["status"] for p in asked} == {"asked"}
    late = [p for p in points if p["status"] == "late"]
    assert len(late) == cm.summary(calls)["late"]
    assert all(p["lane"] in {key for key, _ in pm.LANES} for p in points)
    box = next(c for c in calls if c.event_type == "pit_window_closing")
    (point,) = [p for p in points if p["call_id"] == box.id]
    assert point["lane"] == "strategist" and point["status"] == "late"
    assert "lap 12" in point["label"] and "s late" in point["label"]


def test_lap_marks_come_from_the_race_engine_s_lap_events(calls):
    marks = pm.lap_marks(calls)
    assert marks[0][0] == 1 and marks[-1][0] == 18
    assert [lap for lap, _ in marks] == list(range(1, 19))
    assert all(a[1] < b[1] for a, b in zip(marks, marks[1:], strict=False))


def test_topics_split_the_calls(calls):
    counts = pm.topic_counts(calls)
    assert counts["all"] == len(cm.visible(calls))
    assert counts["questions"] == 10
    for key in ("strategist", "coach", "vehicle_engineer", "spotter", "trouble"):
        assert 0 < counts[key] < counts["all"]
    coach = pm.filter_calls(calls, "coach")
    assert all(
        any(a["agent"] == "coach" for a in c.agents) or any(r["agent"] == "coach" for r in c.radio)
        for c in coach
    )
    trouble = pm.filter_calls(calls, "trouble")
    assert any(c.fact_check == "fixed" for c in trouble)
    assert pm.topic_lanes("spotter") == {"spotter", "race_control"}
    assert pm.topic_lanes("all") is None


# --- widgets ---------------------------------------------------------------------------


@pytest.fixture(scope="module")
def qapp():
    pytest.importorskip("PySide6.QtWidgets")
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication

    from rtv.desktop.theme.qss import stylesheet

    app = QApplication.instance() or QApplication([])
    app.setStyleSheet(stylesheet())
    yield app
    import gc

    from PySide6.QtCore import QCoreApplication, QEvent

    for widget in app.topLevelWidgets():
        widget.deleteLater()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    gc.collect()


def _hub(items=None, sessions=None, api=None):
    from PySide6.QtCore import QObject, Signal

    class StubHub(QObject):
        calls_changed = Signal()
        sessions_changed = Signal()

        def __init__(self):
            super().__init__()
            self.items = items or []
            self.sessions = sessions or []
            self.api = api

        def calls(self):
            return self.items

    return StubHub()


class StubApi:
    """Answers the two GETs the Pitwall makes for a recorded session."""

    def __init__(self, records):
        self.records = records
        self.paths: list[str] = []

    def get(self, path, params=None, ok=None, err=None, key=None):
        self.paths.append(path)
        if path.endswith("/pitwall-runs"):
            ok(
                {
                    "runs": [
                        {"run_id": "r1", "source": "replay", "has_agents": True, "complete": True}
                    ],
                    "default_run": "r1",
                }
            )
        elif path.endswith("/pitwall-log"):
            assert params["run"] == "r1" and params["exclude"] == "state"
            ok({"records": self.records})


def test_the_lanes_widget_hits_a_dot_and_emits_its_call(qapp, calls):
    from PySide6.QtCore import QPointF

    from rtv.desktop.widgets.charts import CallLanes

    lanes = CallLanes(pm.LANES)
    lanes.resize(1200, lanes.height())
    lanes.set_points(pm.lanes(calls), pm.lap_marks(calls))
    lanes.set_focus({"coach"})
    lanes.grab()
    point = pm.lanes(calls)[0]
    pos = QPointF(lanes._x(point["t"]), lanes._y(point["lane"]))
    assert lanes.hit(pos.x(), pos.y())["call_id"] == point["call_id"]
    assert lanes.hit(lanes.GUTTER - 20, pos.y()) is None
    lanes.set_points([], [])
    lanes.grab()  # the empty chart says so instead of drawing nothing


def test_the_pitwall_board_filters_and_focuses_a_call(qapp, calls):
    from rtv.desktop.views.pitwall_view import PitwallView

    hub = _hub(items=calls)
    view = PitwallView(hub)
    view.resize(1440, 1100)
    assert view.cards["noticed"].value.text() == "99"
    assert view.cards["on_air"].extra.text() == "· 15 late"
    assert view.topics["questions"].text() == "Your questions · 10"
    view.set_topic("questions")
    assert {s.call.event_type for s in view.list.strips.values()} == {"driver_question"}
    assert view.lanes.focus == {"you"}
    opened = []
    view.call_opened.connect(opened.append)
    box = next(c for c in calls if c.event_type == "pit_window_closing")
    view.focus_call(box.id)  # not a question: the filter opens back up to all calls
    assert view.topic == "all" and view.topics["all"].isChecked()
    assert view.list.selected == box.id and view.lanes.selected == box.id
    assert opened == [box]
    view.grab()


def test_with_no_live_calls_it_shows_the_newest_recorded_run(qapp, records):
    from rtv.desktop.views.pitwall_view import LIVE, PitwallView

    api = StubApi(records)
    hub = _hub(sessions=[{"session_id": "s1", "track_name": "Spa"}], api=api)
    view = PitwallView(hub)
    assert view.source == "s1" and view.run_id == "r1"
    assert api.paths == [
        "/sessions/s1/pitwall-runs", "/sessions/s1/pitwall-log", "/sessions/s1/race-sheet",
    ]
    source = view.call_source()  # what "How a call was made" reads
    assert (source["session_id"], source["run_id"]) == ("s1", "r1")
    assert len(source["calls"]) == 99
    assert view.cards["noticed"].value.text() == "99"
    assert view.run_box.isVisibleTo(view)
    # A race starts: the screen follows it, since the reader never picked a source.
    hub.items = cm.build(records)[:30]
    hub.calls_changed.emit()
    assert view.source == LIVE
    assert view.cards["noticed"].value.text() == "30"
