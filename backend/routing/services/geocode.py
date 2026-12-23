"""Open-Meteo geocoding adapter (city-level, no API key).

Nominatim was evaluated first but returns 403 from cloud/datacenter IPs
(OSMF usage policy), so Open-Meteo geocoding is the geocoder.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

import requests

from django.conf import settings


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
    params = {"name": query, "count": 1, "language": "en", "format": "json"}
    try:
        resp = requests.get(
            settings.OPEN_METEO_GEOCODE_URL, params=params, timeout=15
        )
    except requests.RequestException as exc:
        raise GeocodeError(f"geocoding service unreachable: {exc}") from exc
    if resp.status_code != 200:
        raise GeocodeError(f"geocoding service error (HTTP {resp.status_code})")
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
