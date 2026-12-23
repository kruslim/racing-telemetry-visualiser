"""Call strips: the journal joined back into one call per moment, and its widgets.

The golden file (``tests/fixtures/view_golden/calls.json``) pins the model's output
against the JS port; these tests pin what the strips must say about the real final
Spa run (all five agents, Kimi) and that the widgets and the Diagnostics drawer work.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from rtv.desktop.model import calls as cm

JOURNAL = Path(__file__).parent / "fixtures" / "journals" / "spa-final-calls.jsonl"


@pytest.fixture(scope="module")
def records() -> list[dict]:
    return [json.loads(line) for line in JOURNAL.read_text("utf-8").splitlines() if line]


def _by_type(calls, event_type):
    return [c for c in calls if c.event_type == event_type]


def test_the_funnel_of_the_final_spa_run(records):
    summary = cm.summary(cm.build(records))
    assert summary["noticed"] == 99  # race_event records; the driver's own radio is not one
    assert summary["no_call"] == 57
    assert summary["instant"] == 14
    assert summary["to_agent"] == 22
    assert summary["runs"] == 25
    assert summary["on_air"] == 39
    assert summary["late"] == 15
    assert summary["fixed"] == 4
    assert summary["working"] == 0


def test_the_lap_12_box_call_reads_like_the_design(records):
    (call,) = _by_type(cm.build(records), "pit_window_closing")
    steps = {s["key"]: s for s in cm.strip(call)}
    assert steps["happened"]["title"] == "Pit window closing"
    assert steps["who"]["title"] == "Strategist"
    assert steps["checked"]["title"] == "Fuel projection, pit stop sim"
    assert steps["checked"]["detail"] == "2 model turns · 20.0 s"
    assert steps["fact"]["title"] == 'Caught "14", fixed'
    assert steps["air"]["label"] == "On air · 40 s late"
    assert steps["air"]["title"].startswith("Box this lap")  # "Late call: " prefix gone


def test_a_newer_event_replacing_a_queued_one_shows_on_both(records):
    calls = cm.build(records)
    dropped = next(c for c in _by_type(calls, "pit_window_open"))
    kept = next(c for c in _by_type(calls, "fuel_margin_low"))
    assert dropped.route == "skipped"
    assert cm.strip(dropped)[1]["title"] == "Strategist dropped it"
    assert kept.replaced == [{"agent": "strategist", "event_type": "pit_window_open"}]


def test_a_cooldown_skip_and_an_instant_phrase(records):
    calls = cm.build(records)
    skipped = [c for c in _by_type(calls, "offtrack") if c.route == "skipped"]
    assert any(a["reason"] == "cooldown" for c in skipped for a in c.agents)
    limits = _by_type(calls, "track_limits")[0]
    assert limits.route == "instant" and limits.fact_check == "not_needed"
    assert limits.agents == [{"agent": "race_control", "status": "instant", "reason": None}]


def test_at_a_cursor_before_air_time_the_call_is_still_queued(records):
    (call,) = _by_type(cm.build(records, up_to=1660.0), "pit_window_closing")
    assert call.status == "working"
    assert cm.strip(call)[4]["label"] == "Queued"


def test_the_driver_s_own_question_is_the_event_not_a_call(records):
    calls = cm.build(records)
    assert not [c for c in calls if c.event_type == "driver_message"]
    asked = _by_type(calls, "driver_question")
    assert asked and all(c.title == "You asked" and c.detail.startswith('"') for c in asked)


def test_live_feeds_merge_to_the_same_calls_as_the_journal(records):
    activity = [r for r in records if r["kind"] not in ("race_event", "radio")]
    events = [
        {**r["data"], "session_time": r["session_time"], "tick": r["tick"]}
        for r in records
        if r["kind"] == "race_event"
    ]
    radio = [
        {**r["data"], "session_time": r["session_time"]} for r in records if r["kind"] == "radio"
    ]
    live = cm.build(cm.merge_live(activity, events, radio))
    journal = cm.build(records)
    assert [cm.strip(c) for c in live] == [cm.strip(c) for c in journal]


def test_nothing_builds_nothing():
    assert cm.build(None) == []
    assert cm.visible([]) == []
    assert cm.summary([])["noticed"] == 0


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


def _texts(widget) -> list[str]:
    from PySide6.QtWidgets import QLabel

    return [lab.text() for lab in widget.findChildren(QLabel) if lab.text()]


def test_the_call_list_draws_and_reuses_strips(qapp, records):
    from rtv.desktop.widgets.call_strip import CallList

    calls = cm.visible(cm.build(records))
    view = CallList()
    view.resize(1300, 900)
    view.set_calls(calls[:10])
    view.grab()
    shown = _texts(view)
    assert "WHAT HAPPENED" in shown and "FACT CHECK" in shown
    first = view.strips[calls[0].id]
    view.set_calls(calls[:12])
    assert view.strips[calls[0].id] is first  # kept, not rebuilt
    assert len(view.strips) == 12
    clicked = []
    view.step_clicked.connect(lambda cid, key: clicked.append((cid, key)))
    first.steps[3].clicked.emit("fact")
    assert clicked == [(calls[0].id, "fact")]
    view.set_calls([])
    assert not view.strips and not view.empty.isHidden()


def test_the_drawer_shows_a_call_and_replaces_sections(qapp, records):
    from PySide6.QtWidgets import QLabel

    from rtv.desktop.views.diagnostics import DiagnosticsDrawer

    drawer = DiagnosticsDrawer()
    assert drawer.isHidden()
    (call,) = _by_type(cm.build(records), "pit_window_closing")
    drawer.show_call(call)
    assert not drawer.isHidden()
    shown = " ".join(_texts(drawer))
    assert "kimi-k3" in shown and "get_fuel_projection" in shown
    drawer.add_section("flow", "Flow", QLabel("one"))
    drawer.add_section("flow", "Flow", QLabel("two"))
    texts = _texts(drawer)
    assert "two" in texts and "one" not in texts


def test_the_pitwall_screen_shows_the_hub_calls(qapp, records):
    from PySide6.QtCore import QObject, Signal

    from rtv.desktop.views.pitwall_view import PitwallView

    class StubHub(QObject):
        calls_changed = Signal()

        def __init__(self):
            super().__init__()
            self.items = []

        def calls(self):
            return self.items

    hub = StubHub()
    view = PitwallView(hub)
    assert "Nothing noticed yet" in view.funnel.text()
    hub.items = cm.build(records)
    hub.calls_changed.emit()
    assert "noticed 99 things" in view.funnel.text()
    opened = []
    view.call_opened.connect(opened.append)
    strip = next(iter(view.list.strips.values()))
    strip.steps[0].clicked.emit("happened")
    assert opened and opened[0].id == strip.call.id
