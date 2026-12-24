"""The engineering panels of a live race: the Diagnostics sections about the race.

The flow graph, timeline, agent runs, status strip, plan table, fuel detail, field, raw
telemetry and event ticker. They are for checking how the pit wall works, so they live in
the Diagnostics drawer (:meth:`RacePanels.attach`) and are only painted while it is open.
They keep the look of the previous design.
"""

from __future__ import annotations

from PySide6.QtCore import QObject, Qt, QTimer
from PySide6.QtWidgets import QHBoxLayout, QScrollArea, QVBoxLayout, QWidget

from ..model import activity, race
from ..model import session as session_model
from ..model import view_model as vm
from ..model.format import clock, humanise, integer, is_num, thousands
from ..model.radio import latest_strategist
from ..theme import tokens as t
from ..widgets.agents import FlowGraph, RunsWaterfall
from ..widgets.charts import LaneTimeline, TelemetryStrip
from ..widgets.common import Panel, label
from ..widgets.live import StatusStrip, StrategyPanel, TickerStrip, TowerPanel
from ..widgets.plan import PlanPanel
from .hub import Hub

RENDER_MS = 200
TIMELINE_S = 120.0


def _hscroll(widget: QWidget) -> QScrollArea:
    """A wide strip that scrolls sideways in the narrow drawer instead of widening it."""
    area = QScrollArea()
    area.setWidgetResizable(True)
    area.setFrameShape(QScrollArea.Shape.NoFrame)
    area.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
    area.setWidget(widget)
    area.setFixedHeight(widget.sizeHint().height() + 14)
    return area


class RacePanels(QObject):
    """Builds the sections, keeps them up to date with the hub."""

    def __init__(self, hub: Hub, parent: QObject | None = None, *, reduced_motion: bool = False):
        super().__init__(parent)
        self.hub = hub
        self._dirty = True
        self._drawer: QWidget | None = None
        self._build(reduced_motion)
        for signal in (
            hub.state_changed, hub.status_changed, hub.activity_seeded, hub.events_seeded,
            hub.radio_seeded,
        ):
            signal.connect(self._mark)
        hub.event_added.connect(lambda _e: self._mark())
        hub.radio_added.connect(lambda _m: self._mark())
        hub.feed_changed.connect(self._on_feed)
        hub.activity_record.connect(self._on_activity)
        hub.telemetry_changed.connect(self._on_telemetry)
        hub.catalog_changed.connect(self.telemetry.set_catalog)
        self.runs.run_clicked.connect(self._show_run)
        self.timeline.item_clicked.connect(self._timeline_item)
        self._timer = QTimer(self)
        self._timer.setInterval(RENDER_MS)
        self._timer.timeout.connect(self._tick)
        self._timer.start()

    def attach(self, drawer) -> None:
        """Add the sections to the Diagnostics drawer."""
        self._drawer = drawer
        for key, title, widget in self._sections:
            drawer.add_section(key, title, widget)

    def _build(self, reduced_motion: bool) -> None:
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
        self.field_note = label("", "muted", wrap=True)
        self.tower = TowerPanel()
        self.tower.on_toggle = self._mark
        self.tower.hide()
        field = QWidget()
        fl = QVBoxLayout(field)
        fl.setContentsMargins(0, 0, 0, 0)
        fl.addWidget(self.field_note)
        fl.addWidget(self.tower)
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
            ("race-field", "The field", field),
            ("race-telemetry", "Raw telemetry", self.telemetry_panel),
            ("race-events", "Race events", self.ticker),
        ]

    # ---- inputs --------------------------------------------------------
    def _mark(self) -> None:
        self._dirty = True

    def _on_feed(self, state: str) -> None:
        self.telemetry.frozen = state in ("reconnecting", "closed")
        self._dirty = True

    def _on_telemetry(self, frame: dict) -> None:
        if is_num(frame.get("t")):  # a frame without a session clock cannot be placed
            self.telemetry.push(frame["t"], frame.get("v") or {})

    def _on_activity(self, record: dict) -> None:
        self.flow.pulse(activity.edges_for(record))
        self._dirty = True

    def _tick(self) -> None:
        if self._dirty and self._drawer is not None and self._drawer.isVisible():
            self.render()

    # ---- one agent run -------------------------------------------------
    def _timeline_item(self, item: dict) -> None:
        run_id = (item.get("record") or {}).get("run_id")
        if run_id:
            self._show_run(run_id)

    def _show_run(self, run_id: str) -> None:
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
    def render(self) -> None:
        self._dirty = False
        hub = self.hub
        state = hub.state or {}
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
        self._render_field(state)
        self._render_agents(state, llm)

    def _render_field(self, state: dict) -> None:
        note = race.field_note(state)
        self.field_note.setText(note)
        self.field_note.setVisible(bool(note))
        has_field = bool((state.get("capabilities") or {}).get("standings"))
        self.tower.setVisible(has_field)
        if has_field:
            hub = self.hub
            self.tower.set_view(
                vm.tower_view(
                    state, expanded=self.tower.expanded, trends=hub.gaps, warnings=hub.warnings
                ),
                state,
            )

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
