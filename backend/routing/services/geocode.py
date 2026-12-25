"""Open-Meteo geocoding adapter (city-level, no API key).

Nominatim was evaluated first but returns 403 from cloud/datacenter IPs
(OSMF usage policy), so Open-Meteo geocoding is the geocoder.
"""
from __future__ import annotations

import time
from dataclasses import dataclass
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

import requests

from django.conf import settings

from .logctx import log_event

GEOCODE_TIMEOUT_S = 15
RETRY_ATTEMPTS = 2  # first attempt + one retry on transport/5xx failures
RETRY_BACKOFF_S = 0.5

_session = requests.Session()


class GeocodeError(Exception):
    """Raised when a query cannot be resolved."""


@dataclass(frozen=True)
class GeoResult:
    name: str
    admin1: str | None
    country: str | None
    lat: float
    lon: float
    timezone: str | None


def geocode(query: str) -> GeoResult:
    """Top result for the query, with one retry on transport/5xx failures."""
    params = {"name": query, "count": 1, "language": "en", "format": "json"}
    last_exc: GeocodeError | None = None
    for attempt in range(1, RETRY_ATTEMPTS + 1):
        started = time.perf_counter()
        try:
            resp = _session.get(
                settings.OPEN_METEO_GEOCODE_URL, params=params, timeout=GEOCODE_TIMEOUT_S
            )
        except requests.RequestException as exc:
            last_exc = GeocodeError(f"geocoding service unreachable: {exc}")
        else:
            log_event("geocode_call", attempt=attempt, http=resp.status_code,
                      elapsed_ms=round((time.perf_counter() - started) * 1000))
            if resp.status_code == 200:
                results = resp.json().get("results") or []
                if not results:
                    raise GeocodeError(f"could not find place: {query!r}")
                top = results[0]
                return GeoResult(
                    name=top.get("name", query),
                    admin1=top.get("admin1"),
                    country=top.get("country"),
                    lat=float(top["latitude"]),
                    lon=float(top["longitude"]),
                    timezone=top.get("timezone"),
                )
            if resp.status_code < 500:
                raise GeocodeError(f"geocoding service error (HTTP {resp.status_code})")
            last_exc = GeocodeError(f"geocoding service error (HTTP {resp.status_code})")
        if attempt < RETRY_ATTEMPTS:
            time.sleep(RETRY_BACKOFF_S)
    raise last_exc or GeocodeError("geocoding service failed")


def local_to_utc(naive: datetime, tz_name: str | None) -> datetime:
    """Attach the origin's timezone to a naive local datetime -> UTC aware.

    Falls back to UTC when the geocoder gave no usable timezone.
    """
    if naive.tzinfo is not None:
        return naive.astimezone(timezone.utc)
    try:
        tz = ZoneInfo(tz_name) if tz_name else None
    except Exception:
        tz = None
    tz = tz or ZoneInfo("UTC")
    return naive.replace(tzinfo=tz).astimezone(ZoneInfo("UTC"))
