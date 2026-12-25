"""Request-scoped timing instrumentation for the plan pipeline.

Every stage (geocode, each ORS call, weather, classification, totals) logs
one INFO line with a shared per-request id, so a cold first request can be
reconstructed from the log and the first-fail hypothesis checked against
evidence rather than guesswork.
"""
from __future__ import annotations

import contextvars
import logging
import time
import uuid

request_id: contextvars.ContextVar[str] = contextvars.ContextVar("request_id", default="-")
log = logging.getLogger("routing.timing")


def new_request_id() -> str:
    return uuid.uuid4().hex[:8]


def log_event(stage: str, **fields) -> None:
    """One structured INFO line: request_id, stage, then arbitrary fields."""
    parts = [f"request_id={request_id.get()}", f"stage={stage}"]
    parts += [f"{key}={value}" for key, value in fields.items()]
    log.info(" ".join(str(p) for p in parts))


class stage_timer:
    """Context manager that logs one pipeline stage's wall time at INFO."""

    def __init__(self, stage: str):
        self.stage = stage

    def __enter__(self):
        self._started = time.perf_counter()
        return self

    def __exit__(self, exc_type, exc, tb) -> bool:
        elapsed_ms = (time.perf_counter() - self._started) * 1000
        log_event(self.stage, status="error" if exc_type else "ok", elapsed_ms=round(elapsed_ms))
        return False
