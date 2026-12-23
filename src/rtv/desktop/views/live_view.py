"""The Race screen: what matters right now, for a race live or replayed.

Layout (the "Race" board of the December 2026 redesign): banners and the replay bar,
the race header (lap, position, time left, last and best lap, flag), then two
columns. Left: the next action from the race plan, three status cards (fuel, tyres,
car), the watch list, the tower when there is field data, and the onboard camera.
Right: the pitwall (who is working on what, what aired and how late) and Ask.

Every block is built by ``model.race`` from deterministic data and the call model;
nothing on this screen is an agent's claim. The engineering panels (flow graph,
timeline, agent runs, status strip, plan table, strategy detail, raw telemetry,
event ticker) live in the Diagnostics drawer, in sections this view adds once it
sits in the main window. Painting is throttled to 10 Hz; socket frames only update
the stored state.
"""

from __future__ import annotations

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtWidgets import (
    QDialog,
    QHBoxLayout,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from ..model import activity
from ..model import race as rm
from ..model import session as session_model
from ..model import view_model as vm
from ..model.format import clock, humanise, integer, is_num, thousands
from ..model.radio import latest_strategist
from ..theme import tokens as t
from ..widgets.agents import FlowGraph, RunsWaterfall
from ..widgets.charts import LaneTimeline, TelemetryStrip
from ..widgets.common import Panel, label
from ..widgets.dialogs import QuotaDialog, agents_will_run
from ..widgets.live import (
    Banner,
    NextActionCard,
    RaceHeader,
    ReplayBar,
    StatusCard,
    StatusStrip,
    StrategyPanel,
    TickerStrip,
    TowerPanel,
    WatchPanel,
)
from ..widgets.live_onboard import LiveOnboardPanel
from ..widgets.plan import PlanPanel
from ..widgets.radio import RacePitwall
from .hub import Hub, bind_voice

RENDER_MS = 100
TIMELINE_S = 120.0
PITWALL_W = 460
PITWALL_MIN_W = 360


def _hscroll(widget: QWidget) -> QScrollArea:
    """A wide strip that scrolls sideways in the narrow drawer instead of widening it."""
    area = QScrollArea()
    area.setWidgetResizable(True)
    area.setFrameShape(QScrollArea.Shape.NoFrame)
    area.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
    area.setWidget(widget)
    area.setFixedHeight(widget.sizeHint().height() + 14)
    return area


class LiveView(QWidget):
    #: A call the driver clicked (``model.calls.Call``); the window opens it in Diagnostics.
    call_opened = Signal(object)

    def __init__(self, hub: Hub, parent: QWidget | None = None, *, reduced_motion: bool = False):
        super().__init__(parent)
        self.hub = hub
        self.setObjectName("root")
        self._dirty = True
        self._selected_run: str | None = None
        self._diagnostics_added = False

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)
        self.notice = Banner()
        self.budget = Banner()
        self.reconnect = Banner()
        self.replay = ReplayBar()
        self.header = RaceHeader()
        for w in (self.notice, self.budget, self.reconnect, self.replay, self.header):
            outer.addWidget(w)

        body = QHBoxLayout()
        body.setContentsMargins(24, 20, 24, 20)
        body.setSpacing(20)
        outer.addLayout(body, 1)

        # left: what to do, how the car is, what to watch
        left = QWidget()
        col = QVBoxLayout(left)
        col.setContentsMargins(0, 0, 8, 0)
        col.setSpacing(16)
        self.action = NextActionCard()
        col.addWidget(self.action)
        cards = QHBoxLayout()
        cards.setSpacing(14)
        self.fuel = StatusCard("FUEL")
        self.tyres = StatusCard("TYRES")
        self.car = StatusCard("CAR")
        for card in (self.fuel, self.tyres, self.car):
            cards.addWidget(card, 1)
        col.addLayout(cards)
        self.watch = WatchPanel()
        col.addWidget(self.watch)
        self.field_note = label("", "muted", wrap=True, size=13)
        col.addWidget(self.field_note)
        self.tower = TowerPanel()
        self.tower.on_toggle = self._mark
        self.tower.hide()
        col.addWidget(self.tower)
        # The onboard camera (live capture or a synced recording).
        self.onboard = LiveOnboardPanel()
        self.onboard.bind(
            hub.api, hub.now, on_notice=lambda m: self.notice.show_message(m, "info")
        )
        col.addWidget(self.onboard)
        col.addStretch(1)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.setWidget(left)
        body.addWidget(scroll, 3)

        # right: the pitwall at work, what aired, and Ask
        self.radio = RacePitwall()
        self.radio.setMinimumWidth(PITWALL_MIN_W)
        self.radio.setMaximumWidth(PITWALL_W)
        body.addWidget(self.radio, 1)

        self._build_engineering(reduced_motion)

        # wiring
        hub.state_changed.connect(self._mark)
        hub.status_changed.connect(self._on_status)
        hub.sessions_changed.connect(lambda: self.replay.set_sessions(hub.sessions))
        hub.feed_changed.connect(self._on_feed)
        hub.calls_changed.connect(self._mark)
        hub.on_air_changed.connect(
            lambda snap: self.radio.set_on_air(snap.get("speaking"), len(snap.get("queue") or []))
        )
        hub.activity_record.connect(self._on_activity)
        hub.activity_seeded.connect(self._mark)
        hub.event_added.connect(lambda _e: self._mark())
        hub.events_seeded.connect(self._mark)
        hub.radio_added.connect(lambda _m: self._mark())
        hub.radio_seeded.connect(self._mark)
        hub.telemetry_changed.connect(self._on_telemetry)
        hub.catalog_changed.connect(self.telemetry.set_catalog)
        hub.notice.connect(lambda d: self.notice.show_message(d, "error"))
        self.replay.start_replay.connect(self._start_replay)
        self.replay.stop_replay.connect(hub.stop_replay)
        self.replay.start_live.connect(hub.start_live)
        self.replay.stop_live.connect(hub.stop_live)
        self.radio.send_text.connect(self._send)
        self.radio.master_toggled.connect(lambda on: hub.radio.set_master_muted(not on))
        self.radio.call_clicked.connect(self._open_call)
        self.radio.open_pitwall.connect(self._open_pitwall)
        bind_voice(hub, self.radio, self._unheard)
        self.runs.run_clicked.connect(self._show_run)
        self.timeline.item_clicked.connect(self._timeline_item)
        if not hub.speaker.available:
            self.radio.set_speech_note(hub.speaker.reason)

        self._timer = QTimer(self)
        self._timer.setInterval(RENDER_MS)
        self._timer.timeout.connect(self._render)
        self._timer.start()
        self._on_feed(hub.feed_state)
        # Once in the main window, the engineering panels move to its Diagnostics drawer.
        QTimer.singleShot(0, self, self.attach_diagnostics)

    # ---- the engineering panels (Diagnostics) --------------------------
    def _build_engineering(self, reduced_motion: bool) -> None:
        # Held in a hidden box until the drawer takes them, so they never float.
        self._engineering = QWidget(self)
        self._engineering.hide()
        box = QVBoxLayout(self._engineering)
        self.status = StatusStrip()
        self.flow_panel = Panel("Pitwall at work")
        # The drawer is narrow: the legend wraps over two lines.
        for agents in (activity.AGENTS[:3], activity.AGENTS[3:]):
            legend = QHBoxLayout()
            legend.setSpacing(10)
            for agent in agents:
                legend.addWidget(
                    label(f"● {t.AGENT_LABEL[agent]}", color=t.agent_text(agent), size=11)
                )
            legend.addStretch(1)
            self.flow_panel.body.addLayout(legend)
        self.flow_panel.body.addWidget(
            label("┄ radio heard as context · red: failed or blocked", "muted", size=11)
        )
        self.flow = FlowGraph(reduced_motion=reduced_motion)
        self.flow_panel.body.addWidget(self.flow)
        self.timeline_panel = Panel("Timeline", subtitle="· last 2 min")
        self.timeline = LaneTimeline()
        self.timeline_panel.body.addWidget(self.timeline)
        self.runs_panel = Panel("Agent runs")
        self.runs = RunsWaterfall()
        self.runs_panel.body.addWidget(self.runs)
        self.run_detail = label(
            "Click a run for what it was shown, the tools it called and what aired.",
            "muted",
            wrap=True,
        )
        self.run_detail.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.runs_panel.body.addWidget(self.run_detail)
        self.strategy = StrategyPanel()
        self.plan = PlanPanel()
        self.telemetry_panel = Panel("Raw telemetry", subtitle="· rolling 20 s")
        self.telemetry = TelemetryStrip()
        self.telemetry_panel.body.addWidget(self.telemetry)
        self.ticker = TickerStrip()
        agents = QWidget()
        al = QVBoxLayout(agents)
        al.setContentsMargins(0, 0, 0, 0)
        al.setSpacing(10)
        for w in (self.flow_panel, self.timeline_panel, self.runs_panel):
            al.addWidget(w)
        self._sections = [
            ("race-feed", "Race feed and engine", _hscroll(self.status)),
            ("race-agents", "Agents at work", agents),
            ("race-plan", "Race plan, every element", self.plan),
            ("race-strategy", "Fuel window and tyres", _hscroll(self.strategy)),
            ("race-telemetry", "Raw telemetry", self.telemetry_panel),
            ("race-events", "Race events", self.ticker),
        ]
        for _key, _title, widget in self._sections:
            box.addWidget(widget)

    def attach_diagnostics(self) -> bool:
        """Move the engineering panels into the window's Diagnostics drawer, once."""
        if self._diagnostics_added:
            return True
        drawer = getattr(self.window(), "diagnostics", None)
        if drawer is None or not hasattr(drawer, "add_section"):
            return False
        for key, title, widget in self._sections:
            drawer.add_section(key, title, widget)
        self._diagnostics_added = True
        return True

    # ---- inputs --------------------------------------------------------
    def _mark(self) -> None:
        self._dirty = True

    def _on_telemetry(self, frame: dict) -> None:
        if is_num(frame.get("t")):  # a frame without a session clock cannot be placed
            self.telemetry.push(frame["t"], frame.get("v") or {})

    def _on_activity(self, record: dict) -> None:
        self.flow.pulse(activity.edges_for(record))
        self._dirty = True

    def _on_feed(self, state: str) -> None:
        frozen = state in ("reconnecting", "closed")
        self.telemetry.frozen = frozen
        if state == "reconnecting":
            secs = max(1, round(self.hub.pitwall.retry_in_ms / 1000))
            self.reconnect.show_message(
                f"Reconnecting to the pitwall feed… retry in {secs} s. Numbers are frozen"
                " at the last frame.",
                "warn",
                dismissable=False,
            )
        else:
            self.reconnect.hide()
        self._dirty = True

    def _on_status(self) -> None:
        hub = self.hub
        self.replay.set_status(hub.replay, hub.live)
        status = hub.status or {}
        if status.get("available") and status.get("budget_exhausted"):
            self.budget.show_message(
                f"AI budget used up: no more agent calls this session "
                f"({integer(status.get('calls_used'))} / "
                f"{integer(status.get('max_calls_per_session'))} model calls). Instant calls"
                " and the race plan keep running.",
                "budget",
                dismissable=False,
            )
        else:
            self.budget.hide()
        self._dirty = True

    def _start_replay(self, session_id: str, speed: float) -> None:
        if agents_will_run(self.hub.status):
            if QuotaDialog(self.hub.status, self).exec() != QDialog.DialogCode.Accepted:
                return
        self.hub.start_replay(session_id, speed)

    def _unheard(self, message: str) -> None:
        self.radio.add(
            {
                "agent": "driver",
                "spoken_text": message,
                "speak": False,
                "session_time": self.hub.now(),
                "heard": False,
            }
        )

    def _send(self, text: str) -> None:
        self.hub.send_driver(text, self._unheard)

    def _open_call(self, call_id: str) -> None:
        call = next((c for c in self.hub.calls() if c.id == call_id), None)
        if call is not None:
            self.call_opened.emit(call)

    def _open_pitwall(self) -> None:
        show = getattr(self.window(), "show_screen", None)
        if callable(show):
            show("pitwall")

    def _timeline_item(self, item: dict) -> None:
        run_id = (item.get("record") or {}).get("run_id")
        if run_id:
            self._show_run(run_id)

    def _show_run(self, run_id: str) -> None:
        self._selected_run = run_id
        run = self.hub.model.runs.get(run_id)
        if not run:
            return
        ctx = (
            ", ".join(
                t.AGENT_LABEL.get(m.get("agent"), str(m.get("agent"))) for m in run.context_radio
            )
            or "no earlier radio"
        )
        lines = [
            f"{run.run_id} · woken by {humanise(run.trigger or run.event_key)}"
            f" at {clock(run.session_time)} · model {run.model or 'n/a'}",
            f"Shown: {ctx} · {run.context_events if run.context_events is not None else 0}"
            " race events",
        ]
        for span in run.spans:
            if span["kind"] == "tool":
                result = span.get("result") or {}
                keys = len(result.get("keys") or []) if isinstance(result, dict) else 0
                lines.append(
                    f"  tool {span['name']} {span.get('args') or {}} → "
                    f"{result.get('type', '?')}, {keys} keys · "
                    f"{span.get('latency_ms') or 0:.2f} ms"
                )
            else:
                ms = span.get("latency_ms")
                state = (
                    "ok" if span.get("ok") else ("error" if span.get("ok") is False else "working")
                )
                lines.append(
                    f"  model call {span.get('call')} · {(ms or 0) / 1000:.1f} s · {state}"
                )
        for v in run.validations:
            lines.append(
                "  validator: "
                + ("ok" if v["ok"] else "withheld " + ", ".join(map(str, v["unsupported"])))
            )
            for reason in v.get("reasons") or []:
                lines.append(f"    {reason}")
        aired = next((m for m in self.hub.messages if m.get("message_id") == run.message_id), None)
        if aired:
            lines.append(f"Aired: {aired.get('spoken_text')}")
        elif run.outcome:
            lines.append(f"Outcome: {run.outcome}")
        self.run_detail.setText("\n".join(lines))

    # ---- painting ------------------------------------------------------
    def _render(self) -> None:
        if not self._dirty:
            return
        self._dirty = False
        hub = self.hub
        state = hub.state or {}
        now = hub.now()
        calls = hub.calls()
        self.header.set_view(rm.header(state))
        self.action.set_view(rm.next_action(state, calls, now))
        self.fuel.set_view(rm.fuel_card(state))
        self.tyres.set_view(rm.tyre_card(state))
        self.car.set_view(rm.car_card(state))
        self.watch.set_items(rm.watch(state, hub.events, calls))
        note = rm.field_note(state)
        self.field_note.setText(note)
        self.field_note.setVisible(bool(note))
        has_field = bool((state.get("capabilities") or {}).get("standings"))
        self.tower.setVisible(has_field)
        if has_field:
            self.tower.set_view(
                vm.tower_view(
                    state, expanded=self.tower.expanded, trends=hub.gaps, warnings=hub.warnings
                ),
                state,
            )
        self.radio.set_view(
            rm.agent_chips(calls, hub.status, now),
            rm.agents_off_note(hub.status),
            rm.working(calls, now),
            rm.on_air(calls),
        )
        self._render_engineering(state)

    def _render_engineering(self, state: dict) -> None:
        hub = self.hub
        socket_down = hub.feed_state in ("reconnecting", "closed")
        ctx = {
            "socket": False if socket_down else None,
            "replay": hub.replay,
            "pitwall_status": hub.status,
        }
        if socket_down:
            ctx["socket_detail"] = "reconnecting"
        view = vm.status_view(state, ctx)
        self.status.set_view(view, state, frozen=socket_down or bool(state.get("stale")))
        conn = view["connection"]
        feed_state = "reconnecting" if socket_down else conn["state"]
        if hub.feed_state == "connecting":
            feed_state = "connecting"
        detail = conn["detail"]
        if conn["state"] == "replay" and hub.replay and hub.replay.get("running"):
            detail = (
                f"{thousands(hub.replay.get('frames'))} / "
                f"{thousands(hub.replay.get('total'))} frames"
            )
        if state.get("stale"):
            detail = state.get("stale_reason") or detail
        self.status.set_feed(feed_state, detail)
        llm = view["llm"]
        self.status.set_ai(llm)
        self.status.set_lifecycle(session_model.lifecycle_view(state, hub.status))
        self.strategy.set_view(
            vm.strategy_view(state), hub.fuel_history.points(), frozen=socket_down
        )
        self.strategy.set_recommendation(vm.recommendation_view(latest_strategist(hub.messages)))
        self.plan.set_view(state)
        lines = [vm.event_line(e) for e in hub.events[: TickerStrip.LIMIT]]
        total = (state.get("metrics") or {}).get("events")
        self.ticker.set_events(lines, total if is_num(total) else len(hub.events))
        self._render_agents(state, llm)

    def _render_agents(self, state: dict, llm: dict) -> None:
        hub = self.hub
        model = hub.model
        mounted = bool(llm.get("available"))
        self.flow.set_mounted(mounted)
        caps = state.get("capabilities") or {}
        status_agents = {a.get("name"): a for a in (hub.status or {}).get("agents") or []}
        for name in activity.AGENTS:
            agent = model.agents[name]
            info = status_agents.get(name, {})
            disabled = bool(info.get("disabled_reason") or info.get("degraded")) or (
                mounted and info.get("enabled") is False
            )
            self.flow.set_agent(name, agent.status, disabled)
            if name == "spotter" and caps.get("session") and not caps.get("standings"):
                self.flow.set_sublabel(name, "no field data (live only)")
            elif not mounted:
                self.flow.set_sublabel(name, "off")
            elif agent.status != "idle":
                since = agent.since
                now = hub.now()
                took = f" · {now - since:.0f} s" if is_num(since) and is_num(now) else ""
                self.flow.set_sublabel(name, f"{agent.status}{took}")
            elif agent.last_outcome:
                word = {"radio": "spoke"}.get(agent.last_outcome, agent.last_outcome)
                self.flow.set_sublabel(name, word)
            else:
                self.flow.set_sublabel(name, "idle")
        metrics = state.get("metrics") or {}
        self.flow.set_sublabel("telemetry", (state.get("session") or {}).get("source") or "")
        if is_num(metrics.get("avg_update_ms")):
            self.flow.set_sublabel("engine", f"{metrics['avg_update_ms']:.3f} ms")
        self.flow.set_sublabel(
            "detectors",
            f"{integer(metrics.get('events'))} events" if is_num(metrics.get("events")) else "",
        )
        skipped = (hub.status or {}).get("skipped_busy")
        self.flow.set_sublabel("orchestrator", f"{skipped} skipped busy" if skipped else "")
        self.flow.set_sublabel(
            "validator",
            f"{model.validator['failed']} withheld" if model.validator["failed"] else "",
        )
        self.flow.set_sublabel("radio", f"{model.radio['aired']} aired")
        runs = activity.recent_runs(model, 12)
        mean = activity.mean_latency(model)
        self.runs_panel.meta.setText(
            f"{len(model.runs)} runs · mean {mean / 1000:.1f} s"
            if mean
            else ("agents off" if not mounted else "0 runs")
        )
        wall = max((r.end_wall or r.start_wall or 0 for r in runs), default=None)
        self.runs.set_runs(runs, wall)
        if not mounted and not runs:
            reason = (llm.get("detail") or "the agent layer is not mounted").rstrip(".")
            self.run_detail.setText(
                f"No agent runs: {reason}. The race-state engine, "
                "race plan and instant calls run regardless."
            )
        self._render_timeline()

    def _render_timeline(self) -> None:
        hub = self.hub
        now = hub.now()
        bound = ((hub.state or {}).get("capabilities") or {}).get("session")
        if not is_num(now) or not bound:
            self.timeline.set_lanes([])
            self.timeline_panel.meta.setText("waiting for telemetry")
            return
        t0 = max(0.0, now - TIMELINE_S)
        self.timeline.set_range(t0, max(now, t0 + 1))
        self.timeline_panel.meta.setText(f"{clock(t0)} → {clock(now)}")
        events = [
            {
                "t0": e["session_time"],
                "color": t.severity_color(e.get("severity")),
                "label": f"{humanise(e.get('event_type'))}: {vm.event_line(e)['text']}",
                "record": e,
            }
            for e in hub.events
            if is_num(e.get("session_time")) and e["session_time"] >= t0
        ]
        lanes = [("race events", t.MUTED, events)]
        for name in activity.AGENTS:
            items = []
            for run in hub.model.runs.values():
                if run.agent != name:
                    continue
                span = hub.run_clock.get(run.run_id) or {}
                start = span.get("t0", run.session_time)
                end = span.get("t1") or (now if run.end_wall is None else start)
                if not is_num(start) or (is_num(end) and end < t0):
                    continue
                items.append(
                    {
                        "t0": start,
                        "t1": end,
                        "quiet": run.outcome not in (None, "radio"),
                        "label": f"{run.run_id} · {run.outcome or 'working'}",
                        "record": {"run_id": run.run_id},
                    }
                )
            lanes.append((t.AGENT_LABEL[name], t.agent_text(name), items))
        aired = []
        for m in hub.messages:
            when = hub.aired.get(m.get("message_id") or "", m.get("session_time"))
            if is_num(when) and when >= t0 and m.get("agent") != "driver":
                aired.append(
                    {
                        "t0": when,
                        "color": t.agent_color(m.get("agent")),
                        "width": 3,
                        "label": f"{m.get('agent')}: {m.get('spoken_text')}",
                    }
                )
        lanes.append(("radio aired", t.MUTED, aired))
        self.timeline.set_lanes(lanes)
