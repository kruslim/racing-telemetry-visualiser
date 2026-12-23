"""The radio's voice: QTextToSpeech (Windows WinRT/SAPI) behind the audio rules.

``QtSpeaker`` is the speaker ``RadioAudioManager`` drives: it picks a voice per
agent from ``/pitwall/tts`` (the same per-agent lang/rate/pitch the web radio
uses), and tells the manager when an utterance ends. With no speech engine the
radio is shown, not spoken, and the window says so.
"""

from __future__ import annotations

import logging

from PySide6.QtCore import QLocale, QObject, QTimer, Signal
from PySide6.QtWidgets import QApplication

from .model.audio_queue import RadioAudioManager

log = logging.getLogger(__name__)

# The watchdog's time for one utterance: well over normal speech (~15 chars/s).
MIN_UTTERANCE_S = 8.0
WATCHDOG_S_PER_CHAR = 0.25

NO_ENGINE = "No speech engine on this system: the radio is shown, not spoken."


class QtSpeaker(QObject):
    """Speaks one message at a time and reports when it is done."""

    finished = Signal(str)

    def __init__(self, engine: str | None = None, parent: QObject | None = None):
        super().__init__(parent)
        self.voices: dict = {}
        self.available = False
        self.reason = NO_ENGINE
        self._current: str | None = None
        self._started = False
        self._voice_list: list | None = None
        self._tts = None
        try:
            from PySide6.QtTextToSpeech import QTextToSpeech

            engines = QTextToSpeech.availableEngines()
            real = [e for e in engines if e != "mock"]
            if engine is None:
                engine = "winrt" if "winrt" in real else (real[0] if real else None)
            if engine:
                self._tts = QTextToSpeech(engine, self)
                self._tts.stateChanged.connect(self._state)
                self.available = True
                self.reason = ""
        except Exception:  # noqa: BLE001 - no speech module means a silent radio
            self._tts = None

    def set_voices(self, voices: dict) -> None:
        self.voices = voices or {}

    def _all_voices(self) -> list:
        """Every voice the engine has, in every locale (looked up once).

        ``availableVoices()`` only lists the current locale's voices. The C++
        ``findVoices`` template that searches the rest is not bound in PySide6, so
        this uses ``allVoices(None)`` (Qt 6.6+) or, failing that, walks the locales.
        """
        if self._voice_list is not None:
            return self._voice_list
        voices: list = []
        try:
            voices = list(self._tts.allVoices(None))
        except (AttributeError, TypeError):
            original = self._tts.locale()
            try:
                for locale in self._tts.availableLocales():
                    self._tts.setLocale(locale)
                    voices.extend(v for v in self._tts.availableVoices() if v not in voices)
            finally:
                self._tts.setLocale(original)
        if not voices:
            voices = list(self._tts.availableVoices())
        self._voice_list = voices
        return voices

    def _voice_for(self, agent: str):
        spec = self.voices.get(agent) or {}
        if not self._tts:
            return None, spec
        hints = [h.lower() for h in spec.get("browser_hints") or [] if h]
        lang = (spec.get("lang") or "").replace("-", "_")
        voices = self._all_voices()
        if lang:
            locale = QLocale(lang)
            same_lang = [v for v in voices if v.locale().language() == locale.language()]
            exact = [v for v in same_lang if v.locale().territory() == locale.territory()]
            # Hints pick a voice within the agent's language first, then anywhere.
            ordered = exact + [v for v in same_lang if v not in exact]
            ordered += [v for v in voices if v not in ordered]
        else:
            exact, same_lang, ordered = [], [], list(voices)
        for hint in hints:
            for voice in ordered:
                if hint in voice.name().lower():
                    return voice, spec
        if exact or same_lang:
            return (exact or same_lang)[0], spec
        return None, spec

    def speak(self, message: dict, volume: float = 1.0, cue: bool = False) -> None:
        self._current = message.get("message_id")
        self._started = False
        text = message.get("spoken_text") or ""
        if not self._tts or not text.strip():
            # Nothing to say it with: finish on the next turn of the event loop so
            # the queue still drains without re-entering the manager.
            self._finish_later(self._current or "")
            return
        try:
            voice, spec = self._voice_for(message.get("agent") or "")
            if voice is not None:
                self._tts.setVoice(voice)
            rate = float(spec.get("rate") or 1.0)
            pitch = float(spec.get("pitch") or 1.0)
            # Web Speech rate/pitch centre on 1.0; Qt's centre on 0.0 within [-1, 1].
            self._tts.setRate(max(-1.0, min(1.0, rate - 1.0)))
            self._tts.setPitch(max(-1.0, min(1.0, pitch - 1.0)))
            self._tts.setVolume(max(0.0, min(1.0, volume)))
            if cue:
                QApplication.beep()  # the transmit click ahead of a critical call
            self._tts.say(text)
        except Exception as exc:  # noqa: BLE001 - a bad voice must not stall the queue
            log.warning("radio voice failed, the call is shown only: %s", exc)
            self._finish_later(self._current or "")
            return
        # A watchdog so an engine that never reports Ready cannot stall the radio.
        current = self._current
        limit_ms = int(max(MIN_UTTERANCE_S, len(text) * WATCHDOG_S_PER_CHAR) * 1000)
        QTimer.singleShot(limit_ms, lambda: self._watchdog(current))

    def cancel(self) -> None:
        self._current = None
        self._started = False
        if self._tts:
            self._tts.stop()

    def _finish_later(self, done: str) -> None:
        QTimer.singleShot(0, lambda: self._finish(done))

    def _finish(self, done: str) -> None:
        if done and done == self._current:
            self._current = None
            self._started = False
        self.finished.emit(done)

    def _watchdog(self, message_id: str | None) -> None:
        if message_id and message_id == self._current:
            log.warning("radio voice never finished %s; moving on", message_id)
            self._finish(message_id)

    def _state(self, state) -> None:
        from PySide6.QtTextToSpeech import QTextToSpeech

        if not self._current:
            return
        if state == QTextToSpeech.State.Speaking:
            self._started = True
        elif state == QTextToSpeech.State.Error or (
            state == QTextToSpeech.State.Ready and self._started
        ):
            # Ready before this utterance began speaking is the stop() of the one it
            # replaced (some engines report it late): it must not end the new one.
            self._finish(self._current)


def make_radio(speaker: QtSpeaker, on_change) -> RadioAudioManager:
    manager = RadioAudioManager(speaker=speaker, on_change=on_change, volume=0.9)
    speaker.finished.connect(manager.finished)
    return manager
