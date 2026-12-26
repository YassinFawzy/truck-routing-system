"""Plan store — computed plans live in memory with a TTL (no database).

Staged pipeline: POST /api/plan/routes/ saves a partial entry with
status "routed" (geometry + checkpoints, no weather); POST
/api/plan/assess/ merges the risk in and flips the status to "assessed".
"""
from __future__ import annotations

from .cache import TTLCache

PLAN_TTL_SECONDS = 900  # 15 minutes — weather moves by the hour

_store = TTLCache(ttl_seconds=PLAN_TTL_SECONDS)


def save(plan_id: str, plan: dict, meta: dict, status: str = "assessed") -> None:
    _store.set(plan_id, {"plan": plan, "meta": meta, "heatmap": None, "status": status})


def get(plan_id: str) -> dict | None:
    return _store.get(plan_id)


def update(plan_id: str, plan: dict | None = None, meta: dict | None = None,
           status: str | None = None) -> dict | None:
    """Merge fields into a stored entry; returns the entry or None if expired."""
    entry = _store.get(plan_id)
    if entry is None:
        return None
    if plan is not None:
        entry["plan"] = plan
    if meta is not None:
        entry["meta"] = {**entry["meta"], **meta}
    if status is not None:
        entry["status"] = status
    _store.set(plan_id, entry)
    return entry


def attach_heatmap(plan_id: str, heatmap: dict) -> None:
    entry = _store.get(plan_id)
    if entry is not None:
        entry["heatmap"] = heatmap
        _store.set(plan_id, entry)


def clear_heatmap(plan_id: str) -> None:
    """Drop any cached corridor grid.

    A re-assessment can move the recommendation to a different route, so a
    grid built for the old corridor would be stale. GET /api/plan/heatmap/
    rebuilds (and re-caches) on the next request.
    """
    entry = _store.get(plan_id)
    if entry is not None and entry.get("heatmap") is not None:
        entry["heatmap"] = None
        _store.set(plan_id, entry)
