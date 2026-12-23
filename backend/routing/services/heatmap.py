"""Weather heatmap grid along the recommended route's corridor.

The grid samples the road at even mile fractions and offsets each sample
perpendicular to the road (left/right), giving ~150-200 points that hug the
trip corridor. All points are fetched in ONE bulk Open-Meteo call covering
the next 48 hours (the slider range is forecast lead time from NOW).

Grid risk is weather-only (worst of wind/rain/snow per point-hour) — the
load rules are checkpoint-specific and live in the plan, not the corridor.
"""
from __future__ import annotations

import math
from datetime import timedelta

from . import risk
from .checkpoints import METERS_PER_MILE, _position_at, build_point_profile
from .weather import fetch_hourly

SLIDER_HOURS = 48
LATERAL_OFFSETS_MI = (-15.0, -7.5, 0.0, 7.5, 15.0)
MAX_ALONG_SAMPLES = 30
MI_PER_DEG_LAT = 69.0


def _offset_point(
    lat: float, lon: float, bearing_east: float, bearing_north: float, offset_mi: float
) -> tuple[float, float]:
    """Displace (lat, lon) by offset_mi along a unit (east, north) vector."""
    east = bearing_east * offset_mi
    north = bearing_north * offset_mi
    new_lat = lat + north / MI_PER_DEG_LAT
    coslat = max(math.cos(math.radians(new_lat)), 0.1)
    new_lon = lon + east / (MI_PER_DEG_LAT * coslat)
    return (new_lat, new_lon)


def corridor_points(
    coords: list[tuple[float, float]],
    anchors: list[tuple[int, float, float]],
    total_mi: float,
) -> list[tuple[float, float]]:
    """Grid points hugging the route corridor."""
    cum_d, cum_t = build_point_profile(coords, anchors)
    n_along = max(8, min(MAX_ALONG_SAMPLES, math.ceil(total_mi / 20)))
    points: list[tuple[float, float]] = []
    for i in range(n_along):
        target_m = (i / max(n_along - 1, 1)) * total_mi * METERS_PER_MILE
        idx = max(1, min(len(coords) - 1, _index_of_distance(cum_d, target_m)))
        lat, lon, _ = _position_at(coords, cum_d, cum_t, target_m)
        # road direction at this point -> perpendicular unit vector
        prev = coords[idx - 1]
        d_east_mi = (lon - prev[1]) * MI_PER_DEG_LAT * max(math.cos(math.radians(lat)), 0.1)
        d_north_mi = lat - prev[0]
        norm = math.hypot(d_east_mi, d_north_mi) or 1.0
        unit_east, unit_north = d_east_mi / norm, d_north_mi / norm
        perp_east, perp_north = -unit_north, unit_east
        for off in LATERAL_OFFSETS_MI:
            points.append(_offset_point(lat, lon, perp_east, perp_north, off))
    return points


def _index_of_distance(cum_d: list[float], target_m: float) -> int:
    from bisect import bisect_right

    return max(1, bisect_right(cum_d, target_m) - 1)


def build(
    coords: list[tuple[float, float]],
    anchors: list[tuple[int, float, float]],
    total_mi: float,
    now_utc,
) -> dict:
    """Fetch the corridor forecast and classify every point x hour."""
    points = corridor_points(coords, anchors, total_mi)
    end = now_utc + timedelta(hours=SLIDER_HOURS)
    series_by_point = fetch_hourly(points, now_utc, end)

    hours_utc: list[str] = []
    risk_rows: list[list[int]] = []
    for point in points:
        series = series_by_point.get((round(point[0], 5), round(point[1], 5)))
        if series is None:
            continue
        if not hours_utc:
            times = series.get("time") or []
            hours_utc = [t for t in times if t >= now_utc.strftime("%Y-%m-%dT%H:00")]
            hours_utc = hours_utc[:SLIDER_HOURS]
        row: list[int] = []
        for t in hours_utc:
            hour = datetime_from_iso(t)
            values = _value_at_time(series, hour)
            if values is None:
                row.append(-1)  # unknown — frontend renders as neutral
            else:
                wind, rain_, snow = values
                level = risk.worst(
                    [
                        risk.classify_wind(wind),
                        risk.classify_rain(rain_),
                        risk.classify_snow(snow),
                    ]
                )
                row.append(risk.LEVEL_RANK[level])
        risk_rows.append(row)

    return {
        "points": [{"lat": p[0], "lon": p[1]} for p in points],
        "hours_utc": hours_utc,
        "risk": risk_rows,
        "source": "recommended route corridor",
        "weather_only": True,
    }


def datetime_from_iso(value: str):
    from datetime import datetime, timezone

    return datetime.fromisoformat(value).replace(tzinfo=timezone.utc)


def _value_at_time(series: dict, hour_utc) -> tuple[float, float, float] | None:
    times = series.get("time") or []
    key = hour_utc.strftime("%Y-%m-%dT%H:00")
    try:
        i = times.index(key)
    except ValueError:
        return None
    wind = (series.get("wind") or [None] * len(times))[i]
    rain = (series.get("rain") or [None] * len(times))[i]
    snow = (series.get("snow") or [None] * len(times))[i]
    if wind is None or rain is None or snow is None:
        return None
    return float(wind), float(rain), float(snow)
