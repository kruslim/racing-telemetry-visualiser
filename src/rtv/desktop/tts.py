"""The radio's voice: QTextToSpeech (Windows WinRT/SAPI) behind the audio rules.

``QtSpeaker`` is the speaker ``RadioAudioManager`` drives: it picks a voice per
agent from ``/pitwall/tts`` (the same per-agent lang/rate/pitch the web radio
uses), and tells the manager when an utterance ends. With no speech engine the
radio is shown, not spoken, and the window says so.

Two engine habits shape this module (read from the Qt 6.12 sources):

* Each engine has its own rate scale. WinRT spreads [0, 1] over 1x to 6x, so the
  "obvious" ``rate - 1`` would make a 1.22x spotter talk at 2.1x.
* The state signals are not a clean Speaking/Ready pair per utterance. WinRT stays
  in Speaking after ``stop()``, so the next utterance never announces that it began;
  SAPI reports the end of a stopped utterance late, while the next one is starting.
"""

from __future__ import annotations

import logging
import math
from collections import Counter

from PySide6.QtCore import QLocale, QObject, QTimer, Signal
from PySide6.QtWidgets import QApplication

from .model.audio_queue import RadioAudioManager

log = logging.getLogger(__name__)

# An utterance that has not begun by now never will (WinRT reports no synthesis errors).
START_LIMIT_S = 4.0
# The most one utterance may take: well over normal speech (~15 chars/s).
MIN_UTTERANCE_S = 8.0
WATCHDOG_S_PER_CHAR = 0.25
# How long a Ready that came before any Speaking waits for that Speaking to follow.
SETTLE_S = 0.6

NO_ENGINE = "No speech engine on this system: the radio is shown, not spoken."
ENGINE_FAILED = "The speech engine did not start: the radio is shown, not spoken."

# An agent /pitwall/tts has no voice for (race control, or any new one).
FALLBACK_SPEC = {"lang": "en-GB"}


def engine_rate(engine: str, rate: float) -> float:
    """A speed multiplier (1.0 is normal) on the engine's own [-1, 1] scale."""
    if rate <= 0:
        return 0.0
    if engine == "winrt":  # 0.5x..1x below zero, 1x..6x above
        value = (rate - 1.0) * 2.0 if rate < 1.0 else (rate - 1.0) / 5.0
    elif engine == "sapi":  # -10..10 for 1/3x..3x, and Qt truncates to whole steps
        value = round(math.log(rate, 3) * 10) / 10
    else:
        value = rate - 1.0
    return max(-1.0, min(1.0, value))


def assign_voices(specs: dict, voices: list) -> dict:
    """One voice per agent: its named hint, else the least used voice of its language.

    Only voices of the agent's language count, the right country first: Windows has a
    Portuguese "Daniel", which is not the English one the strategist asks for. An
    agent whose language is not installed is left out and gets the engine's default.
    """
    pools: dict[str, list] = {}
    for agent, spec in specs.items():
        locale = QLocale((spec.get("lang") or FALLBACK_SPEC["lang"]).replace("-", "_"))
        same = [v for v in voices if v.locale().language() == locale.language()]
        # By country, in the engine's order within one: Qt lists locales in any order.
        pools[agent] = sorted(
            same,
            key=lambda v: (v.locale().territory() != locale.territory(), v.locale().name()),
        )

    chosen: dict = {}
    for agent, spec in specs.items():
        hints = [h.lower() for h in spec.get("browser_hints") or [] if h]
        named = (v for h in hints for v in pools[agent] if h in v.name().lower())
        voice = next(named, None)
        if voice is not None:
            chosen[agent] = voice
    used = Counter(_key(v) for v in chosen.values())
    for agent, pool in pools.items():
        if agent in chosen or not pool:
            continue
        country = pool[0].locale().territory()
        local = [v for v in pool if v.locale().territory() == country]
        chosen[agent] = min(local, key=lambda v: used[_key(v)])
        used[_key(chosen[agent])] += 1
    return chosen


def _key(voice) -> tuple[str, str]:
    return voice.name(), voice.locale().name()


class QtSpeaker(QObject):
    """Speaks one message at a time and reports when it is done."""

    finished = Signal(str)

    def __init__(self, engine: str | None = None, parent: QObject | None = None):
        super().__init__(parent)
        self.voices: dict = {}
        self.available = False
        self.reason = NO_ENGINE
        self.engine = ""
        self._current: str | None = None  # the message being spoken
        self._started = False  # its Speaking state was seen
        self._in_say = False  # inside engine calls: state changes are not the end
        self._say_failed = False
        self._limit_ms = 0
        self._chosen: dict | None = None
        self._tts = None
        self._deadline = QTimer(self, singleShot=True)
        self._deadline.timeout.connect(self._overdue)
        self._settle = QTimer(self, singleShot=True)
        self._settle.setInterval(int(SETTLE_S * 1000))
        self._settle.timeout.connect(self._settled)
        self._open(engine)

    def _open(self, engine: str | None) -> None:
        """The named engine, or the first real one that starts (WinRT preferred)."""
        try:
            from PySide6.QtTextToSpeech import QTextToSpeech
        except ImportError:  # no speech module means a silent radio
            return
        if engine:
            names = [engine]
        else:
            names = [e for e in QTextToSpeech.availableEngines() if e != "mock"]
            names.sort(key=lambda e: e != "winrt")
        for name in names:
            try:
                tts = QTextToSpeech(name, self)
                failed = tts.state() == QTextToSpeech.State.Error
                why = tts.errorString()
            except Exception as exc:  # noqa: BLE001 - try the next engine
                log.warning("speech engine %s failed: %s", name, exc)
                self.reason = ENGINE_FAILED
                continue
            if failed:
                log.warning("speech engine %s did not start: %s", name, why)
                self.reason = ENGINE_FAILED
                tts.deleteLater()
                continue
            tts.stateChanged.connect(self._state)
            self._tts, self.engine = tts, name
            self.available, self.reason = True, ""
            return

    # ---- voices --------------------------------------------------------
    def set_voices(self, voices: dict) -> None:
        self.voices = voices or {}
        self._chosen = None

    def _all_voices(self) -> list:
        """Every voice the engine has, in every locale.

        ``availableVoices()`` lists the current locale's only, and ``findVoices`` is a
        C++ template PySide6 does not bind: calling it silenced the desktop radio once.
        """
        return list(self._tts.allVoices(None))

    def _voice_for(self, agent: str):
        spec = self.voices.get(agent) or FALLBACK_SPEC
        if not self._tts:
            return None, spec
        if self._chosen is None:
            installed = self._all_voices()
            # The driver is never spoken, so its entry must not use up a voice.
            specs = {a: s or {} for a, s in self.voices.items() if a != "driver"}
            chosen = assign_voices({**specs, "": FALLBACK_SPEC}, installed)
            if not installed:
                return None, spec  # not listed yet: ask again on the next call
            self._chosen = chosen
        return self._chosen.get(agent, self._chosen.get("")), spec

    # ---- the speaker RadioAudioManager drives --------------------------
    def speak(self, message: dict, volume: float = 1.0, cue: bool = False) -> None:
        self._reset()
        self._current = message.get("message_id") or ""
        text = message.get("spoken_text") or ""
        if not self._tts or not text.strip():
            self._finish_later()
            return
        self._in_say, self._say_failed = True, False
        try:
            self._set_up(message.get("agent") or "", volume)
            if cue:
                QApplication.beep()  # the transmit click ahead of a critical call
            self._say_failed = False  # an engine that refused a voice can still talk
            self._tts.say(text)
        except Exception as exc:  # noqa: BLE001 - a bad voice must not stall the queue
            log.warning("radio voice failed, the call is shown only: %s", exc)
            self._say_failed = True
        finally:
            self._in_say = False
        if self._say_failed:
            self._finish_later()
            return
        self._limit_ms = int(max(MIN_UTTERANCE_S, len(text) * WATCHDOG_S_PER_CHAR) * 1000)
        self._deadline.start(int(START_LIMIT_S * 1000))

    def cancel(self) -> None:
        self._reset()
        if self._tts:
            self._tts.stop()

    def _set_up(self, agent: str, volume: float) -> None:
        voice, spec = self._voice_for(agent)
        if voice is not None:
            self._tts.setVoice(voice)
        self._tts.setRate(engine_rate(self.engine, float(spec.get("rate") or 1.0)))
        # Web Speech pitch centres on 1.0, Qt's on 0.0 within [-1, 1].
        self._tts.setPitch(max(-1.0, min(1.0, float(spec.get("pitch") or 1.0) - 1.0)))
        self._tts.setVolume(max(0.0, min(1.0, volume)))

    # ---- when an utterance ends ----------------------------------------
    def _reset(self) -> None:
        self._current = None
        self._started = False
        self._deadline.stop()
        self._settle.stop()

    def _finish(self, message_id: str | None = None) -> None:
        """End the current message, or do nothing if ``message_id`` is no longer it."""
        done = self._current
        if done is None or (message_id is not None and message_id != done):
            return
        self._reset()
        self.finished.emit(done)

    def _finish_later(self) -> None:
        # On the next turn of the event loop, so the queue drains without re-entering
        # the manager that is still inside speak().
        done = self._current
        QTimer.singleShot(0, self, lambda: self._finish(done))

    def _speaking_now(self) -> bool:
        from PySide6.QtTextToSpeech import QTextToSpeech

        return self._tts is not None and self._tts.state() == QTextToSpeech.State.Speaking

    def _state(self, state) -> None:
        from PySide6.QtTextToSpeech import QTextToSpeech

        if self._current is None:
            return
        if state == QTextToSpeech.State.Speaking:
            self._started = True
            self._settle.stop()
        elif state == QTextToSpeech.State.Error:
            if self._in_say:
                self._say_failed = True
            else:
                log.warning("radio voice failed: %s", self._tts.errorString())
                self._finish()
        elif state == QTextToSpeech.State.Ready and not self._in_say:
            if self._started:
                self._finish()
            else:
                # Either the late end of the call this one replaced (Speaking follows)
                # or this one's own end, on an engine that never said it began.
                self._settle.start()

    def _settled(self) -> None:
        if not self._speaking_now():
            self._finish()

    def _overdue(self) -> None:
        """The deadline: first that speech began, then that it ended."""
        if self._current is None:
            return
        if self._limit_ms and (self._started or self._speaking_now()):
            limit, self._limit_ms = self._limit_ms, 0
            self._deadline.start(limit)
            return
        log.warning("radio voice stuck on %s; moving on", self._current)
        done = self._current
        self.cancel()
        self.finished.emit(done)


def make_radio(speaker: QtSpeaker, on_change) -> RadioAudioManager:
    manager = RadioAudioManager(speaker=speaker, on_change=on_change, volume=0.9)
    speaker.finished.connect(manager.finished)
    return manager
