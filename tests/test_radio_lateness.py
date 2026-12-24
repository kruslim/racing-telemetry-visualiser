"""What keeps a radio call from airing late: stalled calls, repair turns, queue order."""

from __future__ import annotations

import asyncio
import time

import pytest

from rtv.coaching.models import CornerLoss, TimeLoss
from rtv.pitwall.activity import ActivityLog
from rtv.pitwall.agents import STRATEGIST
from rtv.pitwall.agents.strategist import PitCall
from rtv.pitwall.framework import (
    DETAIL_WITHHELD,
    AgentRuntime,
    EventRef,
    RadioMessage,
    RadioPriority,
    fit_spoken,
)
from rtv.pitwall.orchestrator import PitwallOrchestrator
from rtv.pitwall.provider import KimiProvider, ProviderResponse, ScriptedProvider
from rtv.pitwall.questions import answer_time_loss
from rtv.pitwall.radio import RadioFeed
from rtv.racestate.engine import RaceStateEngine
from rtv.racestate.models import EventType, RaceEvent, RaceState, Severity

KW = {"agent": "a", "model": "m", "messages": [], "tools": []}


def _answer(spoken="Stay out, no stop needed.", detail="No stop.", **extra) -> PitCall:
    return PitCall(
        priority=RadioPriority.INFO, spoken_text=spoken, detail_text=detail,
        **{"recommendation": "stay_out", "confidence": "high", "rationale": "", "risks": [],
           **extra},
    )


def _ok(text: str) -> ProviderResponse:
    return ProviderResponse(output=_answer(text))


class _Timed:
    """Each call waits its delay, then returns its answer or raises it."""

    def __init__(self, *plan) -> None:
        self.plan = plan
        self.started = 0
        self.cancelled = 0

    async def complete(self, **_):
        delay, result = self.plan[self.started]
        self.started += 1
        try:
            await asyncio.sleep(delay)
        except asyncio.CancelledError:
            self.cancelled += 1
            raise
        if isinstance(result, Exception):
            raise result
        return result


def _runtime(provider, **kw) -> AgentRuntime:
    return AgentRuntime(STRATEGIST, provider, retry_backoff_s=0.0, **kw)


# ---- stalled calls ---------------------------------------------------------
async def test_a_stalled_call_is_sent_again_and_the_first_answer_wins():
    provider = _Timed((30.0, _ok("first")), (0.01, _ok("second")))
    runtime = _runtime(provider, hedge_after_s=0.02)
    started = time.perf_counter()
    response = await runtime._complete(**KW)
    assert response.output.spoken_text == "second"
    assert time.perf_counter() - started < 5.0
    assert (provider.started, provider.cancelled) == (2, 1)  # the stalled one is not left running
    assert (runtime.turns, runtime.hedges) == (2, 1)  # both are billable


async def test_a_call_that_answers_in_time_is_sent_once():
    provider = _Timed((0.0, _ok("first")))
    runtime = _runtime(provider, hedge_after_s=5.0)
    assert (await runtime._complete(**KW)).output.spoken_text == "first"
    assert (provider.started, runtime.turns, runtime.hedges) == (1, 1, 0)


@pytest.mark.parametrize("second", [RuntimeError("429"), ProviderResponse(malformed="markup")])
async def test_an_unusable_second_answer_does_not_beat_the_first(second):
    provider = _Timed((0.1, _ok("first")), (0.0, second))
    runtime = _runtime(provider, hedge_after_s=0.02)
    assert (await runtime._complete(**KW)).output.spoken_text == "first"


async def test_when_both_fail_the_error_reaches_the_runtimes_own_retry():
    provider = _Timed((0.05, RuntimeError("a")), (0.0, RuntimeError("b")))
    with pytest.raises(RuntimeError):
        await _runtime(provider, hedge_after_s=0.02)._complete(**KW)


async def test_cancelling_the_run_cancels_both_calls():
    provider = _Timed((30.0, _ok("first")), (30.0, _ok("second")))
    task = asyncio.create_task(_runtime(provider, hedge_after_s=0.01)._complete(**KW))
    while provider.started < 2:
        await asyncio.sleep(0.005)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert provider.cancelled == 2


def test_the_pitwall_client_does_not_retry_behind_the_runtimes_back(monkeypatch):
    seen = {}

    class _Client:
        def with_options(self, **options):
            seen.update(options)
            return self

    monkeypatch.setattr("rtv.llm.build_client", lambda: _Client())
    KimiProvider()
    assert seen == {}  # the post-session layers keep the SDK's defaults
    KimiProvider(max_retries=0, timeout_s=60.0)
    assert seen == {"max_retries": 0, "timeout": 60.0}


# ---- repair turns ----------------------------------------------------------
def _event() -> RaceEvent:
    return RaceEvent(
        event_type=EventType.PIT_WINDOW_OPEN, tick=1, session_time=1.0, lap=1,
        severity=Severity.ADVISORY, payload={"latest_lap": 14},
    )


async def _run(*answers: PitCall):
    provider = ScriptedProvider(lambda call_index, **_: answers[call_index])
    message = await _runtime(provider).invoke(_event(), RaceState())
    return message, len(provider.calls)


async def test_a_bad_figure_in_the_detail_costs_the_sentence_not_a_second_call():
    message, calls = await _run(
        _answer(detail="The window closes on lap 14. Tyres lose 8.77 s a lap. Stay out.")
    )
    assert calls == 1
    assert message.detail_text == "The window closes on lap 14. Stay out."
    assert message.spoken_text == "Stay out, no stop needed."
    assert message.grounded and not message.refused


async def test_detail_with_nothing_traceable_says_so():
    message, calls = await _run(_answer(detail="Tyres lose 8.77 s a lap."))
    assert (calls, message.detail_text) == (1, DETAIL_WITHHELD)


@pytest.mark.parametrize(
    "bad",
    [
        _answer("We lose 8.77 seconds a lap.", "Tyres lose 8.77 s a lap."),
        _answer(detail="Tyres lose 8.77 s a lap.", target_lap=77),
    ],
)
async def test_a_bad_figure_in_the_call_or_payload_still_gets_the_repair_turn(bad):
    message, calls = await _run(bad, _answer())
    assert calls == 2
    assert message.grounded and message.detail_text == "No stop."


async def test_a_long_call_ends_at_a_sentence_without_a_second_call():
    lead = "Stay out, no stop needed, the fuel gets us there."
    message, calls = await _run(_answer(f"{lead} {' '.join(['steady'] * 30)}."))
    assert (calls, message.spoken_text) == (1, lead)


def test_fit_spoken():
    assert fit_spoken("One two. Three four.", 25) == "One two. Three four."
    assert fit_spoken("One two three. Four five six.", 4) == "One two three."
    assert fit_spoken("one two three four five six seven", 4) is None


# ---- queue order -----------------------------------------------------------
def _message(name: str, *, max_age: float | None, at: float = 100.0, **kw) -> RadioMessage:
    return RadioMessage(
        **{
            "agent": name, "priority": RadioPriority.ADVISORY, "spoken_text": name,
            "detail_text": "", "subject": name, "session_time": at,
            "computed_at_session_time": at, "max_age_s": max_age,
            "event_ref": EventRef(event_type="x", key=name, tick=1, session_time=at), **kw,
        }
    )


def test_the_drivers_answer_then_the_soonest_to_go_stale_goes_first():
    feed = RadioFeed()
    feed.publish(_message("notice", max_age=None))
    feed.publish(_message("coach", max_age=30.0))
    feed.publish(_message("engineer", max_age=20.0))
    feed.publish(_message("incident", max_age=5.0, at=110.0))
    feed.publish(_message("answer", max_age=30.0, in_reply_to="q1"))
    feed.publish(_message("box", max_age=30.0, priority=RadioPriority.CRITICAL))
    assert [m.agent for m in feed.flush()] == [
        "box", "answer", "incident", "engineer", "coach", "notice",
    ]


# ---- the driver's question ---------------------------------------------------
async def test_a_question_is_answered_beside_the_agents_routine_run():
    """The strategist is mid-run and every slot is taken: the driver still gets an answer."""
    release = asyncio.Event()

    class _Provider:
        async def complete(self, *, messages, **_):
            if "driver_question" in str(messages):
                return _ok("No stop needed.")
            await release.wait()
            return _ok("Window is open.")

    engine = RaceStateEngine()
    log = ActivityLog()
    orch = PitwallOrchestrator(
        engine, _Provider(), [STRATEGIST], max_inflight=1, clock=None, activity=log
    )
    await orch.start()
    try:
        orch.dispatch(_event(), RaceState())
        while "strategist" not in orch._busy:
            await asyncio.sleep(0.005)
        question = RaceEvent(
            event_type=EventType.DRIVER_QUESTION, tick=2, session_time=2.0, lap=1,
            severity=Severity.ADVISORY,
            payload={"text": "Do we stop?", "owner": "strategist", "question_id": "q1"},
        )
        assert orch.dispatch(question, RaceState()) == ["strategist"]
        async with asyncio.timeout(5):
            while not orch.feed.history():
                await asyncio.sleep(0.005)
        [answer] = orch.feed.history()
        assert (answer.in_reply_to, answer.spoken_text) == ("q1", "No stop needed.")
        release.set()
        async with asyncio.timeout(10):
            while len([r for r in log.history() if r["kind"] == "run_end"]) < 2:
                await asyncio.sleep(0.005)
    finally:
        await orch.stop()
    # Two overlapping runs of one agent: each keeps its own id, trigger and count.
    starts = {r["run_id"]: r["event_key"] for r in log.history() if r["kind"] == "run_start"}
    ends = {r["run_id"]: r for r in log.history() if r["kind"] == "run_end"}
    assert len(starts) == 2 and {k: r["event_key"] for k, r in ends.items()} == starts
    assert [r["data"]["turns"] for r in ends.values()] == [1, 1]


def test_the_time_loss_answer_places_an_unnamed_corner():
    """#80 and #81 merged side by side: the answer crashed on a corner's neighbour."""
    call = answer_time_loss(
        TimeLoss(
            ref_lap=4, laps=[5, 6],
            corners=[CornerLoss("T3", None, 0.3, [0.3, 0.3], near="after Honda corner")],
            net_s=0.3,
        )
    )
    assert "the corner after Honda corner" in call.spoken_text
