"""Which recorded race the screens after the race show, and how a new one gets in.

One :class:`RaceChoice` is shared by After the race and the detail screen, so both always
show the same session and the same run of the pit wall over it. Until the driver picks
one it follows the pit wall: the session it is on, else the newest one, and that session's
default run. It also owns the two jobs that add something to look at: importing an ``.ibt``
file and running the pit wall over a recorded race.
"""

from __future__ import annotations

import os

from PySide6.QtCore import QObject, QTimer, Signal

from ..model.format import thousands

POLL_JOB_MS = 700


class RaceChoice(QObject):
    changed = Signal()  # another session or run, or the same one with more in it
    busy = Signal(str, object)  # what is going on, and how far (0 to 1) or None
    failed = Signal(str)

    def __init__(self, hub, parent: QObject | None = None, *, embedded: bool = True):
        super().__init__(parent)
        self.hub = hub
        self.api = hub.api
        self.embedded = embedded  # same machine as the server: import by path
        self.session_id: str | None = None
        self.run_id: str | None = None
        self.runs: list[dict] = []
        self.picked = False  # the driver chose this one; stop following the pit wall
        self._job: str | None = None
        self._recording = False
        self._timer = QTimer(self)
        self._timer.setInterval(POLL_JOB_MS)
        self._timer.timeout.connect(self._poll)
        hub.sessions_changed.connect(self._on_sessions)
        self._on_sessions()

    # ---- choosing --------------------------------------------------------
    def session(self) -> dict:
        return next((s for s in self.hub.sessions if s.get("session_id") == self.session_id), {})

    def run(self) -> dict:
        return next((r for r in self.runs if r.get("run_id") == self.run_id), {})

    def refresh(self) -> None:
        """Look again for new sessions and runs (a race may have ended meanwhile)."""
        self.hub.load_sessions()

    def _on_sessions(self) -> None:
        known = [s.get("session_id") for s in self.hub.sessions]
        if not known:
            self.session_id, self.run_id, self.runs = None, None, []
            self.changed.emit()
            return
        wanted = self.session_id if self.picked else None
        if wanted not in known:
            on_air = ((self.hub.state or {}).get("session") or {}).get("session_id")
            self.picked = False
            wanted = on_air if on_air in known else known[0]
        self._load_runs(wanted, self.run_id if self.picked else None)

    def select(self, session_id: str, run_id: str | None = None) -> None:
        """The driver picks a session, and maybe one run of it."""
        self.picked = True
        self._load_runs(session_id, run_id)

    def _load_runs(self, session_id: str, prefer: str | None) -> None:
        def ok(data) -> None:
            data = data or {}
            runs = data.get("runs") or []
            kept = prefer if any(r.get("run_id") == prefer for r in runs) else None
            now = (session_id, kept or data.get("default_run"), runs)
            if now != (self.session_id, self.run_id, self.runs):
                self.session_id, self.run_id, self.runs = now
                self.changed.emit()

        self.api.get(
            f"/sessions/{session_id}/pitwall-runs",
            ok=ok,
            err=lambda _s, detail: self.failed.emit(detail),
            key="choice-runs",
        )

    # ---- adding ------------------------------------------------------------
    def import_file(self, path: str) -> None:
        name = os.path.basename(path)

        def started(data) -> None:
            self._job = (data or {}).get("job_id")
            self.busy.emit(f"Importing {name}", 0.0)
            self._timer.start()

        def refused(_status, detail) -> None:
            self._done(f"Could not import {name}: {detail}")

        if self.embedded:
            self.api.post("/import", {"path": path}, ok=started, err=refused)
            return
        self.busy.emit(f"Uploading {name}", 0.0)
        self.api.upload(
            "/import/upload",
            path,
            {"filename": name},
            ok=started,
            err=refused,
            progress=lambda sent, total: self.busy.emit(
                f"Uploading {name}", sent / total if total else None
            ),
        )

    def record(self) -> None:
        """Run the pit wall over the session shown, as fast as it goes. Ask about quota first."""
        if not self.session_id:
            return
        self._recording = True
        self.busy.emit("Running the pit wall over this race", 0.0)
        self.hub.start_replay(self.session_id, 0.0, done=self._timer.start)

    def _done(self, problem: str = "") -> None:
        self._timer.stop()
        self._job = None
        self._recording = False
        self.busy.emit("", None)
        if problem:
            self.failed.emit(problem)

    def _poll(self) -> None:
        if self._recording:
            self.api.get("/replay/status", ok=self._replay_status, key="choice-replay")
        elif self._job:
            self.api.get(f"/import/{self._job}", ok=self._import_status, key="choice-import")
        else:
            self._timer.stop()

    def _replay_status(self, status) -> None:
        status = status or {}
        if status.get("running"):
            frames, total = status.get("frames") or 0, status.get("total") or 0
            self.busy.emit(
                f"Running the pit wall over this race: {thousands(frames)} of "
                f"{thousands(total)} samples",
                frames / total if total else None,
            )
            return
        error = status.get("error")
        self._done(f"The run failed: {error}" if error else "")
        if not error:
            self._newest_run()

    def _newest_run(self) -> None:
        session = self.session_id

        def ok(data) -> None:
            runs = (data or {}).get("runs") or []
            newest = max(runs, key=lambda r: r.get("started_wall_ms") or 0, default={})
            self.select(session, newest.get("run_id"))

        self.api.get(f"/sessions/{session}/pitwall-runs", ok=ok, key="choice-newest")

    def _import_status(self, job) -> None:
        job = job or {}
        status = job.get("status")
        if status in ("pending", "running"):
            self.busy.emit("Importing", job.get("progress") or 0.0)
            return
        self._done("" if status == "complete" else f"The import failed: "
                   f"{job.get('error') or status}")
        if status == "complete" and job.get("session_id"):
            self.select(job["session_id"])
            self.hub.load_sessions()
