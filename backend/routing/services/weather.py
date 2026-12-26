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
from datetime import datetime, timedelta, timezone

import requests

from django.conf import settings

from .cache import TTLCache
from .logctx import log_event

FORECAST_HORIZON_DAYS = 16  # Open-Meteo hourly maximum — drives input validation
HOURLY_VARS = ("wind_speed_10m", "rain", "snowfall")
_CACHE = TTLCache(ttl_seconds=900)
WEATHER_TIMEOUT_S = 30

_session = requests.Session()


class WeatherError(Exception):
    """Raised when the weather service fails."""


def forecast_window(now_utc: datetime) -> tuple[datetime, datetime]:
    """(first_allowed_hour, last_allowed_hour) for start_hour/end_hour.

    Verified live: the API allows today 00:00 UTC through
    today 00:00 + 383 hours (16 days anchored at midnight today).
    """
    first = now_utc.astimezone(timezone.utc).replace(
        hour=0, minute=0, second=0, microsecond=0)
    return first, first + timedelta(hours=383)


def forecast_horizon_end(now_utc: datetime) -> datetime:
    return forecast_window(now_utc)[1]


def _retry_after_seconds(resp: requests.Response) -> float:
    """Wait time for a 429 retry: honors Retry-After, clamped to [1, 8] s."""
    raw = (resp.headers.get("Retry-After") or "").strip()
    try:
        return min(max(float(raw), 1.0), 8.0)
    except ValueError:
        return 3.0


def _fetch(points: list[tuple[float, float]], start_utc: datetime, end_utc: datetime) -> dict:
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
    key = (tuple(unique), start.isoformat(), end.isoformat())
    return _CACHE.get_or_set(key, lambda: _fetch(unique, start, end))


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
