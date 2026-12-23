"""API views: POST /api/plan/ runs the full pipeline; /api/plan/heatmap/
serves the corridor grid for a stored plan.

Pipeline: geocode -> validate -> route (ORS hgv) -> checkpoints (spacing +
ETA) -> weather (ONE bulk call for all routes' checkpoints) -> classify
(risk) -> metrics + recommendation -> response.

Validation (400 with per-field errors):
  - origin != destination (resolved coordinates within 1 km = same place)
  - load weight > 0, no upper limit
  - departure not in the past, not beyond the 16-day forecast horizon
Service failures map to 502.
"""
from __future__ import annotations

import hashlib
import json
from datetime import datetime, timedelta, timezone

from django.http import JsonResponse
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_GET, require_POST
from pydantic import ValidationError

from .schemas import PlanRequest
from .services import checkpoints as ckpt
from .services import recommend as rec
from .services import routing as rt
from .services import weather as wx
from .services.geocode import GeocodeError, geocode, local_to_utc
from .services.planstore import attach_heatmap, get as planstore_get, save as planstore_save
from .services.routing import RoutingError, haversine_km
from .services.risk import classify_checkpoint
from .services.weather import WeatherError

SAME_PLACE_KM = 1.0
PAST_TOLERANCE = timedelta(minutes=1)


def _error(errors: dict, status: int = 400) -> JsonResponse:
    return JsonResponse({"errors": errors}, status=status)


def _fault(message: str) -> JsonResponse:
    return JsonResponse({"error": message}, status=502)


@require_GET
def health(request):
    """Liveness probe used by the frontend and the hosting platform."""
    return JsonResponse({'status': 'ok', 'service': 'truck-routing-backend'})


@csrf_exempt
@require_POST
def plan(request):
    try:
        body = json.loads(request.body or "{}")
    except json.JSONDecodeError:
        return _error({"body": ["invalid JSON"]})

    try:
        req = PlanRequest(**body)
    except ValidationError as exc:
        errors: dict[str, list[str]] = {}
        for e in exc.errors():
            field = ".".join(str(p) for p in e["loc"]) or "body"
            errors.setdefault(field, []).append(e["msg"])
        return _error(errors)

    # --- geocode -----------------------------------------------------------
    try:
        origin_geo = geocode(req.origin)
    except GeocodeError as exc:
        return _error({"origin": [str(exc)]})
    try:
        dest_geo = geocode(req.destination)
    except GeocodeError as exc:
        return _error({"destination": [str(exc)]})

    if haversine_km(origin_geo.lat, origin_geo.lon, dest_geo.lat, dest_geo.lon) < SAME_PLACE_KM:
        return _error({"destination": ["origin and destination resolve to the same place"]})

    # --- departure: local wall-clock at origin -> UTC ----------------------
    try:
        departure_local = datetime.fromisoformat(req.departure_local)
    except ValueError:
        return _error({"departure_local": ["use ISO format, e.g. 2026-12-25T08:00"]})
    departure_utc = local_to_utc(departure_local, origin_geo.timezone)

    now = datetime.now(timezone.utc)
    if departure_utc < now - PAST_TOLERANCE:
        return _error({"departure_local": ["departure is in the past"]})
    horizon_end = wx.forecast_horizon_end(now)
    if departure_utc > horizon_end:
        return _error({
            "departure_local": [
                "departure is beyond the weather forecast horizon "
                f"(last supported hour: {horizon_end:%Y-%m-%dT%H:%M} UTC)"
            ]
        })

    # --- routes ------------------------------------------------------------
    origin_ll = (origin_geo.lat, origin_geo.lon)
    dest_ll = (dest_geo.lat, dest_geo.lon)
    try:
        routes = rt.fetch_routes(origin_ll, dest_ll)
    except RoutingError as exc:
        return _fault(str(exc))
    if not routes:
        return _fault("routing service returned no routes")

    # --- checkpoints + one bulk weather call for ALL routes ----------------
    per_route_ckpts = []
    all_points: list[tuple[float, float]] = []
    min_eta = max_eta = None
    for route in routes:
        cps = ckpt.place_checkpoints(
            route.coords, route.anchors, route.distance_mi, departure_utc
        )
        per_route_ckpts.append(cps)
        for cp in cps:
            all_points.append((cp.lat, cp.lon))
            if min_eta is None or cp.eta_utc < min_eta:
                min_eta = cp.eta_utc
            if max_eta is None or cp.eta_utc > max_eta:
                max_eta = cp.eta_utc

    weather_start = max(min_eta, now)
    weather_end = min(max_eta, wx.forecast_horizon_end(now))
    try:
        series_by_point = wx.fetch_hourly(all_points, weather_start, weather_end)
    except WeatherError as exc:
        return _fault(str(exc))

    # --- classify + metrics + ranking --------------------------------------
    load_lb = req.load_weight_lb
    route_payloads = []
    metric_inputs = []
    route_warnings: dict[str, list[str]] = {}

    for i, (route, cps) in enumerate(zip(routes, per_route_ckpts), start=1):
        warnings: list[str] = []
        owned_levels: list[tuple[float, str | None]] = []
        checkpoint_json = []
        for cp in cps:
            series = series_by_point.get((round(cp.lat, 5), round(cp.lon, 5)))
            values = wx.value_at(series, cp.eta_utc) if series else None
            if values is None:
                owned_levels.append((cp.owned_miles, None))
                checkpoint_json.append({
                    "mile": cp.mile, "lat": cp.lat, "lon": cp.lon,
                    "eta_utc": cp.eta_utc.isoformat(),
                    "unknown": True,
                })
                continue
            wind, rain_hr, snow = values
            risk = classify_checkpoint(wind, rain_hr, snow, load_lb)
            owned_levels.append((cp.owned_miles, risk.level))
            checkpoint_json.append({
                "mile": cp.mile, "lat": cp.lat, "lon": cp.lon,
                "eta_utc": cp.eta_utc.isoformat(),
                "wind_mph": wind, "rain_in_hr": rain_hr, "snow_in_hr": snow,
                "levels": {"wind": risk.wind, "rain": risk.rain, "snow": risk.snow},
                "level": risk.level, "no_travel": risk.no_travel,
                "rule": risk.rule, "unknown": False,
            })
        if any(c.get("unknown") for c in checkpoint_json):
            unknown = sum(1 for c in checkpoint_json if c.get("unknown"))
            warnings.append(
                f"no forecast available for {unknown} of {len(checkpoint_json)} checkpoints"
            )
        metrics = rec.route_metrics(owned_levels, route.distance_mi)
        if metrics.blocked:
            worst_cp = next(
                (c for c in checkpoint_json if c.get("no_travel")), checkpoint_json[0]
            )
            warnings.append(
                f"No-Travel conditions at mile {worst_cp['mile']:.0f} "
                f"({worst_cp.get('rule') or 'weather thresholds exceeded'})"
            )
        if metrics.unusable:
            warnings.append("insufficient forecast data for most of this route")

        route_id = f"route-{i}"
        route_warnings[route_id] = warnings
        metric_inputs.append((route_id, metrics, route.duration_h))
        route_payloads.append({
            "id": route_id,
            "distance_mi": route.distance_mi,
            "duration_h": route.duration_h,
            "geometry": [[c[0], c[1]] for c in route.coords],
            "checkpoints": checkpoint_json,
            "risk_miles": {k: v for k, v in metrics.risk_miles.items()},
            "unknown_miles": metrics.unknown_miles,
            "avg_risk": metrics.avg_risk,
            "blocked": metrics.blocked,
            "unusable": metrics.unusable,
        })

    recommended_id, reasons, plan_warnings = rec.recommend(metric_inputs)
    if len(routes) < 3:
        plan_warnings.append(
            f"routing service returned {len(routes)} distinct routes"
        )

    for rp in route_payloads:
        rp["recommended"] = rp["id"] == recommended_id
        rp["warnings"] = route_warnings[rp["id"]]

    recommended = next(r for r in route_payloads if r["id"] == recommended_id)
    plan_id = hashlib.sha1(
        "|".join([
            req.origin.lower(), req.destination.lower(),
            departure_utc.isoformat(), str(req.load_weight_lb),
        ]).encode()
    ).hexdigest()[:12]

    payload = {
        "plan_id": plan_id,
        "trip": {
            "origin": _label(origin_geo),
            "destination": _label(dest_geo),
            "origin_coords": [origin_geo.lat, origin_geo.lon],
            "destination_coords": [dest_geo.lat, dest_geo.lon],
            "departure_utc": departure_utc.isoformat(),
            "load_weight_lb": req.load_weight_lb,
            "generated_at_utc": now.isoformat(),
        },
        "routes": route_payloads,
        "recommendation": {
            "route_id": recommended_id,
            "reasons": reasons,
            "warnings": plan_warnings,
        },
    }

    planstore_save(plan_id, payload, {
        "coords": recommended["geometry"],
        "anchors": routes[route_payloads.index(recommended)].anchors,
        "total_mi": recommended["distance_mi"],
    })
    return JsonResponse(payload)


def _label(g) -> str:
    parts = [g.name]
    if g.admin1:
        parts.append(g.admin1)
    if g.country:
        parts.append(g.country)
    return ", ".join(parts)


@require_GET
def plan_heatmap(request):
    plan_id = request.GET.get("plan_id", "")
    entry = planstore_get(plan_id) if plan_id else None
    if entry is None:
        return JsonResponse(
            {"error": "plan not found or expired — run POST /api/plan again"},
            status=404,
        )
    if entry.get("heatmap") is None:
        from .services import heatmap as hm

        meta = entry["meta"]
        heatmap = hm.build(
            [tuple(c) for c in meta["coords"]],
            meta["anchors"],
            meta["total_mi"],
            datetime.now(timezone.utc),
        )
        attach_heatmap(plan_id, heatmap)
        entry = planstore_get(plan_id) or entry
    return JsonResponse(entry["heatmap"])
