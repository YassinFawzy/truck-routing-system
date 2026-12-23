"""Checkpoint placement along a route — pure functions.

Operates on a decoded route geometry plus cumulative distance/duration
anchors produced by the routing adapter. No I/O.

Spacing rule (spec: "sample weather every 10 / 25 / 50 miles"):
    total < 100 mi   -> every 10 mi
    total <= 300 mi  -> every 25 mi
    total >  300 mi  -> every 50 mi
The origin (mile 0) and the destination are always checkpoints. Trips no
longer than one spacing interval get exactly those two checkpoints. A hard
cap of 40 checkpoints per route widens the spacing if a very long trip would
exceed it.

Mile ownership: checkpoint i owns the miles since the previous checkpoint
(mile 0 owns nothing). Band mileages therefore sum exactly to the route
distance — no lost miles, no double counting.

ETA model: each anchor gap's distance/duration is distributed uniformly over
the geometry points it spans, so checkpoints follow the road shape. Between
geometry points, position and time interpolate linearly.
"""
from __future__ import annotations

import math
from bisect import bisect_right
from dataclasses import dataclass
from datetime import datetime, timedelta

METERS_PER_MILE = 1609.344


@dataclass(frozen=True)
class Checkpoint:
    mile: float
    lat: float
    lon: float
    eta_utc: datetime
    owned_miles: float


def spacing_for(total_mi: float) -> float:
    if total_mi < 100:
        return 10.0
    if total_mi <= 300:
        return 25.0
    return 50.0


def effective_spacing(total_mi: float) -> float:
    """Tier spacing, widened if needed to respect the 40-checkpoint cap."""
    spacing = spacing_for(total_mi)
    # origin + destination + spacing points <= MAX_CHECKPOINTS
    max_spacing_points = 40 - 2
    if total_mi > spacing * max_spacing_points:
        spacing = math.ceil(total_mi / max_spacing_points)
    return spacing


def select_miles(total_mi: float) -> list[float]:
    """Checkpoint mile marks: origin, spacing multiples, destination."""
    if total_mi <= 0:
        return [0.0]
    spacing = effective_spacing(total_mi)
    if total_mi <= spacing:
        return [0.0, total_mi]
    miles = [0.0]
    step = spacing
    while step < total_mi:
        miles.append(step)
        step += spacing
    # drop a last spacing point that sits on top of the destination
    if total_mi - miles[-1] < spacing * 0.5:
        miles.pop()
    miles.append(total_mi)
    return miles


def build_point_profile(
    coords: list[tuple[float, float]],
    anchors: list[tuple[int, float, float]],
) -> tuple[list[float], list[float]]:
    """Per-geometry-point cumulative distance (m) and duration (s).

    anchors: [(geometry_index, cum_dist_m, cum_dur_s), ...] strictly
    increasing in index and distance. Each gap's totals are spread evenly
    across the geometry points it spans, so the profile follows the road.
    """
    n = len(coords)
    cum_d = [0.0] * n
    cum_t = [0.0] * n
    prev_i, prev_d, prev_t = 0, 0.0, 0.0
    for idx, dist, dur in anchors:
        if idx <= prev_i:
            continue
        gap = idx - prev_i
        d_step = (dist - prev_d) / gap
        t_step = (dur - prev_t) / gap
        for j in range(prev_i + 1, idx + 1):
            cum_d[j] = cum_d[j - 1] + d_step
            cum_t[j] = cum_t[j - 1] + t_step
        prev_i, prev_d, prev_t = idx, dist, dur
    # fill any tail beyond the last anchor (should not happen, but stay safe)
    for j in range(prev_i + 1, n):
        cum_d[j] = cum_d[j - 1]
        cum_t[j] = cum_t[j - 1]
    return cum_d, cum_t


def _position_at(
    coords: list[tuple[float, float]],
    cum_d: list[float],
    cum_t: list[float],
    target_m: float,
) -> tuple[float, float, float]:
    """Lat, lon, duration_s at a target cumulative distance (linear interp)."""
    last = len(coords) - 1
    if target_m <= 0 or last == 0:
        return coords[0][0], coords[0][1], 0.0
    if target_m >= cum_d[last]:
        return coords[last][0], coords[last][1], cum_t[last]
    i = bisect_right(cum_d, target_m) - 1
    i = max(0, min(i, last - 1))
    span = cum_d[i + 1] - cum_d[i]
    frac = 0.0 if span <= 0 else (target_m - cum_d[i]) / span
    (lat1, lon1), (lat2, lon2) = coords[i], coords[i + 1]
    lat = lat1 + (lat2 - lat1) * frac
    lon = lon1 + (lon2 - lon1) * frac
    dur = cum_t[i] + (cum_t[i + 1] - cum_t[i]) * frac
    return lat, lon, dur


def place_checkpoints(
    coords: list[tuple[float, float]],
    anchors: list[tuple[int, float, float]],
    total_mi: float,
    departure_utc: datetime,
) -> list[Checkpoint]:
    """Place checkpoints with ETAs. `coords` is [(lat, lon), ...]."""
    cum_d, cum_t = build_point_profile(coords, anchors)
    total_m = total_mi * METERS_PER_MILE
    miles = select_miles(total_mi)
    out: list[Checkpoint] = []
    prev_mile = 0.0
    for m in miles:
        lat, lon, dur_s = _position_at(coords, cum_d, cum_t, m * METERS_PER_MILE)
        out.append(
            Checkpoint(
                mile=m,
                lat=lat,
                lon=lon,
                eta_utc=departure_utc + timedelta(seconds=dur_s),
                owned_miles=m - prev_mile,
            )
        )
        prev_mile = m
    return out
