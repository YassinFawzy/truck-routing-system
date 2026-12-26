"""Open-Meteo forecast adapter — bulk multi-point hourly, all UTC.

Verified live (2026-12): many locations in ONE call (comma-separated
latitudes/longitudes), wind in mph via wind_speed_unit, rain AND snowfall
in inches via precipitation_unit, hourly timestamps in UTC via timezone=UTC.

Verified live: forecast_days is MUTUALLY EXCLUSIVE with start_hour/end_hour
(HTTP 400), and the allowed hourly range is [today 00:00 UTC, today 00:00
+ 383 h] — i.e. a 16-day horizon anchored at midnight today. We therefore
pass only start_hour/end_hour and clamp the window into that range; ETAs
beyond the clamp come back as missing values (the plan flags them unknown).

Note the response is a JSON array (one object per location) for
multi-location requests and a single object for one location — normalized
to a list here either way.
"""
from __future__ import annotations

import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone

import requests

from django.conf import settings

from .cache import TTLCache
from .logctx import log_event

FORECAST_HORIZON_DAYS = 11  # validation window: every local hour of picker day +9
# (met.no covers ~9.5 days from now; hours beyond it yield unknown checkpoints,
# which the assess pipeline already handles as "sparse forecast".)
HOURLY_VARS = ("wind_speed_10m", "rain", "snowfall")
_CACHE = TTLCache(ttl_seconds=900)
WEATHER_TIMEOUT_S = 30

# met.no unit conversions and snow estimation
_MS_TO_MPH = 2.2369362920544
_MM_TO_IN = 0.039370078740157
_SNOW_WATER_RATIO = 10.0  # depth inches per water-equivalent inch
_RAIN_ABOVE_C = 0.5  # precipitation counts as rain above this air temperature

_session = requests.Session()


class WeatherError(Exception):
    """Raised when the weather service fails."""


def forecast_window(now_utc: datetime) -> tuple[datetime, datetime]:
    """(first_allowed_hour, last_allowed_hour) for start_hour/end_hour.

    Anchored at today 00:00 UTC, spanning FORECAST_HORIZON_DAYS − the last
    hour of the horizon's final calendar day. Provider coverage beyond the
    horizon is irrelevant: the picker already caps departures at day +9.
    """
    first = now_utc.astimezone(timezone.utc).replace(
        hour=0, minute=0, second=0, microsecond=0)
    return first, first + timedelta(hours=FORECAST_HORIZON_DAYS * 24 - 1)


def forecast_horizon_end(now_utc: datetime) -> datetime:
    return forecast_window(now_utc)[1]


def _retry_after_seconds(resp: requests.Response) -> float:
    """Wait time for a 429 retry: honors Retry-After, clamped to [1, 8] s."""
    raw = (resp.headers.get("Retry-After") or "").strip()
    try:
        return min(max(float(raw), 1.0), 8.0)
    except ValueError:
        return 3.0


def _fetch_openmeteo(
    points: list[tuple[float, float]], start_utc: datetime, end_utc: datetime
) -> dict:
    first, last = forecast_window(datetime.now(timezone.utc))
    start = min(max(start_utc, first), last)
    end = min(max(end_utc, start), last)
    lats = ",".join(f"{p[0]:.5f}" for p in points)
    lons = ",".join(f"{p[1]:.5f}" for p in points)
    params = {
        "latitude": lats,
        "longitude": lons,
        "hourly": ",".join(HOURLY_VARS),
        "wind_speed_unit": "mph",
        "precipitation_unit": "inch",
        "timezone": "UTC",
        "start_hour": start.strftime("%Y-%m-%dT%H:%M"),
        "end_hour": end.strftime("%Y-%m-%dT%H:%M"),
    }
    if settings.OPEN_METEO_API_KEY:
        # Moves the rate-limit budget from the (shared) egress IP to our key.
        params["apikey"] = settings.OPEN_METEO_API_KEY
    last_exc: Exception | None = None
    for attempt in range(2):  # one retry on transient failures (incl. 429)
        started = time.perf_counter()
        try:
            resp = _session.get(
                settings.OPEN_METEO_FORECAST_URL, params=params, timeout=WEATHER_TIMEOUT_S
            )
        except requests.RequestException as exc:
            last_exc = WeatherError(f"weather service unreachable: {exc}")
            log_event("weather_call", attempt=attempt + 1, status="unreachable",
                      elapsed_ms=round((time.perf_counter() - started) * 1000))
            continue
        log_event("weather_call", attempt=attempt + 1, http=resp.status_code,
                  elapsed_ms=round((time.perf_counter() - started) * 1000))
        if resp.status_code >= 500:
            last_exc = WeatherError(f"weather service error (HTTP {resp.status_code})")
            continue
        if resp.status_code == 429:
            wait = _retry_after_seconds(resp)
            last_exc = WeatherError("weather service rate limited (HTTP 429)")
            log_event("weather_call", attempt=attempt + 1, status="rate_limited",
                      wait_s=wait)
            if attempt == 0:
                time.sleep(wait)
                continue
            raise last_exc
        if resp.status_code != 200:
            raise WeatherError(f"weather service error (HTTP {resp.status_code})")
        payload = resp.json()
        if isinstance(payload, dict):
            payload = [payload]
        return _index_response(payload, points)
    raise last_exc or WeatherError("weather service failed")


def _index_response(
    payload: list[dict], points: list[tuple[float, float]]
) -> dict[tuple[float, float], dict]:
    out: dict[tuple[float, float], dict] = {}
    for point, block in zip(points, payload):
        hourly = block.get("hourly", {})
        out[point] = {
            "time": hourly.get("time", []),
            "wind": hourly.get("wind_speed_10m", []),
            "rain": hourly.get("rain", []),
            "snow": hourly.get("snowfall", []),
        }
    return out


def _fetch_metno(
    points: list[tuple[float, float]], start_utc: datetime, end_utc: datetime
) -> dict[tuple[float, float], dict]:
    """MET Norway Locationforecast 2.0 compact — one request per point.

    met.no has no multi-point endpoint and publishes water-equivalent
    precipitation only (no snowfall field), so points are fetched in a small
    pool (fair-use friendly) and snow is estimated from the water amount
    when the air temperature is at or below freezing. met.no's terms require
    an identifying User-Agent and result caching — results are cached by
    fetch_hourly (15-min TTL) and each plan fetches each point once.
    """
    headers = {
        "User-Agent": settings.METNO_USER_AGENT,
        "Accept": "application/json",
    }

    def fetch_one(point: tuple[float, float]):
        lat, lon = point
        started = time.perf_counter()
        resp = _session.get(
            settings.METNO_BASE_URL,
            params={"lat": f"{lat:.4f}", "lon": f"{lon:.4f}"},
            headers=headers,
            timeout=WEATHER_TIMEOUT_S,
        )
        log_event("weather_call", provider="metno", http=resp.status_code,
                  elapsed_ms=round((time.perf_counter() - started) * 1000))
        if resp.status_code != 200:
            raise WeatherError(f"weather service error (HTTP {resp.status_code})")
        try:
            payload = resp.json()
        except ValueError as exc:
            raise WeatherError("weather service returned invalid JSON") from exc
        return point, _metno_series(payload, start_utc, end_utc)

    if len(points) == 1:
        return dict([fetch_one(points[0])])
    with ThreadPoolExecutor(max_workers=min(4, len(points))) as pool:
        return dict(pool.map(fetch_one, points))


def _metno_series(payload: dict, start_utc: datetime, end_utc: datetime) -> dict:
    """Convert a met.no timeseries into the hourly series contract.

    Steps are expanded to hours: next_1_hours covers 1 h, next_6_hours covers
    6 h (precipitation is the block total, split evenly across its hours; wind
    is held at the step's instant value). Hours outside [start_utc, end_utc)
    are dropped, hours with no covering step are simply absent — value_at
    returns None for them, which renders as an unknown (gray) checkpoint.
    """
    hours: dict[str, tuple[float, float, float]] = {}
    for step in payload.get("properties", {}).get("timeseries", []):
        t = datetime.fromisoformat(
            step["time"].replace("Z", "+00:00")).astimezone(timezone.utc)
        t = t.replace(minute=0, second=0, microsecond=0)
        data = step.get("data", {})
        instant = (data.get("instant", {}).get("details") or {})
        wind_ms = instant.get("wind_speed")
        temp_c = instant.get("air_temperature")
        block = data.get("next_1_hours")
        span = 1
        if block is None:
            block = data.get("next_6_hours")
            span = 6
        if block is None or wind_ms is None:
            continue
        amount_mm = (block.get("details") or {}).get("precipitation_amount")
        water_in = (amount_mm / span * _MM_TO_IN) if amount_mm is not None else None
        if water_in is not None and temp_c is not None and temp_c <= _RAIN_ABOVE_C:
            rain, snow = 0.0, water_in * _SNOW_WATER_RATIO
        else:
            rain, snow = water_in, 0.0
        wind_mph = float(wind_ms) * _MS_TO_MPH
        step_h = t
        for _ in range(span):
            if start_utc <= step_h < end_utc:
                hours[step_h.strftime("%Y-%m-%dT%H:00")] = (wind_mph, rain, snow)
            step_h += timedelta(hours=1)
    ordered = sorted(hours.items())
    return {
        "time": [k for k, _ in ordered],
        "wind": [v[0] for _, v in ordered],
        "rain": [v[1] for _, v in ordered],
        "snow": [v[2] for _, v in ordered],
    }


def _fetch_dispatch(
    points: list[tuple[float, float]], start_utc: datetime, end_utc: datetime
) -> dict:
    """Provider selection: 'auto' tries met.no, then Open-Meteo fallback.

    Open-Meteo's free tier is per-IP, and cloud hosts (Render) share one
    egress IP across tenants — that IP gets 429-throttled persistently.
    met.no's free tier carries no such wall, so it runs first; the legacy
    Open-Meteo path stays as fallback and for 'openmeteo' mode (tests).
    """
    provider = settings.WEATHER_PROVIDER
    if provider in ("metno", "auto"):
        try:
            return _fetch_metno(points, start_utc, end_utc)
        except (WeatherError, requests.RequestException) as exc:
            log_event("weather_provider_fallback", to="openmeteo",
                      reason=str(exc)[:140])
            if provider == "metno":
                raise
    return _fetch_openmeteo(points, start_utc, end_utc)


def fetch_hourly(
    points: list[tuple[float, float]], start_utc: datetime, end_utc: datetime
) -> dict[tuple[float, float], dict]:
    """Bulk hourly forecast for unique (lat, lon) points.

    Returns {point: {"time": [iso...], "wind": [...], "rain": [...], "snow": [...]}}
    with None for missing values.
    """
    unique = sorted({(round(p[0], 5), round(p[1], 5)) for p in points})
    start = start_utc.astimezone(timezone.utc).replace(minute=0, second=0, microsecond=0)
    end = end_utc.astimezone(timezone.utc).replace(minute=0, second=0, microsecond=0)
    # Round the end UP to keep the trailing partial hour: Open-Meteo treats
    # end_hour as inclusive, and the met.no expansion filters hours against
    # this value — flooring it (e.g. 20:56 → 20:00) produced an empty window
    # for trips under an hour and dropped every route's final-hour checkpoint.
    if end < end_utc:
        end += timedelta(hours=1)
    key = (tuple(unique), start.isoformat(), end.isoformat())
    return _CACHE.get_or_set(key, lambda: _fetch_dispatch(unique, start, end))


def clear_cache() -> None:
    """Test helper — drops all cached forecasts."""
    _CACHE.clear()


def value_at(series: dict, target_utc: datetime) -> tuple[float, float, float] | None:
    """(wind_mph, rain_in_hr, snow_in_hr) for the hour containing target_utc.

    Returns None when the timestamp is outside the series or values are null.
    """
    hour_key = target_utc.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:00")
    times = series.get("time") or []
    try:
        i = times.index(hour_key)
    except ValueError:
        return None
    wind = (series.get("wind") or [None] * len(times))[i]
    rain = (series.get("rain") or [None] * len(times))[i]
    snow = (series.get("snow") or [None] * len(times))[i]
    if wind is None or rain is None or snow is None:
        return None
    return float(wind), float(rain), float(snow)
