"""OpenRouteService directions adapter (driving-hgv truck profile).

Endpoint note (verified 2026-12): api.openrouteservice.org is GONE (410
since 2026-11-24). The unified HeiGIT host is
https://api.heigit.org/openrouteservice/v2 — configurable via ORS_BASE_URL.

Three-route strategy (verified against the live API):
  - The alternative_routes algorithm is limited by the server to routes
    under ~100 km. For SHORT trips we request it directly with
    target_count=3 (returns up to 3 routes in one call).
  - For LONG trips we build corridor alternatives ourselves: the direct
    route plus two routes forced through via-points displaced
    perpendicular to the origin-destination line (offset = 12% of the
    straight-line distance, clamped to [5, 100] km). ORS snaps via-points
    within 350 m, so an unsnappable via point is retried with a halved
    offset (twice) before the route is skipped.

Geometry comes back as a GeoJSON LineString (format=geojson) and step
way_points are GLOBAL indices into the route geometry, continuous across
segments — verified live. Internal coordinate order is (lat, lon);
ORS wants [lon, lat] on input.
"""
from __future__ import annotations

import math
from dataclasses import dataclass

import requests

from django.conf import settings

METERS_PER_MILE = 1609.344
KM_PER_DEG_LAT = 111.32
SHORT_TRIP_KM = 95.0  # stay under the ~100 km alternative_routes server limit
VIA_FRACTION = 0.12
VIA_MIN_KM = 5.0
VIA_MAX_KM = 100.0


class RoutingError(Exception):
    """Raised when the routing service fails or yields nothing usable."""


@dataclass(frozen=True)
class RouteGeometry:
    coords: list[tuple[float, float]]  # [(lat, lon), ...]
    anchors: list[tuple[int, float, float]]  # [(geometry_index, cum_dist_m, cum_dur_s)]
    distance_mi: float
    duration_h: float


def haversine_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    from math import asin, cos, radians, sin, sqrt

    p1, p2 = radians(lat1), radians(lat2)
    dp = radians(lat2 - lat1)
    dl = radians(lon2 - lon1)
    a = sin(dp / 2) ** 2 + cos(p1) * cos(p2) * sin(dl / 2) ** 2
    return 2 * 6371.0 * asin(math.sqrt(a))


def _via_point(
    origin: tuple[float, float], dest: tuple[float, float], offset_km: float, side: int
) -> tuple[float, float]:
    """Point near the origin-dest midpoint, displaced perpendicular.

    Flat local approximation — plenty for corridor generation.
    side: +1 (left) or -1 (right).
    """
    lat_o, lon_o = origin
    lat_d, lon_d = dest
    mid_lat, mid_lon = (lat_o + lat_d) / 2, (lon_o + lon_d) / 2
    dlat = lat_d - lat_o
    dlon = lon_d - lon_o
    # perpendicular in local tangent plane, normalized
    norm = math.hypot(dlat, dlon) or 1.0
    perp_lat = -dlon / norm * side
    perp_lon = dlat / norm * side
    lat = mid_lat + offset_km * perp_lat / KM_PER_DEG_LAT
    lon = mid_lon + offset_km * perp_lon / (
        KM_PER_DEG_LAT * max(math.cos(math.radians(mid_lat)), 0.1)
    )
    return (lat, lon)


def _post_directions(coordinates: list[list[float]]) -> dict:
    """One ORS directions call (geojson, hgv profile). Raises RoutingError."""
    url = f"{settings.ORS_BASE_URL}/directions/driving-hgv/geojson"
    try:
        resp = requests.post(
            url,
            headers={
                "Authorization": settings.ORS_API_KEY,
                "Content-Type": "application/json",
            },
            json={"coordinates": coordinates, "instructions": True},
            timeout=40,
        )
    except requests.RequestException as exc:
        raise RoutingError(f"routing service unreachable: {exc}") from exc
    if resp.status_code != 200:
        detail = ""
        try:
            detail = resp.json().get("error", {}).get("message", "")[:200]
        except Exception:
            detail = resp.text[:200]
        raise RoutingError(f"routing service error (HTTP {resp.status_code}): {detail}")
    return resp.json()


def _parse_route(feature: dict) -> RouteGeometry:
    """GeoJSON feature -> RouteGeometry with global-index anchors."""
    coords = [(c[1], c[0]) for c in feature["geometry"]["coordinates"]]
    summary = feature["properties"]["summary"]
    anchors = [(0, 0.0, 0.0)]
    cum_d = 0.0
    cum_t = 0.0
    for segment in feature["properties"]["segments"]:
        for step in segment["steps"]:
            wp = step["way_points"]
            end = wp[-1]
            if end <= anchors[-1][0]:
                continue  # zero-length arrival steps etc.
            cum_d += float(step["distance"])
            cum_t += float(step["duration"])
            anchors.append((end, cum_d, cum_t))
    last_idx = len(coords) - 1
    if anchors[-1][0] != last_idx:
        anchors.append((last_idx, float(summary["distance"]), float(summary["duration"])))
    return RouteGeometry(
        coords=coords,
        anchors=anchors,
        distance_mi=float(summary["distance"]) / METERS_PER_MILE,
        duration_h=float(summary["duration"]) / 3600.0,
    )


def _fetch_via_routes(
    origin: tuple[float, float],
    dest: tuple[float, float],
    straight_km: float,
) -> list[RouteGeometry]:
    """Two corridor routes through displaced via-points, with fallbacks."""
    offset_km = max(VIA_MIN_KM, min(VIA_MAX_KM, straight_km * VIA_FRACTION))
    routes: list[RouteGeometry] = []
    for side in (+1, -1):
        attempt_offset = offset_km
        for _attempt in range(3):  # halve the offset on unsnappable via points
            via = _via_point(origin, dest, attempt_offset, side)
            body = [
                [origin[1], origin[0]],
                [via[1], via[0]],
                [dest[1], dest[0]],
            ]
            try:
                data = _post_directions(body)
                break
            except RoutingError as exc:
                if "routable point" in str(exc) and attempt_offset > VIA_MIN_KM:
                    attempt_offset /= 2
                    continue
                data = None
                break
        if data and data.get("features"):
            routes.append(_parse_route(data["features"][0]))
    return routes


def fetch_routes(
    origin: tuple[float, float], dest: tuple[float, float]
) -> list[RouteGeometry]:
    """Up to 3 routes between two (lat, lon) points."""
    straight_km = haversine_km(origin[0], origin[1], dest[0], dest[1])
    o_ll = [origin[1], origin[0]]
    d_ll = [dest[1], dest[0]]

    if straight_km < SHORT_TRIP_KM:
        data = _post_directions_with_alternatives(o_ll, d_ll)
        routes = [_parse_route(f) for f in data.get("features", [])]
        if routes:
            return routes
        # fall through to the long-trip path if alternatives came back empty

    routes = []
    data = _post_directions([o_ll, d_ll])
    if not data.get("features"):
        raise RoutingError("routing service returned no routes")
    routes.append(_parse_route(data["features"][0]))
    routes.extend(_fetch_via_routes(origin, dest, straight_km))
    return routes


def _post_directions_with_alternatives(o_ll: list[float], d_ll: list[float]) -> dict:
    url = f"{settings.ORS_BASE_URL}/directions/driving-hgv/geojson"
    try:
        resp = requests.post(
            url,
            headers={
                "Authorization": settings.ORS_API_KEY,
                "Content-Type": "application/json",
            },
            json={
                "coordinates": [o_ll, d_ll],
                "instructions": True,
                "alternative_routes": {"target_count": 3, "share_factor": 0.6},
            },
            timeout=40,
        )
    except requests.RequestException as exc:
        raise RoutingError(f"routing service unreachable: {exc}") from exc
    if resp.status_code != 200:
        detail = ""
        try:
            detail = resp.json().get("error", {}).get("message", "")[:200]
        except Exception:
            detail = resp.text[:200]
        raise RoutingError(f"routing service error (HTTP {resp.status_code}): {detail}")
    return resp.json()
