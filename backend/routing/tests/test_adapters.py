"""Adapter tests — geocode, ORS routing, and Open-Meteo weather, all mocked."""
import json
import re
from datetime import datetime, timedelta, timezone
from urllib.parse import parse_qs, urlparse

import pytest
import responses

from routing.services.cache import TTLCache
from routing.services.geocode import GeocodeError, geocode, local_to_utc
from routing.services.routing import RouteGeometry, RoutingError, fetch_routes, haversine_km
from routing.services.weather import WeatherError, clear_cache, fetch_hourly, value_at

ORS_URL = re.compile(
    r"https://api\.heigit\.org/openrouteservice/v2/directions/driving-hgv/geojson"
)
GEOCODE_URL = re.compile(r"https://geocoding-api\.open-meteo\.com/v1/search.*")
WEATHER_URL = re.compile(r"https://api\.open-meteo\.com/v1/forecast.*")

CHICAGO = (41.8781, -87.6298)
EVANSTON = (42.045, -87.688)
ATLANTA = (33.749, -84.388)


def ors_feature(distance_m, duration_s, n_points=12):
    """Synthetic ORS geojson feature: straight line Chicago -> Evanston.

    Coordinates are [lon, lat] (GeoJSON order). Steps end at indices
    4, 8, n-1 with fractional distance/duration sums.
    """
    coords = [
        [
            -87.6298 + (-87.688 + 87.6298) * (i / (n_points - 1)),
            41.8781 + (42.045 - 41.8781) * (i / (n_points - 1)),
        ]
        for i in range(n_points)
    ]
    fractions = [0.4, 0.35, 0.25]
    bounds = [0]
    for f in fractions:
        bounds.append(bounds[-1] + max(1, round((n_points - 1) * f)))
    bounds[-1] = n_points - 1
    steps = []
    cum_d = cum_t = 0.0
    for i in range(len(bounds) - 1):
        d = round(distance_m * fractions[i], 1)
        t = round(duration_s * fractions[i], 1)
        cum_d += d
        cum_t += t
        steps.append({"distance": d, "duration": t, "way_points": [bounds[i], bounds[i + 1]]})
    steps.append({"distance": 0.0, "duration": 0.0, "way_points": [n_points - 1, n_points - 1]})
    return {
        "type": "Feature",
        "properties": {
            "summary": {"distance": distance_m, "duration": duration_s},
            "segments": [{
                "distance": distance_m,
                "duration": duration_s,
                "steps": steps,
            }],
            "way_points": [0, n_points - 1],
        },
        "geometry": {"type": "LineString", "coordinates": coords},
    }


def ors_collection(*features):
    return {"type": "FeatureCollection", "features": list(features)}


def mock_geocode(query, lat, lon, tz="America/Chicago"):
    responses.add(
        responses.GET,
        GEOCODE_URL,
        json={"results": [{
            "name": query.split(",")[0], "admin1": "Illinois", "country": "United States",
            "latitude": lat, "longitude": lon, "timezone": tz,
        }]},
        match=[responses.matchers.query_param_matcher({"name": query}, strict_match=False)],
    )


class TestGeocode:
    @responses.activate
    def test_geocode_returns_top_result(self):
        mock_geocode("Chicago", 41.875, -87.65)
        g = geocode("Chicago")
        assert (g.lat, g.lon) == (41.875, -87.65)
        assert g.timezone == "America/Chicago"
        assert g.name == "Chicago"

    @responses.activate
    def test_geocode_unknown_place_raises(self):
        responses.add(responses.GET, GEOCODE_URL, json={"results": []})
        with pytest.raises(GeocodeError):
            geocode("Nowhereville")

    @responses.activate
    def test_geocode_service_error_raises(self):
        responses.add(responses.GET, GEOCODE_URL, json={}, status=500)
        with pytest.raises(GeocodeError):
            geocode("Chicago")

    def test_local_to_utc_handles_dst_timezone(self):
        # 2026-07-01 08:00 in Chicago = 13:00 UTC (CDT, UTC-5)
        naive = datetime(2026, 7, 1, 8, 0)
        utc = local_to_utc(naive, "America/Chicago")
        assert utc.utcoffset() == timedelta(0)
        assert utc.hour == 13

    def test_local_to_utc_falls_back_to_utc(self):
        naive = datetime(2026, 12, 25, 8, 0)
        utc = local_to_utc(naive, None)
        assert utc.hour == 8 and utc.utcoffset() == timedelta(0)


class TestRouting:
    @responses.activate
    def test_short_trip_uses_alternatives_and_parses(self):
        responses.add(
            responses.POST, ORS_URL,
            json=ors_collection(
                ors_feature(18000, 1300), ors_feature(18500, 1400), ors_feature(19000, 1500),
            ),
        )
        routes = fetch_routes(CHICAGO, EVANSTON)
        assert len(routes) == 3
        r = routes[0]
        assert isinstance(r, RouteGeometry)
        assert len(r.coords) == 12
        # internal coords are (lat, lon); fixture starts at Chicago
        assert r.coords[0] == pytest.approx((41.8781, -87.6298), abs=1e-6)
        assert r.distance_mi == pytest.approx(18000 / 1609.344, rel=1e-6)
        assert r.duration_h == pytest.approx(1300 / 3600, rel=1e-6)
        assert r.anchors[0] == (0, 0.0, 0.0)
        assert r.anchors[-1][0] == 11  # last geometry index
        body = json.loads(responses.calls[0].request.body)
        assert body["alternative_routes"]["target_count"] == 3

    @responses.activate
    def test_long_trip_builds_via_corridors(self):
        responses.add(responses.POST, ORS_URL, json=ors_collection(ors_feature(1156048, 49208)))
        responses.add(responses.POST, ORS_URL, json=ors_collection(ors_feature(1200000, 50000)))
        responses.add(responses.POST, ORS_URL, json=ors_collection(ors_feature(1210000, 50500)))
        routes = fetch_routes(CHICAGO, ATLANTA)
        assert len(routes) == 3
        bodies = [json.loads(c.request.body) for c in responses.calls]
        assert "alternative_routes" not in bodies[0]  # long trips cannot use it
        assert len(bodies[0]["coordinates"]) == 2
        for body in bodies[1:]:
            assert len(body["coordinates"]) == 3  # origin, via, destination

    @responses.activate
    def test_unsnappable_via_point_retries_with_smaller_offset(self):
        error = {"error": {"code": 2010,
                           "message": "Could not find routable point within a radius of "
                                      "350.0 meters of specified coordinate 1"}}
        responses.add(responses.POST, ORS_URL, json=ors_collection(ors_feature(1156048, 49208)))
        responses.add(responses.POST, ORS_URL, json=error, status=400)
        responses.add(responses.POST, ORS_URL, json=ors_collection(ors_feature(1200000, 50000)))
        responses.add(responses.POST, ORS_URL, json=error, status=400)
        responses.add(responses.POST, ORS_URL, json=ors_collection(ors_feature(1210000, 50500)))
        routes = fetch_routes(CHICAGO, ATLANTA)
        assert len(routes) == 3  # direct + 2 retried via routes
        assert len(responses.calls) == 5  # direct + (fail, retry) x2

    @responses.activate
    def test_service_failure_raises_routing_error(self):
        responses.add(responses.POST, ORS_URL, json={"error": {"message": "down"}}, status=500)
        with pytest.raises(RoutingError):
            fetch_routes(CHICAGO, EVANSTON)

    def test_haversine_known_distance(self):
        km = haversine_km(41.8781, -87.6298, 33.749, -84.388)
        assert km == pytest.approx(950, rel=0.05)  # ~950 km Chicago -> Atlanta


class TestWeather:
    def _mock_two_locations(self):
        def callback(request):
            q = parse_qs(urlparse(request.url).query)
            lats = q["latitude"][0].split(",")
            lons = q["longitude"][0].split(",")
            start = datetime.fromisoformat(q["start_hour"][0]).replace(tzinfo=timezone.utc)
            end = datetime.fromisoformat(q["end_hour"][0]).replace(tzinfo=timezone.utc)
            times, t = [], start
            while t <= end:
                times.append(t.strftime("%Y-%m-%dT%H:00"))
                t += timedelta(hours=1)
            blocks = []
            for i, (la, lo) in enumerate(zip(lats, lons)):
                blocks.append({
                    "latitude": float(la), "longitude": float(lo),
                    "hourly_units": {"wind_speed_10m": "mp/h", "rain": "inch", "snowfall": "inch"},
                    "hourly": {
                        "time": times,
                        "wind_speed_10m": [10.0 + i] * len(times),
                        "rain": [0.01] * len(times),
                        "snowfall": [0.0] * len(times),
                    },
                })
            return (200, {}, json.dumps(blocks))

        responses.add_callback(responses.GET, WEATHER_URL, callback=callback,
                               content_type="application/json")

    @responses.activate
    def test_bulk_fetch_and_value_at(self):
        self._mock_two_locations()
        start = datetime(2026, 12, 25, 14, 0, tzinfo=timezone.utc)
        end = datetime(2026, 12, 25, 18, 0, tzinfo=timezone.utc)
        series = fetch_hourly([CHICAGO, ATLANTA], start, end)
        # points are sorted; Atlanta (lat 33) comes first
        assert set(series.keys()) == {(33.749, -84.388), (41.8781, -87.6298)}
        vals = value_at(series[(41.8781, -87.6298)], start)
        assert vals == pytest.approx((11.0, 0.01, 0.0))

    @responses.activate
    def test_value_at_missing_hour_is_none(self):
        self._mock_two_locations()
        start = datetime(2026, 12, 25, 14, 0, tzinfo=timezone.utc)
        end = datetime(2026, 12, 25, 18, 0, tzinfo=timezone.utc)
        series = fetch_hourly([CHICAGO], start, end)
        assert value_at(series[(41.8781, -87.6298)],
                        datetime(2026, 12, 26, 3, 0, tzinfo=timezone.utc)) is None

    @responses.activate
    def test_null_values_are_unknown(self):
        responses.add(responses.GET, WEATHER_URL, json=[{
            "latitude": 41.8781, "longitude": -87.6298,
            "hourly": {"time": ["2026-12-25T14:00"], "wind_speed_10m": [12.0],
                       "rain": [None], "snowfall": [0.0]},
        }])
        series = fetch_hourly([CHICAGO],
                              datetime(2026, 12, 25, 14, 0, tzinfo=timezone.utc),
                              datetime(2026, 12, 25, 14, 0, tzinfo=timezone.utc))
        assert value_at(series[(41.8781, -87.6298)],
                        datetime(2026, 12, 25, 14, 0, tzinfo=timezone.utc)) is None

    @responses.activate
    def test_service_error_raises_weather_error(self):
        clear_cache()  # do not inherit a cached success for the same window
        responses.add(responses.GET, WEATHER_URL, json={}, status=503)
        responses.add(responses.GET, WEATHER_URL, json={}, status=503)
        with pytest.raises(WeatherError):
            fetch_hourly([CHICAGO],
                         datetime(2026, 12, 25, 14, 0, tzinfo=timezone.utc),
                         datetime(2026, 12, 25, 18, 0, tzinfo=timezone.utc))


class TestCache:
    def test_get_set_expiry(self):
        c = TTLCache(ttl_seconds=0.05)
        c.set("k", 1)
        assert c.get("k") == 1
        import time
        time.sleep(0.06)
        assert c.get("k") is None
