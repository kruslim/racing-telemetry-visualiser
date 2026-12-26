"""After the race and One corner: their words, and the screens on the real Spa run."""

from __future__ import annotations

import copy
import json
import os
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from rtv.desktop.model import after, calls, corner, shell  # noqa: E402
from rtv.desktop.model import sheet as race_sheet  # noqa: E402

JOURNALS = Path(__file__).parent / "fixtures" / "journals"
DATA = json.loads((JOURNALS / "spa-final-sheet.json").read_text("utf-8"))
RECORDS = [
    json.loads(line)
    for line in (JOURNALS / "spa-final-calls.jsonl").read_text("utf-8").splitlines()
]
CALLS = calls.build(RECORDS)
SUMMARY = {"incidents": 4, "fuel_used_l": 68.2, "start_position": 10, "finish_position": 5}


def _study(segment: str = "T7", lap: int = 8, **more) -> dict:
    seg = next(s for s in DATA["segments"] if s["id"] == segment)
    n = 5
    trace = {"speed": [200.0, 150.0, 75.0, 120.0, 180.0], "brake": [0.0, 80.0, 0.0, 0.0, 0.0],
             "throttle": [100.0, 0.0, 0.0, 60.0, 100.0]}
    return {
        "segment": seg, "name": race_sheet.segment_name(seg), "lap": lap, "best_lap": 6,
        "lost_s": 2.1, "cause": "braked_twice", "headline": "Campus: you braked twice",
        "what": "It cost 2.1 seconds.", "next": "Brake once.",
        "marks": [{"trace": "speed", "of": "lap", "x_m": 0.0, "y": 75.0, "text": "75 km/h"},
                  {"trace": "brake", "of": "lap", "x_m": -100.0, "text": "Second brake"}],
        "x_m": [-200.0, -100.0, 0.0, 100.0, 200.0], "lap_pct": [0.5 + i / 100 for i in range(n)],
        "zero": "slowest point", "traces": {"lap": trace, "best": trace},
        "clock": [1000.0 + i for i in range(n)],
        "laps": [{"lap": i, "kind": "clean", "slowest_kmh": 75 if i == 8 else 119,
                  "lost_s": 2.1 if i == 8 else 0.0} for i in range(1, 18)],
        "map": [[0.0, 0.0, 0.0], [1.0, 0.0, 0.5], [1.0, 1.0, 0.53], [0.0, 1.0, 0.9]],
        **more,
    }


# ---- words ---------------------------------------------------------------------------


def test_the_result_and_the_bill():
    line, facts = after.headline(DATA, SUMMARY)
    assert line == "P10 to P5, with 15 seconds left in the corners"
    assert facts.startswith("Best lap 2:20.618 on lap 6, typical lap 2:2")
    assert facts.endswith("4 incident points, 68 litres of fuel used.")
    bar = after.where(DATA)
    assert bar["title"] == "Where 52 seconds went"
    assert [p["name"] for p in bar["parts"]][:3] == ["Pit stop", "Lap 1", "Campus"]
    assert {p["tone"] for p in bar["parts"][2:]} == {"bad"}
    assert sum(p["seconds"] for p in bar["parts"]) == pytest.approx(52.3, abs=0.1)


def test_three_things_to_work_on():
    cards = after.work_on(DATA, CALLS)
    assert [(c["id"], c["cost"]) for c in cards] == [
        ("T7", "3.8 s"), ("to-T2", "3.4 s"), ("T3", "2.9 s"),
    ]
    assert cards[0]["text"] == (
        "Two laps cost nearly all of it: 2 and 8. You also ran wide 4 times and took 1 incident "
        "point."
    )
    assert after.lap_to_open(DATA, CALLS, "T7") == 8


def test_a_corner_that_only_ran_wide_opens_on_its_last_off():
    row = next(r for r in race_sheet.build(DATA, CALLS)["rows"] if r["name"] == "Speaker's Corner")
    offs = [c["lap"] for c in row["cells"] if c["tone"] == "off"]
    assert after.lap_to_open(DATA, CALLS, row["id"]) == offs[-1]


def test_did_the_pit_wall_help():
    told = after.helped(DATA, CALLS)
    assert told["note"] == (
        "39 calls on the radio, 15 of them late. The fact check stopped 4 wrong drafts from "
        "being said."
    )
    last = told["rows"][-1]
    assert last["name"] == "3 more places" and last["verdict"] == "Missed"
    assert "Run to Les Combes (3.4 s)" in last["what"]
    assert after.helped(DATA, [])["rows"] == []


def test_no_race_and_no_clean_lap_have_words_too():
    assert after.headline(None)[0] == "No clean lap yet"
    assert after.where(None) is None and after.work_on({}, []) == []
    unfinished = {**DATA, "race": [{**r, "finished": False} for r in DATA["race"]]}
    assert "so far" in after.headline(unfinished, SUMMARY)[0]


def test_an_off_without_lost_time_is_the_headline():
    row = next(r for r in race_sheet.build(DATA, CALLS)["rows"] if r["id"] == "T7")
    study = _study(lap=7, cause="none", headline="Campus: no time lost", what="As quick.")
    assert corner.words(study, row) == (
        "Campus: you ran wide", "You left the track here on lap 7. It cost no time.",
    )
    assert corner.words(_study(), row)[0] == "Campus: you braked twice"
    bars = {b["lap"]: b for b in corner.lap_bars(study, row)}
    assert bars[8]["bad"] and bars[7]["off"] and bars[7]["chosen"] and bars[6]["best"]


def test_the_axis_and_the_cursor():
    study = _study()
    assert {"x": 0, "text": "slowest point"} in corner.ticks(study)
    assert corner.ticks(study)[0]["text"].endswith("m before")
    assert corner.reading(study, 1).startswith("100 m before the slowest point   Lap 8: 150 km/h")
    assert corner.index_at(study, 1001.5) == 2 and corner.index_at(study, 2000.0) is None
    assert corner.video_state(None, study)[0] == "none"


def test_the_header_of_a_recorded_race():
    assert shell.recorded(DATA) == (
        "Circuit de Spa-Francorchamps", "Audi R8 LMS EVO II GT3, 17 recorded laps",
    )


# ---- the screens ---------------------------------------------------------------------


class FakeApi:
    base_url = "http://test"

    def __init__(self, routes):
        self.routes = routes
        self.asked: list[tuple] = []

    def _answer(self, method, path, params, ok, err):
        self.asked.append((method, path, params))
        if (method, path) in self.routes:
            reply = self.routes[(method, path)]
            if ok:
                ok(copy.deepcopy(reply(params) if callable(reply) else reply))
        elif err:
            err(404, "not found")

    def get(self, path, params=None, ok=None, err=None, key=None):
        self._answer("GET", path, params, ok, err)

    def get_bytes(self, path, params=None, ok=None, err=None, key=None):
        self._answer("BYTES", path, params, ok, err)

    def post(self, path, body=None, params=None, ok=None, err=None, key=None):
        self._answer("POST", path, params, ok, err)


@pytest.fixture(scope="module")
def qapp():
    pytest.importorskip("PySide6.QtWidgets")
    from PySide6.QtWidgets import QApplication

    from rtv.desktop.theme.look import load_fonts

    app = QApplication.instance() or QApplication([])
    load_fonts()
    return app


def _hub(api, sessions=("S",)):
    from PySide6.QtCore import QObject, Signal

    class FakeHub(QObject):
        sessions_changed = Signal()

        def __init__(self):
            super().__init__()
            self.api = api
            self.sessions = [
                {"session_id": s, "track_name": "Spa", "started_at": "2026-11-01T18:54:32"}
                for s in sessions
            ]
            self.status, self.state = {}, {}

        def load_sessions(self):
            pass

    return FakeHub()


def _routes(**more):
    s = "/sessions/S"
    out = {
        ("GET", f"{s}/pitwall-runs"): {
            "runs": [{"run_id": "R", "has_agents": True}], "default_run": "R",
        },
        ("GET", f"{s}/race-sheet"): DATA,
        ("GET", f"{s}/summary"): SUMMARY,
        ("GET", f"{s}/pitwall-log"): {"records": RECORDS},
        ("GET", f"{s}/debrief/board"): {"focus": [
            {"kind": "keep_doing", "title": "Stint 2 was steadier", "body": "1.1 s spread."}]},
        ("GET", f"{s}/videos"): {"videos": []},
        ("GET", f"{s}/corner-study"): lambda p: _study(p["segment"], p["lap"] or 8),
    }
    return {**out, **more}


def _after(routes=None, sessions=("S",)):
    from rtv.desktop.views.after_view import AfterView
    from rtv.desktop.views.race_choice import RaceChoice

    hub = _hub(FakeApi(routes or _routes()), sessions)
    view = AfterView(hub, RaceChoice(hub))
    view.keep_hub = hub
    return view


def _click(widget, text: str) -> None:
    from PySide6.QtWidgets import QPushButton

    next(b for b in widget.findChildren(QPushButton) if b.text() == text).click()


def test_the_screen_shows_the_race_and_opens_corners_and_calls(qapp):
    view = _after()
    assert view.title.text() == "P10 to P5, with 15 seconds left in the corners"
    assert view.cards.count() == 3 and not view.content.isHidden()
    assert view.keep.text() == "Keep doing this: Stint 2 was steadier. 1.1 s spread."
    assert view.table.selected == "T7"  # opens on what cost most
    corners, details, opened = [], [], []
    view.corner_opened.connect(lambda *a: corners.append(a))
    view.detail_opened.connect(lambda *a: details.append(a))
    view.call_opened.connect(opened.append)
    view.cards.itemAt(1).widget().opened.emit("to-T2")
    assert corners == [("to-T2", 16)]
    view.table.cell_clicked.emit("T7", 2)
    assert view.look.text() == "Look at lap 2 there"
    view.look.click()
    assert corners[-1] == ("T7", 2)
    view.table.lap_clicked.emit(5)
    _click(view, "Onboard video")
    assert details == [("traces", 5), ("video", None)]
    _click(view.story, "See how this call was made")
    assert opened and opened[0].id in {c.id for c in view.calls}
    source = view.call_source()
    assert (source["session_id"], source["run_id"]) == ("S", "R") and len(source["calls"]) == 99
    assert not view.grab().isNull()


def test_the_written_debrief_is_read_only_when_asked(qapp):
    view = _after()
    asked = [a for a in view.api.asked if a[1].endswith("/debrief")]
    assert asked == [] and view.written.isHidden()
    _click(view, "Read the written debrief")
    assert not view.written.isHidden()
    assert [a[2] for a in view.api.asked if a[1].endswith("/debrief")] == [{"run": "R"}]
    assert view.written.regen.text() == "Write it now"


def test_a_race_without_the_pit_wall_still_shows_the_time(qapp):
    sheet = {**DATA, "race": [], "run_id": None}
    view = _after(_routes(**{}) | {
        ("GET", "/sessions/S/pitwall-runs"): {"runs": [], "default_run": None},
        ("GET", "/sessions/S/race-sheet"): sheet,
    })
    assert view.title.text() == "15 seconds left in the corners"
    assert view.help_note.text() == "The pit wall was not on for this race."
    asked = {a[1].rsplit("/", 1)[1] for a in view.api.asked}
    assert asked == {"pitwall-runs", "race-sheet"}
    from PySide6.QtWidgets import QLabel

    assert not any("No rule" in w.text() for w in view.story.findChildren(QLabel))


def test_with_no_race_it_says_how_to_get_one(qapp):
    view = _after(sessions=())
    assert view.title.text() == "No race to look at yet" and view.content.isHidden()
    view._fill_menu()
    assert [a.text() for a in view.menu.actions()] == ["Import a race (.ibt)"]


def test_another_race_can_be_chosen(qapp):
    routes = _routes()
    routes |= {("GET", k[1].replace("/S/", "/B/")): v for k, v in list(routes.items())}
    view = _after(routes, ("S", "B"))
    view._fill_menu()
    view.menu.actions()[1].trigger()
    assert view.choice.session_id == "B" and view.choice.picked
    view.keep_hub.sessions_changed.emit()  # a new session list does not take the choice away
    assert view.choice.session_id == "B"


def test_one_corner_shows_any_corner_and_lap(qapp):
    from rtv.desktop.views.corner_view import CornerView

    api = FakeApi(_routes())
    view = CornerView(_hub(api), embedded=True)
    assert view.title.text() == "No corner chosen"
    source = {"session_id": "S", "run_id": "R", "sheet": DATA, "calls": CALLS}
    view.open_corner("T7", 8, source)
    assert view.title.text() == "Campus: you braked twice" and view.next.text() == "Brake once."
    view.resize(1300, 900)
    assert not view.grab().isNull()
    view.chart.cursor_moved.emit(2)
    assert view.reading.text().startswith("0 m") and "75 km/h" in view.reading.text()
    view.strip.lap_picked.emit(2)
    asked = [a[2] for a in api.asked if a[1].endswith("corner-study")]
    assert asked[-1] == {"segment": "T7", "lap": 2, "run": "R"}
    view._fill_menu()
    assert len(view.menu.actions()) == len(DATA["segments"])
    view.menu.actions()[0].trigger()
    assert view.segment_id == DATA["segments"][0]["id"]
    del api.routes[("GET", "/sessions/S/corner-study")]
    view.open_corner("T7", 8)
    assert view.title.text() == "Nothing to show for this corner" and view.content.isHidden()


def _review_routes():
    laps = [
        {"lap": n, "lap_time": 140.0 + n % 6, "is_valid": True, "start_session_time": 140.0 * n}
        for n in range(1, 10)
    ]
    return _routes(**{}) | {
        ("GET", "/sessions/S/laps"): {"laps": laps},
        ("GET", "/coaching/agents"): {"agents": []},
    }


def test_the_detail_screen_shows_one_section_at_a_time(qapp):
    from rtv.desktop.views.review_view import ReviewView

    view = ReviewView(_hub(FakeApi(_review_routes())), embedded=True)

    def shown():
        return [k for k, (_t, ws) in view.sections.items() if not any(w.isHidden() for w in ws)]

    assert shown() == ["traces"]
    view.open_detail("replay")
    assert shown() == ["replay"] and view.title.text() == "The race replayed with its radio"
    view.open_detail("traces", 8)
    assert shown() == ["traces"] and (view.main_lap, view.ref_lap) == (8, 6)
    asked = [a[2] for a in view.api.asked if a[1] == "/coaching/lap-findings"]
    assert (asked[-1]["main_lap"], asked[-1]["ref_lap"]) == (8, 6)
    gone = []
    view.back.connect(lambda: gone.append(True))
    _click(view, "Back to after the race")
    assert gone == [True]


def test_back_returns_to_the_screen_the_corner_was_opened_from(qapp):
    from rtv.desktop.client.api import Api
    from rtv.desktop.views.hub import Hub
    from rtv.desktop.views.main_window import MainWindow

    hub = Hub(Api("http://127.0.0.1:9"), speak=False)
    hub.api = FakeApi(_review_routes())
    window = MainWindow(hub, reduced_motion=True)
    try:
        hub.sessions = [{"session_id": "S", "track_name": "Spa"}]
        hub.sessions_changed.emit()
        window.show_screen("after")
        assert window.where.text() == "Audi R8 LMS EVO II GT3, 17 recorded laps"
        window.after.corner_opened.emit("T7", 8)
        assert window.pages.currentWidget() is window.corner
        assert window.corner.source["run_id"] == "R"
        assert window.where.text() == "Audi R8 LMS EVO II GT3, 17 recorded laps"
        window.corner.back.emit()
        assert window.pages.currentWidget() is window.after
        window.open_corner("T7", 8, "race")  # nothing is on air
        assert window.corner.title.text() == "No race to look at yet"
        window.corner.back.emit()
        assert window.tabs.checkedButton().text() == "Race"
        # A call of the recorded race opens with that race, and Back returns there.
        assert window.after.calls
        window.after.call_opened.emit(window.after.calls[0])
        assert window.pages.currentWidget() is window.loop
        assert window.loop.source["session_id"] == "S" and window.loop.source["run_id"] == "R"
        assert window.where.text() == "Audi R8 LMS EVO II GT3, 17 recorded laps"
        window.loop.back.emit()
        assert window.pages.currentWidget() is window.after
        window.after.detail_opened.emit("traces", 8)
        assert window.review.main_lap == 8 and window.tabs.checkedButton() is None
        window.review.back.emit()
        assert window.pages.currentWidget() is window.after
    finally:
        hub.stop()
        window.close()


# --- after the race: what counts as "worked" ------------------------------------------

#: Two corners and a run; five clean laps, lap 1 the best. Made up, for tests only.
_TOY = {
    "segments": [
        {"id": "T1", "kind": "corner", "label": "T1", "name": "Hairpin", "from": 0.0, "to": 0.5},
        {"id": "to-T2", "kind": "run", "label": "T2", "name": "Chicane", "from": 0.5, "to": 0.9},
        {"id": "T2", "kind": "corner", "label": "T2", "name": "Chicane", "from": 0.9, "to": 1.0},
    ],
    "laps": [
        {"lap": n, "kind": "clean", "time_s": 90.0 + 0.1 * (n > 1), "start_s": 90.0 * n,
         "split": [50.0, 30.0 + 0.1 * (n > 1), 10.0]}
        for n in range(1, 7)
    ],
    "race": [],
}


def _records(*events):
    """Journal records for ``(lap, event_type, pct, payload, agent, text, instant)``."""
    out = []
    for i, (lap, kind, pct, payload, agent, text, instant) in enumerate(events):
        t, mid = 90.0 * lap + 100 * pct * 0.8, f"m{i}"
        key = f"{kind}:{i}"
        body = {"lap_dist_pct": pct, **payload}
        base = {"session_time": t, "event_key": key, "agent": agent}
        out.append({**base, "kind": "race_event",
                    "data": {"event_type": kind, "key": key, "lap": lap, "payload": body}})
        if text is None:
            continue
        if instant:
            out.append({**base, "kind": "template_call",
                        "data": {"message_id": mid, "spoken_text": text}})
        out.append({**base, "kind": "radio", "data": {"message_id": mid, "spoken_text": text}})
        out.append({**base, "kind": "radio_aired", "data": {"message_id": mid}})
    return [{**r, "seq": n} for n, r in enumerate(out, 1)]


def _lockup(lap, pct=0.3):
    return (lap, "lockup", pct, {}, None, None, False)


_TIP = (2, "recurring_issue", 0.3, {"issue": "lockup"}, "coach", "Brake earlier there.", False)


def _verdicts(*events):
    from rtv.desktop.model import calls as cm
    from rtv.desktop.model import sheet as sm

    return {v["id"]: v for v in sm.verdicts(_TOY, cm.build(_records(*events)))}


def test_a_lockup_tip_has_not_worked_while_the_lockups_go_on():
    found = _verdicts(_TIP, _lockup(3), _lockup(5))["T1"]
    assert (found["verdict"], found["tone"]) == ("No change", "bad")
    assert found["what"] == "Locked up again on 2 laps after the last advice"


def test_it_worked_when_that_mistake_stopped():
    assert _verdicts(_lockup(1), _TIP, _lockup(3, pct=0.95))["T1"]["verdict"] == "Worked"
    spin = (4, "wheelspin", 0.4, {}, None, None, False)
    found = _verdicts(_TIP, spin)["T1"]  # another mistake there: worked, but not "no problem"
    assert found["verdict"] == "Worked"
    assert found["what"] == "It did not happen again on the 4 laps after the last advice"


def test_a_read_out_gives_no_advice_so_it_cannot_have_worked():
    readout = (2, "incident", 0.3, {"delta": 1}, "race_control", "Incident, 1 of 17.", True)
    assert "T1" not in _verdicts(readout)
    # And one after the advice does not move the lap it is judged from.
    late = (5, "incident", 0.3, {"delta": 1}, "race_control", "Incident, 2 of 17.", True)
    assert "again on 1 lap" in _verdicts(_TIP, _lockup(3), late)["T1"]["what"]


def test_time_won_back_on_other_laps_is_not_no_time_lost():
    from rtv.desktop.model import sheet as sm

    data = json.loads(json.dumps(_TOY))
    for n, first in ((3, 50.5), (4, 49.6)):
        data["laps"][n - 1]["split"][0] = first
    head = {r["id"]: r["head"] for r in sm.build(data, [])["rows"]}
    assert head["T1"] == "0.5 s lost, won back"


def test_an_off_has_the_name_the_radio_uses():
    from rtv.desktop.model import calls as cm
    from rtv.desktop.model import sheet as sm

    place = {"label": "Blanchimont", "name": "Blanchimont", "lap_dist_pct": 0.8, "off_map": True}
    made = cm.build(_records((2, "offtrack", 0.8, {"place": place}, None, None, False)))
    row = next(r for r in sm.build(_TOY, made)["rows"] if r["id"] == "to-T2")
    assert row["name"] == "Run to Chicane" and row["sub"].startswith("1 off at Blanchimont")
    assert sm.rounds(_TOY, made, "to-T2")[0]["saw"] == "Ran wide at Blanchimont"


@pytest.mark.parametrize(
    ("skipped", "words"),
    [
        ({"coach": "already_told"}, "The coach had already told you about this"),
        ({"coach": "disabled"}, "The coach is turned off"),
        ({"coach": "roster"}, "The coach is not on for this session"),
        ({"spotter": "disabled", "coach": "already_told"},
         "The coach had already told you about this"),
        ({"spotter": "disabled"}, "No engineer was asked"),  # not the spotter's subject
    ],
)
def test_why_nobody_spoke(skipped, words):
    from rtv.desktop.model import calls as cm
    from rtv.desktop.model import sheet as sm

    records = _records((2, "offtrack", 0.3, {}, None, None, False))
    records.append({"kind": "dispatch", "seq": 9, "session_time": 210.0, "agent": None,
                    "event_key": "offtrack:0", "data": {"accepted": [], "skipped": skipped}})
    assert sm.rounds(_TOY, cm.build(records), "T1")[0]["silent"] == words


def test_how_a_call_was_made_says_the_same():
    from rtv.desktop.model import calls as cm
    from rtv.desktop.model import loop as lm

    def did(*events, of=0):
        made = cm.build(_records(*events))
        return [x["text"] for x in lm.build(_TOY, made, made[of])["steps"][5]["lines"]]

    assert did(_TIP, _lockup(3), _lockup(5)) == [
        "Lap 3: locked up there again.", "It went wrong again on 1 of the 3 laps after that.",
    ]
    spin = (3, "wheelspin", 0.4, {}, None, None, False)
    assert did(_TIP, spin)[0] == "Lap 3: it did not happen again, but you spun the wheels there."
    # A tip from a review of the stint names its corner and its mistake in the words only.
    review = (2, "stint_lap_milestone", 0.0, {}, "coach", "Hairpin: you're locking up.", False)
    assert did(review, _lockup(3))[0] == "Lap 3: locked up there again."
    readout = (2, "incident", 0.3, {}, "race_control", "Incident, 1 of 17.", True)
    assert did(readout)[0] == "Nothing to measure."
