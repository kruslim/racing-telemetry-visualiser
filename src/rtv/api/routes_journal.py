"""Race journal endpoints: replay what the pitwall saw, did and said in a session.

Read-only views over :mod:`rtv.store.journal`. Mounted with the v1 routes so the
post-race review works whether or not the pitwall is enabled right now: a journal
recorded earlier stays readable.
"""

from __future__ import annotations

import json
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, Query

from rtv.api.deps import get_services
from rtv.racestate.summary import race_summary
from rtv.services import AppServices
from rtv.session_end import run_summary
from rtv.store import journal

router = APIRouter(tags=["journal"])


def _split(value: str | None) -> list[str] | None:
    if not value:
        return None
    return [v.strip() for v in value.split(",") if v.strip()]


def _run_file(services: AppServices, session_id: str, run: str | None) -> tuple[str, Path]:
    root = services.settings.journal_dir
    try:
        if run is None:
            run = journal.default_run(journal.list_runs(root, session_id))
            if run is None:
                raise HTTPException(404, f"No journal recorded for session {session_id}")
        path = journal.run_path(root, session_id, run)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    if not path.is_file():
        raise HTTPException(404, f"Unknown journal run {run} for session {session_id}")
    return run, path


@router.get("/sessions/{session_id}/pitwall-runs", summary="Recorded journal runs of a session")
def list_runs(session_id: str, services: AppServices = Depends(get_services)) -> dict:
    try:
        runs = journal.list_runs(services.settings.journal_dir, session_id)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    return {
        "session_id": session_id,
        "default_run": journal.default_run(runs),
        "recording": services.recorder.active if services.recorder is not None else None,
        "runs": runs,
    }


@router.get(
    "/sessions/{session_id}/pitwall-log",
    summary="Journal records (race events, radio, agent activity, state) of one run",
)
def get_log(
    session_id: str,
    run: str | None = Query(None, description="Run id; default: newest run with agents."),
    kinds: str | None = Query(None, description="Comma-separated kinds to include."),
    exclude: str | None = Query(
        "state", description="Comma-separated kinds to leave out (state by default)."
    ),
    agent: str | None = None,
    t_from: float | None = Query(None, alias="from", description="Session time, s."),
    t_to: float | None = Query(None, alias="to", description="Session time, s."),
    after_seq: int = Query(0, ge=0),
    limit: int = Query(20_000, ge=1, le=200_000),
    services: AppServices = Depends(get_services),
) -> dict:
    run_id, path = _run_file(services, session_id, run)
    want = _split(kinds)
    records = journal.read_records(
        path,
        kinds=want,
        # Naming a kind explicitly overrides the default exclusion of state.
        exclude=[k for k in (_split(exclude) or []) if not want or k not in want],
        agent=agent,
        t_from=t_from,
        t_to=t_to,
        after_seq=after_seq,
        limit=limit,
    )
    return {
        "session_id": session_id,
        "run_id": run_id,
        "count": len(records),
        "truncated": len(records) >= limit,
        "records": records,
    }


@router.get(
    "/sessions/{session_id}/pitwall-log/state",
    summary="The race-state snapshot at (or just before) a session time",
)
def get_state(
    session_id: str,
    t: float = Query(..., description="Session time, s."),
    run: str | None = None,
    services: AppServices = Depends(get_services),
) -> dict:
    run_id, path = _run_file(services, session_id, run)
    rec = journal.state_at(path, t)
    if rec is None:
        raise HTTPException(404, f"No state snapshots in run {run_id}")
    return {"session_id": session_id, "run_id": run_id, "record": rec}


@router.get(
    "/sessions/{session_id}/summary",
    summary="Deterministic post-race summary: laps, stints, fuel, events, radio, agents",
)
def get_summary(
    session_id: str,
    run: str | None = None,
    services: AppServices = Depends(get_services),
) -> dict:
    if services.repo.get_session(session_id) is None:
        raise HTTPException(404, f"Unknown session {session_id}")
    out: dict | None = None
    try:
        run_id, path = _run_file(services, session_id, run)
    except HTTPException as exc:
        if run is not None or exc.status_code != 404:
            raise
        path = None
    if path is None:
        laps = services.repo.get_laps(session_id)
        out = {"session_id": session_id, "run_id": None, **race_summary(laps, None)}
    else:
        # The session-end hook stores each run's summary; compute it otherwise
        # (a run still recording, or one journaled before stage 07).
        stored = journal.summary_path(path)
        if stored.is_file():
            try:
                out = json.loads(stored.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                out = None
        if out is None:
            out = run_summary(services.repo, session_id, path)
    if services.vision is not None:
        out["vision"] = services.vision.summary(session_id)
    return out


def _sheet_run(
    services: AppServices, session_id: str, run: str | None
) -> tuple[str | None, Path | None]:
    """The run a race sheet is for: the one asked for, being recorded, or the default one."""
    if run is None and services.recorder is not None:
        active = services.recorder.active
        if active and active["session_id"] == session_id:
            run = active["run_id"]
    try:
        return _run_file(services, session_id, run)
    except HTTPException as exc:
        # A session never replayed has laps but no journal: a sheet without calls or fuel.
        if run is not None or exc.status_code != 404:
            raise
        return None, None


@router.get(
    "/sessions/{session_id}/race-sheet",
    summary="What every lap took in every part of the track, and the race per lap "
    "(deterministic, no model call)",
)
def get_race_sheet(
    session_id: str,
    run: str | None = Query(
        None,
        description="Run id; default: the run being recorded, else the newest with agents.",
    ),
    services: AppServices = Depends(get_services),
) -> dict:
    if services.race_sheet is None:  # pragma: no cover - always built by build_services
        raise HTTPException(503, "The race sheet is not available in this server")
    run_id, path = _sheet_run(services, session_id, run)
    try:
        return services.race_sheet.sheet(session_id, path, run_id)
    except KeyError as exc:
        raise HTTPException(404, f"Unknown session {session_id}") from exc


@router.get(
    "/sessions/{session_id}/corner-study",
    summary="What happened in one part of the track on one lap, against the best lap "
    "(deterministic, no model call)",
)
def get_corner_study(
    session_id: str,
    segment: str = Query(..., description="A segment id of the race sheet, e.g. T7 or to-T8."),
    lap: int | None = Query(None, ge=1, description="Default: the lap that lost most there."),
    run: str | None = Query(None, description="Run id; the default is the race sheet's."),
    services: AppServices = Depends(get_services),
) -> dict:
    if services.corner_study is None:  # pragma: no cover - always built by build_services
        raise HTTPException(503, "The corner study is not available in this server")
    run_id, path = _sheet_run(services, session_id, run)
    try:
        return services.corner_study.study(session_id, segment, lap, path, run_id)
    except KeyError as exc:
        raise HTTPException(404, str(exc.args[0])) from exc


def _debrief_service(services: AppServices):
    if services.debrief is None:  # pragma: no cover - always built by build_services
        raise HTTPException(503, "The debrief is not available in this server")
    return services.debrief


@router.get(
    "/sessions/{session_id}/debrief",
    summary="The stored post-race debrief of one run (404 when none was written)",
)
def get_debrief(
    session_id: str,
    run: str | None = Query(None, description="Run id; default: newest run with agents."),
    services: AppServices = Depends(get_services),
) -> dict:
    run_id, _path = _run_file(services, session_id, run)
    service = _debrief_service(services)
    doc = service.load(session_id, run_id)
    if doc is None:
        raise HTTPException(404, f"No debrief for run {run_id} of session {session_id}")
    # Whether a regenerate would call the model right now (the stored doc may be older).
    return {**doc, "can_analyse": service.can_analyse()}


@router.get(
    "/sessions/{session_id}/debrief/board",
    summary="The Debrief screen's board of one run: result, three things to work on, "
    "lap bars and offs per corner (deterministic, no model call)",
)
def get_debrief_board(
    session_id: str,
    run: str | None = Query(None, description="Run id; default: newest run with agents."),
    services: AppServices = Depends(get_services),
) -> dict:
    run_id, _path = _run_file(services, session_id, run)
    return {"run_id": run_id, **_debrief_service(services).board(session_id, run_id)}


@router.post(
    "/sessions/{session_id}/debrief",
    summary="Regenerate the debrief of one run from its recorded journal "
    "(calls Kimi once or twice when a key is set; never re-runs the live agents)",
)
def regenerate_debrief(
    session_id: str,
    run: str | None = Query(None, description="Run id; default: newest run with agents."),
    services: AppServices = Depends(get_services),
) -> dict:
    run_id, _path = _run_file(services, session_id, run)
    active = services.recorder.active if services.recorder is not None else None
    if active and active.get("session_id") == session_id and active.get("run_id") == run_id:
        raise HTTPException(409, f"Run {run_id} is still recording; debrief it once it ends")
    service = _debrief_service(services)
    doc = service.generate(session_id, run_id, trigger="manual")
    return {**doc, "can_analyse": service.can_analyse()}
