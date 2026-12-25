"""OpenRouteService directions adapter (driving-hgv truck profile).

Endpoint note (verified 2026-12): api.openrouteservice.org is GONE (410
since 2026-11-24). The unified HeiGIT host is
https://api.heigit.org/openrouteservice/v2 — configurable via ORS_BASE_URL.

Three-route strategy — an escalation ladder toward 3 distinct routes:
  - SHORT trips (< 95 km): the alternative_routes algorithm (share_factor
    0.6 does NOT guarantee distinctness — results are deduped), then, if
    fewer than 3 distinct routes, supplemented with the corridor strategy.
  - LONG trips: direct route first, then corridor alternatives through
    via-points displaced perpendicular to the origin-destination line.
  - Via candidates vary by side (±), offset (12% → 6% → 18% → 3% of the
    straight-line distance) and anchor position (50% → 40% → 60% along the
    line). Each batch of two side calls runs concurrently. The ladder stops
    as soon as 3 distinct routes are accepted — extra ORS calls only happen
    when the earlier candidates failed, were unsnappable, or duplicated
    an accepted route.
  - Distinctness: a candidate whose geometry shares > ~90% of its length
    with an already-accepted route is discarded (dedupe_routes).
  - ORS snaps via-points within 350 m, so an unsnappable via point is
    retried with a halved offset (twice) before the candidate is skipped.

Honest limit (kept, not hidden): some origin/destination pairs physically
have only 1–2 truck-viable roads. The ladder is best-effort; when fewer
than 3 distinct routes exist, the caller keeps the plan warning so the UI
states it plainly.

Transport hardening (first-fail diagnosis, B2):
  - ONE shared requests.Session (connection pooling, DNS/TLS reuse) —
    module-style calls paid a fresh handshake per request.
  - One retry with short backoff on transport errors and 5xx ONLY; 4xx
    validation errors (unsnappable points) are never retried.
  - Per-call timeout 25 s (was 40 s) so worst-case routing fits the
    frontend budget.

Geometry comes back as a GeoJSON LineString (format=geojson) and step
way_points are GLOBAL indices into the route geometry, continuous across
segments — verified live. Internal coordinate order is (lat, lon);
ORS wants [lon, lat] on input.
"""
from __future__ import annotations

import math
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass

import requests

from django.conf import settings

from .cache import TTLCache
from .logctx import log_event

METERS_PER_MILE = 1609.344
KM_PER_DEG_LAT = 111.32
SHORT_TRIP_KM = 95.0  # stay under the ~100 km alternative_routes server limit
VIA_FRACTION = 0.12
VIA_MIN_KM = 5.0
VIA_MAX_KM = 100.0
VIA_OFFSET_FRACTIONS = (1.0, 0.5, 1.5, 0.25)  # × the base offset
VIA_ANCHORS = (0.5, 0.4, 0.6)  # position along the origin-destination line
DUPLICATE_SHARE = 0.9  # shared-length fraction above which routes are twins

ORS_TIMEOUT_S = 25
RETRY_ATTEMPTS = 2  # first attempt + one retry
RETRY_BACKOFF_S = 0.5

# Replans of the same trip are common (changed load, retried assessment);
# routing is the slowest stage, so cache route sets briefly by OD pair.
ROUTE_TTL_SECONDS = 900  # 15 minutes
_route_cache = TTLCache(ttl_seconds=ROUTE_TTL_SECONDS)

_session = requests.Session()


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
    origin: tuple[float, float],
    dest: tuple[float, float],
    offset_km: float,
    side: int,
    anchor: float = 0.5,
) -> tuple[float, float]:
    """Point near the origin-dest line, displaced perpendicular.

    Flat local approximation — plenty for corridor generation.
    side: +1 (left) or -1 (right). anchor: fraction along the line
    (0.5 = midpoint).
    """
    lat_o, lon_o = origin
    lat_d, lon_d = dest
    dlat = lat_d - lat_o
    dlon = lon_d - lon_o
    mid_lat = lat_o + dlat * anchor
    mid_lon = lon_o + dlon * anchor
    # perpendicular in local tangent plane, normalized
    norm = math.hypot(dlat, dlon) or 1.0
    perp_lat = -dlon / norm * side
    perp_lon = dlat / norm * side
    lat = mid_lat + offset_km * perp_lat / KM_PER_DEG_LAT
    lon = mid_lon + offset_km * perp_lon / (
        KM_PER_DEG_LAT * max(math.cos(math.radians(mid_lat)), 0.1)
    )
    return (lat, lon)


def _headers() -> dict:
    return {
        "Authorization": settings.ORS_API_KEY,
        "Content-Type": "application/json",
    }


def _error_detail(resp: requests.Response) -> str:
    try:
        return resp.json().get("error", {}).get("message", "")[:200]
    except Exception:
        return resp.text[:200]


def _ors_post(url: str, body: dict, purpose: str) -> dict:
    """One ORS directions POST with one retry on transport/5xx failures.

    4xx validation errors (unsnappable points) are never retried — the
    caller interprets them (offset halving, candidate skipping).
    """
    last_exc: RoutingError | None = None
    for attempt in range(1, RETRY_ATTEMPTS + 1):
        started = time.perf_counter()
        status = "unreachable"
        try:
            resp = _session.post(url, headers=_headers(), json=body, timeout=ORS_TIMEOUT_S)
        except requests.RequestException as exc:
            last_exc = RoutingError(f"routing service unreachable: {exc}")
        else:
            status = resp.status_code
            if resp.status_code == 200:
                log_event("ors", purpose=purpose, attempt=attempt, http=200,
                          elapsed_ms=round((time.perf_counter() - started) * 1000))
                return resp.json()
            if resp.status_code >= 500:
                last_exc = RoutingError(
                    f"routing service error (HTTP {resp.status_code}): {_error_detail(resp)}"
                )
            else:
                # 4xx — a validation error; retrying cannot help.
                log_event("ors", purpose=purpose, attempt=attempt, http=resp.status_code,
                          elapsed_ms=round((time.perf_counter() - started) * 1000))
                raise RoutingError(
                    f"routing service error (HTTP {resp.status_code}): {_error_detail(resp)}"
                )
        log_event("ors", purpose=purpose, attempt=attempt, status=status,
                  elapsed_ms=round((time.perf_counter() - started) * 1000))
        if attempt < RETRY_ATTEMPTS:
            time.sleep(RETRY_BACKOFF_S)
    raise last_exc or RoutingError("routing service failed")


def _directions_url() -> str:
    return f"{settings.ORS_BASE_URL}/directions/driving-hgv/geojson"


def _coordinates_ll(origin: tuple[float, float], dest: tuple[float, float]) -> list[list[float]]:
    return [[origin[1], origin[0]], [dest[1], dest[0]]]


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


# --- distinctness (dedupe) -------------------------------------------------

def _resample(coords: list[tuple[float, float]], n: int = 200) -> list[tuple[float, float]]:
    """n points evenly spaced by cumulative great-circle length."""
    if len(coords) <= n:
        return list(coords)
    cum: list[float] = [0.0]
    for i in range(1, len(coords)):
        cum.append(cum[i - 1] + haversine_km(*coords[i - 1], *coords[i]))
    total = cum[-1]
    if total <= 0:
        return list(coords)
    out: list[tuple[float, float]] = []
    target_i = 0
    for k in range(n):
        target = total * k / (n - 1)
        while target_i < len(cum) - 1 and cum[target_i] < target:
            target_i += 1
        out.append(coords[target_i])
    return out


def _shared_fraction(a: RouteGeometry, b: RouteGeometry, tol_km: float = 0.15) -> float:
    """Fraction of a's resampled points that lie within tol_km of b's."""
    samples_a = _resample(a.coords)
    samples_b = _resample(b.coords)
    if not samples_a or not samples_b:
        return 0.0
    tol2 = tol_km * tol_km
    near = 0
    for (lat, lon) in samples_a:
        for (blat, blon) in samples_b:
            mid = (lat + blat) / 2
            dlat_km = (blat - lat) * KM_PER_DEG_LAT
            dlon_km = (blon - lon) * KM_PER_DEG_LAT * max(math.cos(math.radians(mid)), 0.1)
            if dlat_km * dlat_km + dlon_km * dlon_km <= tol2:
                near += 1
                break
    return near / len(samples_a)


def dedupe_routes(candidates: list[RouteGeometry], accepted: list[RouteGeometry]) -> list[RouteGeometry]:
    """Candidates that are genuinely distinct from `accepted` and from each
    other, in order. A candidate sharing more than DUPLICATE_SHARE of its
    length with an already-kept route is discarded (share_factor does not
    guarantee distinctness).
    """
    out: list[RouteGeometry] = []
    for candidate in candidates:
        pool = accepted + out
        if any(_shared_fraction(candidate, kept) > DUPLICATE_SHARE for kept in pool):
            continue
        out.append(candidate)
    return out


# --- corridor candidates ---------------------------------------------------

def _fetch_via_route(
    origin: tuple[float, float],
    dest: tuple[float, float],
    straight_km: float,
    side: int,
    offset_fraction: float,
    anchor: float,
) -> RouteGeometry | None:
    """One corridor candidate; unsnappable via points halve their offset."""
    base = max(VIA_MIN_KM, min(VIA_MAX_KM, straight_km * VIA_FRACTION))
    attempt_offset = max(VIA_MIN_KM, min(VIA_MAX_KM, base * offset_fraction))
    data: dict | None = None
    for _attempt in range(3):  # halve the offset on unsnappable via points
        via = _via_point(origin, dest, attempt_offset, side, anchor)
        body = [
            [origin[1], origin[0]],
            [via[1], via[0]],
            [dest[1], dest[0]],
        ]
        try:
            data = _ors_post(_directions_url(), {"coordinates": body, "instructions": True}, "via")
            break
        except RoutingError as exc:
            if "routable point" in str(exc) and attempt_offset > VIA_MIN_KM:
                attempt_offset = max(VIA_MIN_KM, attempt_offset / 2)
                continue
            return None
    if data and data.get("features"):
        return _parse_route(data["features"][0])
    return None


def _fetch_via_batch(
    origin: tuple[float, float],
    dest: tuple[float, float],
    straight_km: float,
    offset_fraction: float,
    anchor: float,
) -> list[RouteGeometry]:
    """Both sides of one (offset, anchor) candidate, fetched concurrently."""
    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [
            pool.submit(_fetch_via_route, origin, dest, straight_km, side, offset_fraction, anchor)
            for side in (+1, -1)
        ]
        routes = []
        for future in futures:
            route = future.result()
            if route is not None:
                routes.append(route)
    return routes


def _via_candidates() -> list[tuple[float, float]]:
    """(offset_fraction, anchor) pairs in escalation order."""
    return [(f, a) for a in VIA_ANCHORS for f in VIA_OFFSET_FRACTIONS]


def _clone_routes(routes: list[RouteGeometry]) -> list[RouteGeometry]:
    return [
        RouteGeometry(coords=list(r.coords), anchors=list(r.anchors),
                      distance_mi=r.distance_mi, duration_h=r.duration_h)
        for r in routes
    ]


def fetch_routes(
    origin: tuple[float, float], dest: tuple[float, float]
) -> list[RouteGeometry]:
    """Up to 3 distinct routes between two (lat, lon) points, best effort."""
    cache_key = (
        (round(origin[0], 4), round(origin[1], 4)),
        (round(dest[0], 4), round(dest[1], 4)),
    )
    cached = _route_cache.get(cache_key)
    if cached is not None:
        log_event("routes_cache", outcome="hit")
        return _clone_routes(cached)

    accepted: list[RouteGeometry] = _fetch_routes_uncached(origin, dest)
    _route_cache.set(cache_key, accepted)
    log_event("routes", routes=len(accepted))
    return _clone_routes(accepted)


def _fetch_routes_uncached(
    origin: tuple[float, float], dest: tuple[float, float]
) -> list[RouteGeometry]:
    straight_km = haversine_km(origin[0], origin[1], dest[0], dest[1])
    accepted: list[RouteGeometry] = []

    # Short trips: try the server's alternative_routes first, deduped.
    if straight_km < SHORT_TRIP_KM:
        try:
            data = _ors_post(
                _directions_url(),
                {
                    "coordinates": _coordinates_ll(origin, dest),
                    "instructions": True,
                    "alternative_routes": {"target_count": 3, "share_factor": 0.6},
                },
                "alternatives",
            )
            candidates = [_parse_route(f) for f in data.get("features", [])]
            accepted = dedupe_routes(candidates, [])
        except RoutingError:
            accepted = []  # fall through to the direct + ladder path

    # Direct route + corridor ladder until 3 distinct routes or exhausted.
    if len(accepted) < 3:
        data = _ors_post(
            _directions_url(),
            {"coordinates": _coordinates_ll(origin, dest), "instructions": True},
            "direct",
        )
        if not data.get("features"):
            raise RoutingError("routing service returned no routes")
        accepted.extend(dedupe_routes([_parse_route(data["features"][0])], accepted))

        for offset_fraction, anchor in _via_candidates():
            if len(accepted) >= 3:
                break
            batch = _fetch_via_batch(origin, dest, straight_km, offset_fraction, anchor)
            accepted.extend(dedupe_routes(batch, accepted))

    if not accepted:
        raise RoutingError("routing service returned no routes")
    return accepted


def clear_cache() -> None:
    """Test helper — drops all cached route sets."""
    _route_cache.clear()
