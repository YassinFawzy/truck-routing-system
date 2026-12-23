"""Plan store — computed plans live in memory with a TTL (no database)."""
from __future__ import annotations

from .cache import TTLCache

PLAN_TTL_SECONDS = 900  # 15 minutes — weather moves by the hour

_store = TTLCache(ttl_seconds=PLAN_TTL_SECONDS)


def save(plan_id: str, plan: dict, meta: dict) -> None:
    _store.set(plan_id, {"plan": plan, "meta": meta, "heatmap": None})


def get(plan_id: str) -> dict | None:
    return _store.get(plan_id)


def attach_heatmap(plan_id: str, heatmap: dict) -> None:
    entry = _store.get(plan_id)
    if entry is not None:
        entry["heatmap"] = heatmap
        _store.set(plan_id, entry)
