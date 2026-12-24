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

from rtv.desktop import tts as desktop_tts  # noqa: E402
from rtv.desktop.tts import QtSpeaker, assign_voices, engine_rate, make_radio  # noqa: E402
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


def test_voices_outside_the_current_locale_are_found(speaker):
    before = speaker._tts.locale()
    assert {"Bob", "Anne", "Charly", "Mary"} <= {v.name() for v in speaker._all_voices()}
    assert speaker._tts.locale() == before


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


# ---- which voice -------------------------------------------------------
class Voice:
    def __init__(self, name, lang):
        self._name, self._locale = name, QLocale(lang)

    def name(self):
        return self._name

    def locale(self):
        return self._locale


SPOKEN = {a: spec for a, spec in VOICES.items() if a != "driver"}


def test_a_hint_never_picks_a_voice_of_another_language():
    # Windows' Portuguese voice is called Daniel, one of the strategist's hints.
    voices = [Voice("Microsoft Daniel", "pt_BR"), Voice("Microsoft Hazel", "en_GB")]
    chosen = assign_voices(SPOKEN, voices)
    assert chosen["strategist"].name() == "Microsoft Hazel"


def test_agents_without_their_named_voice_are_spread_over_what_is_installed():
    # A stock US Windows PC: none of the British voices the agents ask for.
    voices = [Voice(f"Microsoft {n}", "en_US") for n in ("David", "Zira", "Mark")]
    chosen = assign_voices(SPOKEN, voices)
    assert set(chosen) == set(SPOKEN)
    assert len({v.name() for v in chosen.values()}) == 3


def test_no_voice_of_the_language_leaves_the_engine_default():
    assert assign_voices(SPOKEN, [Voice("Microsoft Hedda", "de_DE")]) == {}


def test_an_agent_with_no_voice_of_its_own_does_not_keep_the_last_speakers(speaker):
    assert "race_control" not in VOICES
    speaker.set_voices({"spotter": {"lang": "en-US", "rate": 1.22, "pitch": 1.18}})
    speaker.speak({"message_id": "a", "agent": "spotter", "spoken_text": "Car left."})
    assert speaker._tts.voice().locale().territory() == QLocale("en_US").territory()
    speaker.speak({"message_id": "b", "agent": "race_control", "spoken_text": "Yellow."})
    assert speaker._tts.voice().locale().territory() == QLocale("en_GB").territory()
    assert speaker._tts.rate() == pytest.approx(0.0)
    assert speaker._tts.pitch() == pytest.approx(0.0)


# ---- how fast ----------------------------------------------------------
def _winrt_speed(rate):  # qtexttospeech_winrt.cpp, setRate
    return 0.5 * rate + 1.0 if rate < 0 else rate * 5.0 + 1.0


def _sapi_speed(rate):  # qtexttospeech_sapi.cpp setRate; SAPI: +-10 is 3x / a third
    return 3 ** (int(rate * 10) / 10)


@pytest.mark.parametrize("speed", sorted({v["rate"] for v in VOICES.values()} | {0.5, 1.5, 2.0}))
def test_each_windows_engine_talks_at_the_speed_asked_for(speed):
    assert _winrt_speed(engine_rate("winrt", speed)) == pytest.approx(speed)
    assert _sapi_speed(engine_rate("sapi", speed)) == pytest.approx(speed, rel=0.06)


# ---- when an utterance ends --------------------------------------------
class FakeEngine:
    """The engine calls ``speak`` makes; a test plays the state changes itself."""

    def __init__(self, speaker):
        self.speaker = speaker
        self.now = QTextToSpeech.State.Ready
        self.said, self.stops = [], 0

    def state(self):
        return self.now

    def go(self, state):
        if state != self.now:  # like QTextToSpeech: no signal without a change
            self.now = state
            self.speaker._state(state)

    def say(self, text):
        self.said.append(text)

    def stop(self):
        self.stops += 1

    def allVoices(self, _locale):  # noqa: N802 - Qt's name
        return []

    def errorString(self):  # noqa: N802 - Qt's name
        return ""

    def setRate(self, _v):  # noqa: N802 - Qt's name
        pass

    setPitch = setVolume = setVoice = setRate  # noqa: N815 - Qt's names


@pytest.fixture
def fake(speaker, monkeypatch):
    monkeypatch.setattr(desktop_tts, "START_LIMIT_S", 0.1)
    monkeypatch.setattr(desktop_tts, "MIN_UTTERANCE_S", 0.3)
    monkeypatch.setattr(desktop_tts, "WATCHDOG_S_PER_CHAR", 0.0)
    speaker._settle.setInterval(50)
    speaker._tts = FakeEngine(speaker)
    return speaker._tts


def _call(mid, priority="info"):
    return {"message_id": mid, "agent": "spotter", "spoken_text": mid, "priority": priority}


def test_an_interrupting_call_ends_on_an_engine_stuck_in_speaking(speaker, fake, monkeypatch):
    # Qt 6.12's WinRT engine stays in Speaking after stop(), so the critical call never
    # announces that it began. Its Ready must still end it, not the watchdog.
    monkeypatch.setattr(desktop_tts, "START_LIMIT_S", 60.0)
    radio = make_radio(speaker, on_change=lambda *_: None)
    radio.push(_call("info"))
    fake.go(QTextToSpeech.State.Speaking)
    radio.push(_call("fire", "critical"))
    assert (fake.said, fake.stops) == (["info", "fire"], 1)
    fake.go(QTextToSpeech.State.Ready)
    assert _pump(lambda: radio.counters["spoken"] == 1 and radio.idle)


def test_the_late_end_of_a_stopped_call_does_not_cut_the_next_one(speaker, fake):
    # SAPI: the stopped call's Ready arrives once the next one is under way.
    radio = make_radio(speaker, on_change=lambda *_: None)
    radio.push(_call("info"))
    fake.go(QTextToSpeech.State.Speaking)
    radio.push(_call("fire", "critical"))
    fake.go(QTextToSpeech.State.Ready)
    fake.go(QTextToSpeech.State.Speaking)
    _pump(lambda: False, 0.1)  # past the settle time
    assert radio.speaking["message_id"] == "fire"
    fake.go(QTextToSpeech.State.Ready)
    assert radio.idle


@pytest.mark.parametrize("begins", [False, True])
def test_a_silent_engine_cannot_hold_the_queue(speaker, fake, begins):
    radio = make_radio(speaker, on_change=lambda *_: None)
    radio.push(_call("a"))
    radio.push(_call("b"))
    if begins:
        fake.go(QTextToSpeech.State.Speaking)
    assert _pump(lambda: fake.said == ["a", "b"], 2.0)
    assert fake.stops == 1  # it is cut off, not talked over


def test_an_engine_that_will_not_start_says_so(qapp):
    s = QtSpeaker("no-such-engine")
    assert not s.available
    assert s.reason == desktop_tts.ENGINE_FAILED
