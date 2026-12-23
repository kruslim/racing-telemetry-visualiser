"""The desktop radio's voice: ``QtSpeaker`` on Qt's offline ``mock`` speech engine.

The mock engine ships with QtTextToSpeech on every platform and has voices in
several locales (en_GB Bob/Anne, en_US Charly/Mary, ...), so these tests prove the
voice is picked and the radio queue drains without a sound card or a real engine.
They do not prove that sound comes out of a Windows PC; that needs a listen.
"""

from __future__ import annotations

import os
import time

import pytest

pytest.importorskip("PySide6.QtWidgets")  # also skips when Qt's system libraries are missing
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QCoreApplication, QLocale  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

pytest.importorskip("PySide6.QtTextToSpeech")
from PySide6.QtTextToSpeech import QTextToSpeech  # noqa: E402

from rtv.desktop.tts import QtSpeaker, make_radio  # noqa: E402
from rtv.pitwall.tts import DEFAULT_VOICES  # noqa: E402

VOICES = {name: profile.to_api() for name, profile in DEFAULT_VOICES.items()}


@pytest.fixture(scope="module")
def qapp():
    app = QApplication.instance() or QApplication([])
    if "mock" not in QTextToSpeech.availableEngines():
        pytest.skip("Qt's mock speech engine is not installed")
    return app


def _pump(until, timeout_s: float = 5.0) -> bool:
    end = time.monotonic() + timeout_s
    while time.monotonic() < end:
        QCoreApplication.processEvents()
        if until():
            return True
        time.sleep(0.01)
    return until()


@pytest.fixture
def speaker(qapp):
    s = QtSpeaker("mock")
    assert s.available
    s.set_voices(VOICES)
    return s


def test_every_agent_gets_a_voice_in_its_own_language(speaker):
    # This raised AttributeError before: PySide6 does not bind QTextToSpeech.findVoices.
    for agent, spec in VOICES.items():
        voice, _ = speaker._voice_for(agent)
        assert voice is not None, agent
        want = QLocale(spec["lang"].replace("-", "_"))
        assert voice.locale().language() == want.language(), agent
        assert voice.locale().territory() == want.territory(), agent


def test_a_name_hint_wins_within_the_language(speaker):
    speaker.set_voices({"coach": {"lang": "en-US", "browser_hints": ["Mary"]}})
    voice, _ = speaker._voice_for("coach")
    assert voice.name() == "Mary"


def test_voices_outside_the_current_locale_are_found_without_all_voices(speaker):
    class OldEngine:  # a binding with no allVoices: walk the locales instead
        def __init__(self, tts):
            self._tts = tts

        def __getattr__(self, name):
            if name == "allVoices":
                raise AttributeError(name)
            return getattr(self._tts, name)

    real = speaker._tts
    before = real.locale()
    speaker._tts = OldEngine(real)
    names = {v.name() for v in speaker._all_voices()}
    speaker._tts = real
    assert {"Bob", "Anne", "Charly", "Mary"} <= names
    assert real.locale() == before


def test_the_radio_speaks_every_call_and_drains(speaker):
    spoken = []
    speaker.finished.connect(spoken.append)
    radio = make_radio(speaker, on_change=lambda *_: None)
    for i, agent in enumerate(["strategist", "spotter", "coach"]):
        radio.push(
            {"message_id": f"m{i}", "agent": agent, "spoken_text": "Box this lap.",
             "priority": "info"}
        )
    assert _pump(lambda: radio.counters["spoken"] == 3)
    assert spoken == ["m0", "m1", "m2"]
    assert radio.idle


def test_a_late_ready_from_the_replaced_call_does_not_end_the_new_one(speaker):
    spoken = []
    speaker.finished.connect(spoken.append)
    speaker._current, speaker._started = "new", False
    speaker._state(QTextToSpeech.State.Ready)  # the stop() of the call it replaced
    assert spoken == []
    speaker._state(QTextToSpeech.State.Speaking)
    speaker._state(QTextToSpeech.State.Ready)
    assert spoken == ["new"]


def test_a_voice_failure_shows_the_call_and_keeps_the_queue_moving(speaker, monkeypatch):
    def boom(agent):
        raise RuntimeError("no such voice")

    monkeypatch.setattr(speaker, "_voice_for", boom)
    radio = make_radio(speaker, on_change=lambda *_: None)
    radio.push({"message_id": "a", "agent": "coach", "spoken_text": "Brake later."})
    radio.push({"message_id": "b", "agent": "coach", "spoken_text": "Good lap."})
    assert _pump(lambda: radio.counters["spoken"] == 2)


def test_no_engine_still_drains(qapp):
    s = QtSpeaker("mock")
    s._tts = None
    radio = make_radio(s, on_change=lambda *_: None)
    radio.push({"message_id": "x", "agent": "coach", "spoken_text": "Hello."})
    assert _pump(lambda: radio.counters["spoken"] == 1)
