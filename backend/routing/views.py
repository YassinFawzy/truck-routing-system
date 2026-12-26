"""API views — staged plan pipeline, plus the compatibility orchestrator.

POST /api/plan/routes/   stage 1: validate -> geocode -> routing ->
                         checkpoints (pure). Saves a partial entry
                         (status "routed") in the plan store and returns
                         geometry + checkpoint positions; no weather yet.
                         Latency ≈ routing only.

POST /api/plan/assess/   stage 2: bulk weather -> classify -> metrics ->
                         recommendation. Merges risk into the stored plan
                         (status "assessed") and returns the full plan
                         payload. 404 when the plan is missing or expired.

POST /api/plan/          compatibility orchestrator: runs both stages in
                         sequence for old clients/tests; removed in a
                         later cleanup once the staged flow is the only
                         consumer.

GET  /api/plan/heatmap/  corridor grid for a stored, assessed plan.

Validation (400 with per-field errors):
  - origin != destination (resolved coordinates within 1 km = same place)
  - load weight > 0, no upper limit (checked in both stages)
  - departure not in the past, not beyond the weather forecast horizon
Service failures map to 502.
"""
from __future__ import annotations

import hashlib
import json
from datetime import datetime, timedelta, timezone

from django.http import HttpResponse, JsonResponse
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_GET, require_POST
from pydantic import BaseModel, ValidationError

from .schemas import PlanAssessRequest, PlanRequest, PlanRoutesRequest
from .services import checkpoints as ckpt
from .services import recommend as rec
from .services import routing as rt
from .services import weather as wx
from .services.geocode import GeoResult, GeocodeError, geocode, local_to_utc
from .services.logctx import new_request_id, request_id, stage_timer
from .services.planstore import attach_heatmap, clear_heatmap, get as planstore_get
from .services.planstore import save as planstore_save
from .services.planstore import update as planstore_update
from .services.routing import RoutingError, haversine_km
from .services.risk import classify_checkpoint
from .services.weather import WeatherError

SAME_PLACE_KM = 1.0
PAST_TOLERANCE = timedelta(minutes=1)


def _error(errors: dict, status: int = 400) -> JsonResponse:
    return JsonResponse({"errors": errors}, status=status)


def _fault(message: str) -> JsonResponse:
    return JsonResponse({"error": message}, status=502)


def _not_found(message: str) -> JsonResponse:
    return JsonResponse({"error": message}, status=404)


def _parse_body(request, model: type[BaseModel]) -> tuple[BaseModel | None, JsonResponse | None]:
    try:
        body = json.loads(request.body or "{}")
    except json.JSONDecodeError:
        return None, _error({"body": ["invalid JSON"]})
    try:
        return model(**body), None
    except ValidationError as exc:
        errors: dict[str, list[str]] = {}
        for e in exc.errors():
            field = ".".join(str(p) for p in e["loc"]) or "body"
            errors.setdefault(field, []).append(e["msg"])
        return None, _error(errors)


def _resolve(
    text: str,
    coords: tuple[float, float] | None,
    tz_name: str | None,
) -> GeoResult:
    """Coords from a place-picker win; otherwise fall back to the geocoder."""
    if coords is not None:
        return GeoResult(
            name=text, admin1=None, country=None,
            lat=coords[0], lon=coords[1], timezone=tz_name,
        )
    return geocode(text)


def _label(g: GeoResult) -> str:
    parts = [g.name]
    if g.admin1:
        parts.append(g.admin1)
    if g.country:
        parts.append(g.country)
    return ", ".join(parts)


@require_GET
def health(request):
    """Liveness probe used by the hosting platform."""
    return JsonResponse({'status': 'ok', 'service': 'truck-routing-backend'})


# --- stage 1: routes -------------------------------------------------------

def _routes_stage(req: PlanRequest) -> tuple[dict | None, JsonResponse | None]:
    """Validate, geocode, route, place checkpoints; store the partial plan."""
    with stage_timer("stage_routes_total"):
        with stage_timer("geocode"):
            try:
                origin_geo = _resolve(req.origin, req.origin_coords, req.origin_timezone)
            except GeocodeError as exc:
                return None, _error({"origin": [str(exc)]})
            try:
                dest_geo = _resolve(req.destination, req.destination_coords, req.destination_timezone)
            except GeocodeError as exc:
                return None, _error({"destination": [str(exc)]})

        if haversine_km(origin_geo.lat, origin_geo.lon, dest_geo.lat, dest_geo.lon) < SAME_PLACE_KM:
            return None, _error({"destination": ["origin and destination resolve to the same place"]})

        # --- departure: local wall-clock at origin -> UTC ------------------
        try:
            departure_local = datetime.fromisoformat(req.departure_local)
        except ValueError:
            return None, _error({"departure_local": ["use ISO format, e.g. 2026-12-25T08:00"]})
        departure_utc = local_to_utc(departure_local, origin_geo.timezone)

        now = datetime.now(timezone.utc)
        if departure_utc < now - PAST_TOLERANCE:
            return None, _error({"departure_local": ["departure is in the past"]})
        horizon_end = wx.forecast_horizon_end(now)
        if departure_utc > horizon_end:
            return None, _error({
                "departure_local": [
                    "departure is beyond the weather forecast horizon "
                    f"(last supported hour: {horizon_end:%Y-%m-%dT%H:%M} UTC)"
                ]
            })

        # --- routes --------------------------------------------------------
        origin_ll = (origin_geo.lat, origin_geo.lon)
        dest_ll = (dest_geo.lat, dest_geo.lon)
        with stage_timer("routing"):
            try:
                routes = rt.fetch_routes(origin_ll, dest_ll)
            except RoutingError as exc:
                return None, _fault(str(exc))
        if not routes:
            return None, _fault("routing service returned no routes")

        # --- checkpoints (pure) --------------------------------------------
        with stage_timer("checkpoints"):
            per_route_ckpts = [
                ckpt.place_checkpoints(route.coords, route.anchors, route.distance_mi, departure_utc)
                for route in routes
            ]

        plan_id = hashlib.sha1(
            "|".join([
                req.origin.lower(), req.destination.lower(),
                departure_utc.isoformat(), str(req.load_weight_lb),
            ]).encode()
        ).hexdigest()[:12]

        route_payloads = []
        routes_internal = []
        for i, (route, cps) in enumerate(zip(routes, per_route_ckpts), start=1):
            route_id = f"route-{i}"
            route_payloads.append({
                "id": route_id,
                "distance_mi": route.distance_mi,
                "duration_h": route.duration_h,
                "geometry": [[c[0], c[1]] for c in route.coords],
                "checkpoints": [
                    {
                        "mile": cp.mile, "lat": cp.lat, "lon": cp.lon,
                        "eta_utc": cp.eta_utc.isoformat(),
                    }
                    for cp in cps
                ],
            })
            routes_internal.append({
                "id": route_id,
                "cps": cps,
                "anchors": route.anchors,
                "distance_mi": route.distance_mi,
                "duration_h": route.duration_h,
            })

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
            "status": "routed",
            "routes": route_payloads,
        }

        meta = {
            "stage": "routed",
            "origin_label": payload["trip"]["origin"],
            "destination_label": payload["trip"]["destination"],
            "origin_coords": payload["trip"]["origin_coords"],
            "destination_coords": payload["trip"]["destination_coords"],
            "departure_utc": departure_utc.isoformat(),
            "generated_at_utc": now.isoformat(),
            "routes_internal": routes_internal,
        }
        planstore_save(plan_id, payload, meta, status="routed")
        return payload, None


# --- stage 2: assess -------------------------------------------------------

def _assess_stage(plan_id: str, load_lb: float) -> tuple[dict | None, JsonResponse | None]:
    """Weather, classification, metrics, recommendation for a stored plan."""
    with stage_timer("stage_assess_total"):
        entry = planstore_get(plan_id)
        meta = entry.get("meta") if entry else None
        if entry is None or not isinstance(meta, dict) or "routes_internal" not in meta:
            return None, _not_found("plan not found or expired — plan the trip again")

        routes_internal = meta["routes_internal"]
        now = datetime.now(timezone.utc)

        # --- one bulk weather call for ALL routes' checkpoints -------------
        all_points: list[tuple[float, float]] = []
        min_eta = max_eta = None
        for entry_route in routes_internal:
            for cp in entry_route["cps"]:
                all_points.append((cp.lat, cp.lon))
                if min_eta is None or cp.eta_utc < min_eta:
                    min_eta = cp.eta_utc
                if max_eta is None or cp.eta_utc > max_eta:
                    max_eta = cp.eta_utc

        weather_start = max(min_eta, now)
        weather_end = min(max_eta, wx.forecast_horizon_end(now))
        with stage_timer("weather"):
            try:
                series_by_point = wx.fetch_hourly(all_points, weather_start, weather_end)
            except WeatherError as exc:
                return None, _fault(str(exc))

        # --- classify + metrics + ranking ----------------------------------
        with stage_timer("classify"):
            route_payloads = []
            metric_inputs = []
            route_warnings: dict[str, list[str]] = {}

            for i, entry_route in enumerate(routes_internal, start=1):
                route_id = entry_route["id"]
                warnings: list[str] = []
                owned_levels: list[tuple[float, str | None]] = []
                checkpoint_json = []
                for cp in entry_route["cps"]:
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
                metrics = rec.route_metrics(owned_levels, entry_route["distance_mi"])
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

                route_warnings[route_id] = warnings
                metric_inputs.append((route_id, metrics, entry_route["duration_h"]))
                route_payloads.append({
                    "id": route_id,
                    "distance_mi": entry_route["distance_mi"],
                    "duration_h": entry_route["duration_h"],
                    # geometry rides in the stored plan payload from stage 1
                    "geometry": entry["plan"]["routes"][i - 1]["geometry"],
                    "checkpoints": checkpoint_json,
                    "risk_miles": {k: v for k, v in metrics.risk_miles.items()},
                    "unknown_miles": metrics.unknown_miles,
                    "avg_risk": metrics.avg_risk,
                    "blocked": metrics.blocked,
                    "unusable": metrics.unusable,
                })

            recommended_id, reasons, plan_warnings = rec.recommend(metric_inputs)
            if len(routes_internal) < 3:
                plan_warnings.append(
                    f"routing service returned {len(routes_internal)} distinct routes"
                )

        for rp in route_payloads:
            rp["recommended"] = rp["id"] == recommended_id
            rp["warnings"] = route_warnings[rp["id"]]

        payload = {
            "plan_id": plan_id,
            "trip": {
                "origin": meta["origin_label"],
                "destination": meta["destination_label"],
                "origin_coords": meta["origin_coords"],
                "destination_coords": meta["destination_coords"],
                "departure_utc": meta["departure_utc"],
                "load_weight_lb": load_lb,
                "generated_at_utc": meta["generated_at_utc"],
            },
            "routes": route_payloads,
            "recommendation": {
                "route_id": recommended_id,
                "reasons": reasons,
                "warnings": plan_warnings,
            },
        }

        # Store the assessed plan; heatmap meta follows the recommended route.
        recommended_index = next(
            i for i, rp in enumerate(route_payloads) if rp["id"] == recommended_id
        )
        planstore_update(
            plan_id,
            plan=payload,
            status="assessed",
            meta={
                "stage": "assessed",
                "coords": payload["routes"][recommended_index]["geometry"],
                "anchors": routes_internal[recommended_index]["anchors"],
                "total_mi": payload["routes"][recommended_index]["distance_mi"],
            },
        )
        # A re-assessment can move the recommendation; a corridor grid cached
        # for the previous route would be stale, so drop it.
        clear_heatmap(plan_id)
        return payload, None


# --- views -----------------------------------------------------------------

@csrf_exempt
@require_POST
def plan_routes(request):
    """Stage 1: geometry + checkpoint positions, no weather risk yet."""
    request_id.set(new_request_id())
    req, err = _parse_body(request, PlanRoutesRequest)
    if err:
        return err
    payload, error = _routes_stage(req)
    return error if error else JsonResponse(payload)


@csrf_exempt
@require_POST
def plan_assess(request):
    """Stage 2: weather risk + recommendation for a stored plan."""
    request_id.set(new_request_id())
    req, err = _parse_body(request, PlanAssessRequest)
    if err:
        return err
    payload, error = _assess_stage(req.plan_id, req.load_weight_lb)
    return error if error else JsonResponse(payload)


@csrf_exempt
@require_POST
def plan(request):
    """Compatibility orchestrator over the two staged endpoints.

    Kept so old clients/tests don't break; remove once the staged flow is
    the only consumer.
    """
    request_id.set(new_request_id())
    req, err = _parse_body(request, PlanRequest)
    if err:
        return err
    routed, error = _routes_stage(req)
    if error:
        return error
    assessed, error = _assess_stage(routed["plan_id"], req.load_weight_lb)
    return error if error else JsonResponse(assessed)


def plan_heatmap(request):
    plan_id = request.GET.get("plan_id", "")
    entry = planstore_get(plan_id) if plan_id else None
    if entry is None or "coords" not in entry.get("meta", {}):
        return _not_found("plan not found, expired, or not yet assessed — plan the trip again")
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
    heatmap_payload: HttpResponse = JsonResponse(entry["heatmap"])
    return heatmap_payload
