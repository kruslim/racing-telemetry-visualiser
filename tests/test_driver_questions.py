"""C1: the driver asks the pitwall a question and gets an answer.

Covers the keyword router (:func:`rtv.pitwall.questions.route_question`), the
template answers read from the engine state, the honest "no data" answers, the
orchestrator path (transcript, ``driver_question`` event, answer ``in_reply_to``),
an agent-answered question driven by a scripted model, and the template-only
mount that answers lookups with no LLM key. All offline.
"""

from __future__ import annotations

import asyncio
import re
import time

import pytest
from evals.pitwall_cases import QUESTIONS, _end_of_scenario_state

from rtv.coaching.models import CornerLoss, TimeLoss
from rtv.pitwall.agents import AGENT_REGISTRY, COACH, STRATEGIST
from rtv.pitwall.agents.strategist import PitCall
from rtv.pitwall.framework import RadioPriority
from rtv.pitwall.orchestrator import PitwallOrchestrator, _holds_slot
from rtv.pitwall.provider import ScriptedProvider
from rtv.pitwall.questions import (
    FINDINGS_INTENTS,
    LOOKUPS,
    TIME_LOSS_MIN_S,
    QuestionCaller,
    answer_lookup,
    answer_time_loss,
    lap_time,
    route_question,
)
from rtv.pitwall.radio import RadioFeed
from rtv.pitwall.validator import MAX_SPOKEN_WORDS
from rtv.racestate import RaceStateEngine
from rtv.racestate.models import EventType, RaceEvent, RaceState, Severity

# --------------------------------------------------------------------------
# the router
# --------------------------------------------------------------------------
#: (question, owner, intent) -- intent None means the owning agent answers.
ROUTES = [
    # fuel lookups
    ("How many laps of fuel do I have?", "strategist", "fuel_laps"),
    ("fuel?", "strategist", "fuel_laps"),
    ("How much fuel is left", "strategist", "fuel_laps"),
    ("Do I have enough fuel to finish?", "strategist", "fuel_laps"),
    ("what's the fuel situation", "strategist", "fuel_laps"),
    # strategy, judgement
    ("Should I save fuel?", "strategist", None),
    ("Should I box this lap?", "strategist", None),
    ("What's the plan for our stop?", "strategist", None),
    ("Is the undercut on?", "strategist", None),
    ("Do we pit under this yellow?", "strategist", None),
    # laps to go
    ("How many laps to go?", "strategist", "laps_to_go"),
    ("laps left?", "strategist", "laps_to_go"),
    ("How much time is left", "strategist", "laps_to_go"),
    # tyres and the car
    ("Tyre temps?", "vehicle_engineer", "tyre_temps"),
    ("What are my tire temperatures", "vehicle_engineer", "tyre_temps"),
    ("How hot are the tyres", "vehicle_engineer", "tyre_temps"),
    ("How are the tyres holding up?", "vehicle_engineer", None),
    ("Why are my fronts overheating?", "vehicle_engineer", None),
    ("Is there any damage on the car?", "vehicle_engineer", None),
    ("Oil temp looks high, is the engine ok?", "vehicle_engineer", None),
    ("What are the pressures doing", "vehicle_engineer", None),
    ("The car is understeering a lot", "vehicle_engineer", None),
    # gaps and traffic
    ("What's the gap ahead?", "spotter", "gap_ahead"),
    ("gap to the car in front", "spotter", "gap_ahead"),
    ("How far is the car ahead", "spotter", "gap_ahead"),
    ("Who's ahead?", "spotter", "gap_ahead"),
    ("Gap behind?", "spotter", "gap_behind"),
    ("How close is the car behind me", "spotter", "gap_behind"),
    ("who is behind", "spotter", "gap_behind"),
    ("Is the car behind closing?", "spotter", None),
    ("Any traffic coming up?", "spotter", None),
    ("Anyone close enough to attack me?", "spotter", None),
    ("Blue flags?", "spotter", None),
    # position
    ("What position am I in?", "spotter", "position"),
    ("what place am I", "spotter", "position"),
    # lap times
    ("What was my last lap?", "coach", "last_lap"),
    ("lap time?", "coach", "last_lap"),
    ("What's my best lap", "coach", "best_lap"),
    ("fastest lap so far?", "coach", "best_lap"),
    # driving
    ("Where am I losing time?", "coach", "time_loss"),
    ("where am i losing the most time", "coach", "time_loss"),
    ("Where can I find some time?", "coach", "time_loss"),
    ("Where's the time going?", "coach", "time_loss"),
    ("Which corner am I losing in?", "coach", "time_loss"),
    ("Where am I losing lap time right now?", "coach", "time_loss"),
    ("Where am I losing it?", "coach", "time_loss"),
    ("Where am I losing time compared to my best lap?", "coach", "time_loss"),
    ("What's my worst corner?", "coach", "time_loss"),
    ("Where am I losing time in T2?", "coach", None),
    # A named place, a sector or another car is not the whole lap against the best one.
    ("Where am I losing time in Honda corner?", "coach", None),
    ("Where am I losing time in sector two?", "coach", None),
    ("Where am I losing time to the car ahead?", "spotter", None),
    ("Why am I losing time?", "coach", None),
    ("How do I take Eau Rouge faster?", "coach", None),
    ("Am I braking too late into T1?", "coach", None),
    ("Why was that last lap slow?", "coach", None),
    ("How's my line through Pouhon", "coach", None),
    # race control (stage 09)
    ("How many incidents do I have?", "race_control", "incidents"),
    ("incident count?", "race_control", "incidents"),
    ("Do I need to serve this penalty now?", "race_control", None),
    ("Is that a black flag?", "race_control", None),
    ("Am I close to a drive through for track limits?", "race_control", None),
    # nothing matched: the strategist, flagged unmatched
    ("hello?", "strategist", None),
]


@pytest.mark.parametrize(("text", "owner", "intent"), ROUTES, ids=[r[0] for r in ROUTES])
def test_the_router_sends_each_question_to_its_owner(text, owner, intent):
    route = route_question(text)
    assert (route.owner, route.intent) == (owner, intent)


def test_the_router_table_is_big_enough_and_covers_every_lookup_and_owner():
    assert len(ROUTES) >= 40
    assert {i for _, _, i in ROUTES if i} == set(LOOKUPS) | FINDINGS_INTENTS
    assert {o for _, o, _ in ROUTES} == {spec.name for spec in AGENT_REGISTRY}


def test_an_unmatched_question_is_flagged():
    assert route_question("hello?").matched is False
    assert route_question("gap ahead?").matched is True


def test_the_eval_questions_need_their_agent():
    for agent, text in QUESTIONS.items():
        route = route_question(text)
        assert (route.owner, route.intent) == (agent, None), text


# --------------------------------------------------------------------------
# template answers from the engine state
# --------------------------------------------------------------------------
@pytest.fixture(scope="module")
def state() -> RaceState:
    """The scripted race's last state: a field of 8 with gaps, fuel and tyres."""
    return _end_of_scenario_state()


def _figures(text: str) -> list[float]:
    return [float(x) for x in re.findall(r"\d+(?:\.\d+)?", text)]


def test_fuel_answer_matches_the_engine(state):
    call = answer_lookup("fuel_laps", state)
    assert _figures(call.spoken_text) == [
        round(state.fuel.laps_remaining, 1),
        round(abs(state.fuel.margin_laps), 1),
    ]
    assert ("spare" in call.spoken_text) == (state.fuel.margin_laps >= 0)


@pytest.mark.parametrize("side", ["ahead", "behind"])
def test_gap_answers_match_the_engine(state, side):
    car = next(c for c in state.standings.cars if c.is_player)
    gap = car.gap_ahead if side == "ahead" else car.gap_behind
    other = car.position - 1 if side == "ahead" else car.position + 1
    call = answer_lookup(f"gap_{side}", state)
    assert call.spoken_text == f"P{other} is {gap:.1f} {side}."
    assert call.data["gap"] == gap


def test_position_laps_and_lap_time_answers_match_the_engine(state):
    field = len([c for c in state.standings.cars if c.position])
    assert answer_lookup("position", state).spoken_text == f"P{state.player.position} of {field}."
    assert (
        answer_lookup("laps_to_go", state).spoken_text
        == f"{state.session.laps_remaining} laps to go."
    )
    assert answer_lookup("last_lap", state).spoken_text == (
        f"Last lap {lap_time(state.player.last_lap_time)}."
    )
    assert answer_lookup("best_lap", state).spoken_text == (
        f"Best lap {lap_time(state.player.best_lap_time)}."
    )


def test_tyre_answer_matches_the_engine(state):
    t = state.tyres.temps
    assert answer_lookup("tyre_temps", state).spoken_text == (
        f"Fronts {t['LF']:.0f} and {t['RF']:.0f}, rears {t['LR']:.0f} and {t['RR']:.0f}."
    )


def test_lap_times_read_as_a_driver_says_them():
    assert lap_time(138.42) == "2:18.4"
    assert lap_time(59.96) == "1:00.0"
    assert lap_time(58.3) == "58.3"


@pytest.mark.parametrize("intent", sorted(LOOKUPS))
def test_no_data_gets_an_honest_answer_with_no_figure(intent):
    call = answer_lookup(intent, RaceState())
    assert call.data.get("no_data") is True
    assert not re.search(r"\d", call.spoken_text), call.spoken_text
    assert call.spoken_text.startswith("No ")


def test_an_ibt_replay_without_field_data_says_so(state):
    no_field = state.model_copy(deep=True)
    no_field.capabilities.standings = False
    for side in ("ahead", "behind"):
        call = answer_lookup(f"gap_{side}", no_field)
        assert call.data["no_data"] is True
        assert "No gap data" in call.spoken_text


def test_a_leader_is_told_nobody_is_ahead(state):
    leading = state.model_copy(deep=True)
    car = next(c for c in leading.standings.cars if c.is_player)
    car.position = 1
    assert answer_lookup("gap_ahead", leading).spoken_text == "You're leading, nobody ahead."


# --------------------------------------------------------------------------
# the orchestrator: transcript, event, answer
# --------------------------------------------------------------------------
def _engine(state: RaceState) -> RaceStateEngine:
    engine = RaceStateEngine(source="replay")
    engine._state = state.model_copy(deep=True)  # noqa: SLF001 - a fixed race for the test
    return engine


def _no_model(**_):
    raise AssertionError("a template answer must never reach the model")


def _orch(engine, agents=(), handler=_no_model, **kw) -> PitwallOrchestrator:
    return PitwallOrchestrator(
        engine, ScriptedProvider(handler), list(agents), feed=RadioFeed(), clock=None, **kw
    )


def _pending(orch) -> list:
    return [m for m in orch.feed.pending() if m.agent != "driver"]


def test_a_lookup_is_answered_at_once_with_no_model(state):
    engine = _engine(state)
    orch = _orch(engine, agents=[STRATEGIST])
    transcript = orch.ask("How many laps of fuel?", source="text")

    assert transcript.agent == "driver" and transcript.speak is False
    assert transcript.data["question"] == {
        "owner": "strategist", "intent": "fuel_laps", "matched": True, "answered_by": "template",
    }
    event = engine.bus.history()[-1]
    assert event.event_type is EventType.DRIVER_QUESTION
    assert event.payload["question_id"] == transcript.message_id
    assert event.payload["text"] == "How many laps of fuel?"

    [answer] = _pending(orch)
    assert answer.agent == "strategist"
    assert answer.source == "template"
    assert answer.in_reply_to == transcript.message_id
    assert answer.subject == f"answer:{transcript.message_id}"
    assert answer.priority is RadioPriority.ADVISORY
    assert answer.spoken_text == answer_lookup("fuel_laps", state).spoken_text
    assert orch.runtimes["strategist"].turns == 0


def test_a_question_with_no_agent_to_answer_gets_an_honest_reply(state):
    orch = _orch(_engine(state))  # template-only: no agents at all
    transcript = orch.ask("Where am I losing time?")
    [reply] = _pending(orch)
    assert reply.agent == "pitwall"
    assert reply.in_reply_to == transcript.message_id
    assert reply.data["unanswered"] == "no_agent"
    assert reply.spoken_text == "No coach on the pitwall to answer that."


def test_with_the_kill_switch_off_the_reply_is_shown_not_spoken(state):
    orch = _orch(_engine(state), agents=[STRATEGIST], enabled=False)
    orch.ask("fuel?")
    reply = next(m for m in orch.feed.history(10) if m.agent == "pitwall")
    assert reply.speak is False
    assert reply.data["unanswered"] == "disabled"


def test_a_queued_question_is_not_displaced_by_a_detector_event():
    question = RaceEvent(
        event_type=EventType.DRIVER_QUESTION, tick=1, session_time=1.0,
        severity=Severity.ADVISORY, payload={"owner": "strategist"},
    )
    lap = RaceEvent(event_type=EventType.LAP_COMPLETED, tick=2, session_time=2.0)
    flag = RaceEvent(
        event_type=EventType.FLAG_CHANGE, tick=2, session_time=2.0, severity=Severity.CRITICAL
    )
    assert _holds_slot(question, lap)
    assert not _holds_slot(question, flag)
    assert not _holds_slot(question, question.model_copy())


# --------------------------------------------------------------------------
# an agent answers, through the validator, tied to the question
# --------------------------------------------------------------------------
def _plan(**_) -> PitCall:
    return PitCall(
        priority=RadioPriority.ADVISORY,
        spoken_text="We stop in the window, fuel only.",
        detail_text="Stop plan from get_fuel_projection.",
        recommendation="stay_out",
        confidence="high",
        rationale="No figures asserted.",
    )


def test_the_owning_agent_answers_a_judgement_question(state):
    engine = _engine(state)
    seen: list[dict] = []

    def handler(**kw):
        seen.append(kw)
        return _plan()

    orch = _orch(engine, agents=[STRATEGIST], handler=handler)
    transcript = orch.ask("What's the plan for our stop?")
    assert _pending(orch) == []  # no template, no "unanswered" reply
    event = engine.bus.history()[-1]
    assert event.payload["intent"] is None

    [answer] = asyncio.run(orch.handle_event(event))
    assert answer.agent == "strategist"
    assert answer.source == "model"
    assert answer.grounded is True
    assert answer.in_reply_to == transcript.message_id
    assert answer.subject == f"answer:{transcript.message_id}"
    prompt = str(seen[0]["messages"][0]["content"])
    assert 'THE DRIVER ASKED: "What\'s the plan for our stop?"' in prompt


def test_every_agent_declares_a_question_trigger_for_its_own_questions(state):
    for spec in AGENT_REGISTRY:
        [trigger] = [t for t in spec.triggers if t.event_type == "driver_question"]
        mine = RaceEvent(
            event_type=EventType.DRIVER_QUESTION, tick=1, session_time=1.0,
            payload={"owner": spec.name, "intent": None},
        )
        other = mine.model_copy(update={"payload": {"owner": "nobody", "intent": None}})
        lookup = mine.model_copy(update={"payload": {"owner": spec.name, "intent": "fuel_laps"}})
        assert trigger.matches(mine, state)
        assert not trigger.matches(other, state)
        assert not trigger.matches(lookup, state)
        assert trigger.cooldown_s == 0.0


# --------------------------------------------------------------------------
# no LLM key: templates still answer
# --------------------------------------------------------------------------
def test_without_a_key_the_template_callers_still_mount(monkeypatch):
    for var in ("KIMI_CODE_API_KEY", "KIMI_API_KEY", "ANTHROPIC_API_KEY"):
        monkeypatch.delenv(var, raising=False)
    from rtv.config import Settings
    from rtv.services import build_pitwall

    settings = Settings(_env_file=None, pitwall_agents=True)
    orch = build_pitwall(RaceStateEngine(source="replay"), settings)
    assert orch is not None
    assert orch.runtimes == {}
    assert orch.status()["agents_mounted"] is False
    agents = {c.agent for c in orch.callers}
    assert "spotter" in agents
    assert any(isinstance(c, QuestionCaller) for c in orch.callers)


def test_without_a_key_the_api_answers_a_lookup(tmp_path, monkeypatch):
    monkeypatch.setenv("RTV_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("RTV_AUTOSTART_LIVE", "false")
    monkeypatch.setenv("RTV_PITWALL", "true")
    monkeypatch.setenv("RTV_PITWALL_AGENTS", "true")
    for var in ("KIMI_CODE_API_KEY", "KIMI_API_KEY", "ANTHROPIC_API_KEY"):
        monkeypatch.setenv(var, "")
    from rtv.config import get_settings

    get_settings.cache_clear()
    from fastapi.testclient import TestClient

    from rtv.main import create_app

    try:
        with TestClient(create_app()) as client:
            status = client.get("/api/v1/pitwall/status").json()
            assert status["available"] is True and status["agents_mounted"] is False
            body = client.post(
                "/api/v1/pitwall/driver-message", json={"text": "gap behind?", "source": "text"}
            ).json()
            assert body["question"]["intent"] == "gap_behind"
            qid = body["message"]["message_id"]
            answer = None
            for _ in range(50):  # the running pump answers it
                radio = client.get("/api/v1/pitwall/radio", params={"limit": 20}).json()
                found = [
                    m for m in radio["messages"] + radio["pending"] if m.get("in_reply_to") == qid
                ]
                if found:
                    answer = found[0]
                    break
                time.sleep(0.05)
            assert answer is not None, "no answer to the question"
            assert answer["agent"] == "spotter"
            assert answer["source"] == "template"
            # A fresh store has no race: the honest answer, not a number.
            assert answer["data"]["no_data"] is True
    finally:
        get_settings.cache_clear()


# --------------------------------------------------------------------------
# "where am I losing time?": answered from the Layer-1 lap analysis
# --------------------------------------------------------------------------
def _loss(**kw) -> TimeLoss:
    """A Phillip Island shaped answer: three laps against best lap 4."""
    base = dict(
        ref_lap=4,
        laps=[3, 5, 6],
        corners=[
            CornerLoss("T5", "MG Corner", 0.137, [0.30, 0.02, 0.137],
                       "Full throttle 12 m later than ref", 6),
            CornerLoss("T2", "Honda corner", 0.09, [0.09, 0.09, 0.1], "Brake point 23 m late", 5),
            CornerLoss("T1", None, -0.15, [-0.15, -0.1, -0.2]),
        ],
        net_s=0.29,
        elsewhere_s=0.05,
    )
    return TimeLoss(**{**base, **kw})


def test_time_loss_names_the_corner_that_keeps_costing_and_why():
    call = answer_time_loss(_loss())
    assert call.spoken_text == (
        "Worst corner is MG Corner, 0.14 s a lap over three laps. Full throttle 12 m later "
        "than your best. Then Honda corner, 0.09."
    )
    assert "3, 5, 6 against best lap 4" in call.detail_text
    assert "lap 6: Full throttle 12 m later than ref" in call.detail_text
    assert call.data["basis"] == "layer1_time_loss"
    assert [c["label"] for c in call.data["corners"]] == ["T5", "T2", "T1"]


def test_time_loss_says_when_more_goes_between_the_corners():
    call = answer_time_loss(_loss(elsewhere_s=0.4))
    assert call.spoken_text.endswith("You lose more between corners, 0.40.")
    assert "Honda" not in call.spoken_text


def test_time_loss_with_no_corner_to_blame_still_tells_the_truth():
    flat = [CornerLoss("T1", "Honda corner", TIME_LOSS_MIN_S / 2, [0.02, 0.03, 0.025])]
    assert answer_time_loss(_loss(corners=flat, elsewhere_s=0.32)).spoken_text == (
        "No one corner stands out. You lose 0.32 s a lap between the corners over three laps."
    )
    assert answer_time_loss(_loss(corners=flat, net_s=0.08)).spoken_text == (
        "No one corner stands out. You're 0.08 s a lap off your best over three laps."
    )
    assert "too far off your best" in answer_time_loss(_loss(laps=[], corners=[])).spoken_text


def test_time_loss_on_a_single_lap_does_not_claim_a_habit():
    call = answer_time_loss(_loss(laps=[3]))
    assert call.spoken_text.startswith("Worst corner is MG Corner, 0.14 s down on your best lap.")


def test_time_loss_stays_inside_the_radio_word_limit():
    long = [
        CornerLoss(
            "T4", "Curva do Sol Nascente", 0.3, [0.3], "Apex in gear 1 - reference used 2", 3
        ),
        CornerLoss("T5", "Curva do Laranjinha", 0.2, [0.2]),
    ]
    call = answer_time_loss(_loss(corners=long))
    assert len(call.spoken_text.split()) <= MAX_SPOKEN_WORDS
    assert "your best used 2" in call.spoken_text


class _Coaching:
    def __init__(self, result):
        self.result = result
        self.calls: list[str] = []

    def time_loss(self, session_id, *, before_lap=None):
        self.calls.append((session_id, before_lap))
        if isinstance(self.result, Exception):
            raise self.result
        return self.result


def _time_loss_engine(state):
    engine = _engine(state)
    engine._state.session.session_id = "pi-f4"  # noqa: SLF001
    return engine


def _time_loss_orch(state, result, agents=(COACH,)):
    return _orch(
        _time_loss_engine(state),
        agents=list(agents),
        tool_extras={"coaching": _Coaching(result), "repo": object()},
    )


def test_the_coach_answers_where_am_i_losing_time_at_once_with_no_model(state):
    orch = _time_loss_orch(state, _loss())
    transcript = orch.ask("Where am I losing time?")
    assert transcript.data["question"]["intent"] == "time_loss"
    [answer] = _pending(orch)
    assert answer.agent == "coach" and answer.source == "template"
    assert answer.in_reply_to == transcript.message_id
    assert answer.spoken_text.startswith("Worst corner is MG Corner, 0.14 s")
    assert orch.runtimes["coach"].turns == 0
    # Only laps driven so far: a replayed session already holds the rest of the race.
    assert set(orch.tool_extras["coaching"].calls) == {("pi-f4", state.player.lap)}
    assert state.player.lap


def test_the_slow_part_runs_before_the_event_is_published(state):
    """`ask` is called off the event loop; the pump's template then finds it cached."""
    orch = _time_loss_orch(state, _loss())
    seen = []
    orch.engine.bus.publish = lambda event: seen.append(list(orch.tool_extras["coaching"].calls))
    orch.ask("Where am I losing time?")
    assert seen == [[("pi-f4", state.player.lap)]]


def test_with_too_few_laps_the_coach_agent_takes_the_question(state):
    orch = _time_loss_orch(state, None)
    orch.ask("Where am I losing time?")
    assert _pending(orch) == []  # no template answer and no "unanswered" reply
    event = orch.engine.bus.history()[-1]
    assert event.payload["intent"] == "time_loss"  # the journal keeps what was routed
    assert orch.dispatch(event) == ["coach"]


@pytest.mark.parametrize(
    ("result", "reason", "spoken"),
    [
        (None, "few_laps", "Not enough clean laps to compare yet"),
        (FileNotFoundError("no telemetry"), "no_agent", "No coach on the pitwall"),
        (_loss(corners=[]), "no_agent", "No coach on the pitwall"),
    ],
    ids=["few laps", "no telemetry", "no corners"],
)
def test_with_no_coach_either_the_reply_gives_the_real_reason(state, result, reason, spoken):
    orch = _time_loss_orch(state, result, agents=())
    orch.ask("Where am I losing time?")
    [reply] = _pending(orch)
    assert reply.data["unanswered"] == reason
    assert reply.spoken_text.startswith(spoken)


def test_without_a_key_the_template_mount_answers_where_am_i_losing_time(state, monkeypatch):
    for var in ("KIMI_CODE_API_KEY", "KIMI_API_KEY", "ANTHROPIC_API_KEY"):
        monkeypatch.delenv(var, raising=False)
    from rtv.config import Settings
    from rtv.services import build_pitwall

    settings = Settings(_env_file=None, pitwall_agents=True)
    orch = build_pitwall(
        _time_loss_engine(state), settings, coaching=_Coaching(_loss()), repo=object()
    )
    orch.ask("Where am I losing time?")
    [answer] = _pending(orch)
    assert answer.agent == "coach"
    assert answer.data["basis"] == "layer1_time_loss"
