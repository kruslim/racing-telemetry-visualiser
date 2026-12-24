"""AI coaching layer.

Deterministic *feature extraction* (this package) turns ~1M raw telemetry points
per lap into a compact set of corner-level findings — the LLM never sees raw 60 Hz
telemetry. Those findings then feed:

* the REST endpoint ``/api/v1/coaching/lap-findings`` (and the MCP server on top of it),
* the multi-agent orchestrator (:mod:`rtv.coaching.orchestrator`, over Kimi),
* the eval harness, which cross-checks LLM claims against these findings as ground truth.

This is the only implementation of the coaching heuristics; UIs render its output.
"""

from __future__ import annotations

from rtv.coaching.features import CoachingService
from rtv.coaching.models import (
    ChiefSummary,
    CornerFinding,
    CornerLoss,
    Diagnostic,
    LapFindings,
    Priority,
    SectorDelta,
    TimeLoss,
)

__all__ = [
    "CoachingService",
    "LapFindings",
    "CornerFinding",
    "CornerLoss",
    "Diagnostic",
    "SectorDelta",
    "Priority",
    "ChiefSummary",
    "TimeLoss",
]
