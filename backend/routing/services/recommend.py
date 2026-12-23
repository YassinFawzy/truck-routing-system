"""Route risk metrics + recommendation ranking — pure functions.

Ranking (spec order): fewest severe miles -> fewest high miles ->
lowest average risk -> shortest drive time. No-Travel miles fold into
severe miles for ranking (No-Travel is "severe or worse") but are reported
as their own bucket in risk_miles.

Exclusion rules:
  - A route with any No-Travel checkpoint is "blocked": still shown, never
    recommended while any open route exists.
  - A route with > 50% unknown-forecast miles is "unusable": ranked after
    usable routes, never recommended while any better route exists.
  - If every route is blocked, the least-bad blocked route is recommended
    with a loud warning. If every route is unusable, the one with the most
    known miles wins.

avg_risk is the miles-weighted mean of level ranks (low=0 .. no_travel=4)
over KNOWN miles only.
"""
from __future__ import annotations

from dataclasses import dataclass, field

from .risk import HIGH, LEVEL_RANK, LOW, MODERATE, NO_TRAVEL, SEVERE

UNUSABLE_UNKNOWN_FRACTION = 0.5
BANDS = (LOW, MODERATE, HIGH, SEVERE, NO_TRAVEL)


@dataclass
class RouteMetrics:
    risk_miles: dict[str, float] = field(default_factory=lambda: {b: 0.0 for b in BANDS})
    unknown_miles: float = 0.0
    avg_risk: float | None = None
    blocked: bool = False
    unusable: bool = False
    severe_plus_mi: float = 0.0  # severe + no_travel — the ranking key


def route_metrics(
    owned_miles_by_level: list[tuple[float, str | None]],
    total_mi: float,
) -> RouteMetrics:
    """Build metrics from (owned_miles, level_or_None) per checkpoint.

    level None means the forecast was unknown at that checkpoint.
    """
    m = RouteMetrics()
    known_mi = 0.0
    rank_mi = 0.0
    for owned, level in owned_miles_by_level:
        if level is None:
            m.unknown_miles += owned
            continue
        m.risk_miles[level] += owned
        known_mi += owned
        rank_mi += owned * LEVEL_RANK[level]
        if level in (SEVERE, NO_TRAVEL):
            m.severe_plus_mi += owned
        if level == NO_TRAVEL:
            m.blocked = True
    if known_mi > 0:
        m.avg_risk = rank_mi / known_mi
    if total_mi > 0 and m.unknown_miles / total_mi > UNUSABLE_UNKNOWN_FRACTION:
        m.unusable = True
    return m


def _sort_key(item: tuple[str, RouteMetrics, float]) -> tuple:
    _rid, metrics, duration_h = item
    avg = metrics.avg_risk if metrics.avg_risk is not None else float("inf")
    return (metrics.severe_plus_mi, metrics.risk_miles[HIGH], avg, duration_h)


def recommend(
    routes: list[tuple[str, RouteMetrics, float]],
) -> tuple[str | None, list[str], list[str]]:
    """Pick a recommended route id.

    routes: [(route_id, metrics, duration_h), ...]
    Returns (recommended_id, reasons, warnings).
    """
    warnings: list[str] = []
    if not routes:
        return None, [], ["no routes available"]

    usable_open = [r for r in routes if not r[1].blocked and not r[1].unusable]
    usable_blocked = [r for r in routes if r[1].blocked and not r[1].unusable]
    unusable = [r for r in routes if r[1].unusable]

    pool = usable_open or usable_blocked or unusable
    if not pool:
        return None, [], ["no route could be evaluated"]

    if usable_open and not usable_blocked and not unusable:
        pass  # healthy case
    elif usable_open:
        if usable_blocked:
            warnings.append("some routes are blocked by No-Travel conditions")
        if unusable:
            warnings.append("some routes lack sufficient forecast data")
    elif usable_blocked and not unusable:
        warnings.append(
            "ALL routes have No-Travel conditions for this load — consider delaying the trip"
        )

    pool_sorted = sorted(pool, key=_sort_key)
    best_id, best_m, best_dur = pool_sorted[0]
    others = pool_sorted[1:]

    reasons: list[str] = []
    if not others:
        reasons.append("only viable route")
    else:
        if all(best_m.severe_plus_mi <= m.severe_plus_mi for _, m, _ in others):
            reasons.append("fewest severe-or-worse miles")
        if all(best_m.risk_miles[HIGH] <= m.risk_miles[HIGH] for _, m, _ in others):
            reasons.append("fewest high miles")
        if best_m.avg_risk is not None and all(
            m.avg_risk is None or best_m.avg_risk <= m.avg_risk for _, m, _ in others
        ):
            reasons.append("lowest average risk")
        if all(best_dur <= d for _, _, d in others):
            reasons.append("shortest drive time")
    return best_id, reasons, warnings
