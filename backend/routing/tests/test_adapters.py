"""Adapter tests — geocode, ORS routing, and Open-Meteo weather, all mocked."""
import json
import math
import re
from datetime import datetime, timedelta, timezone
from urllib.parse import parse_qs, urlparse

import pytest
import requests
import responses

from routing.services.cache import TTLCache
from routing.services.geocode import GeocodeError, geocode, local_to_utc
from routing.services.routing import (
    RouteGeometry,
    RoutingError,
    clear_cache,
    dedupe_routes,
    fetch_routes,
    haversine_km,
)
from routing.services.weather import WeatherError, clear_cache, fetch_hourly, value_at
from django.test import override_settings

ORS_URL = re.compile(
    r"https://api\.heigit\.org/openrouteservice/v2/directions/driving-hgv/geojson"
)
GEOCODE_URL = re.compile(r"https://geocoding-api\.open-meteo\.com/v1/search.*")
WEATHER_URL = re.compile(r"https://api\.open-meteo\.com/v1/forecast.*")
METNO_URL = re.compile(r"https://api\.met\.no/weatherapi/locationforecast/2\.0/compact.*")

CHICAGO = (41.8781, -87.6298)
EVANSTON = (42.045, -87.688)
ATLANTA = (33.749, -84.388)


def ors_feature(distance_m, duration_s, n_points=12, offset_km=0.0):
    """Synthetic ORS geojson feature: straight line Chicago -> Evanston.

    Coordinates are [lon, lat] (GeoJSON order). Steps end at indices
    4, 8, n-1 with fractional distance/duration sums. offset_km displaces
    the whole line perpendicular to the OD direction — parallel geometry,
    needed so the dedupe/ladder sees distinct routes.
    """
    coords = [
        [
            -87.6298 + (-87.688 + 87.6298) * (i / (n_points - 1)),
            41.8781 + (42.045 - 41.8781) * (i / (n_points - 1)),
        ]
        for i in range(n_points)
    ]
    if offset_km:
        dlat = 42.045 - 41.8781
        dlon = -87.688 + 87.6298
        norm = math.hypot(dlat, dlon) or 1.0
        dlat_km = (offset_km * -dlon / norm) / 111.32
        dlon_km = (offset_km * dlat / norm) / (111.32 * math.cos(math.radians(41.9)))
        coords = [[lon + dlon_km, lat + dlat_km] for (lon, lat) in coords]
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


def lateral_km_and_side(origin, dest, point):
    """Perpendicular distance (km) of point from the OD line, plus side.

    Local-tangent km space (equirectangular, cos-corrected longitude),
    matching the adapter's via-point displacement within ~1%.
    """
    lat_o, lon_o = origin
    lat_d, lon_d = dest
    mid_lat = (lat_o + lat_d) / 2
    kx = 111.32 * math.cos(math.radians(mid_lat))  # km per deg lon
    ky = 111.32                                    # km per deg lat
    dx = (lon_d - lon_o) * kx
    dy = (lat_d - lat_o) * ky
    norm = math.hypot(dx, dy) or 1.0
    px = (point[1] - lon_o) * kx
    py = (point[0] - lat_o) * ky
    cross = dx * py - dy * px  # 2D cross: |d| × perpendicular distance
    return abs(cross) / norm, (1 if cross > 0 else -1)


def ors_ladder_callback(
    direct_m,
    direct_s,
    via_m,
    via_s,
    alternatives=None,
    via_fail_above_km=None,
    fail_body=None,
):
    """One registered callback serving the whole ORS ladder.

    A single registration is reused for every matching call without popping
    registry entries, so the adapter's CONCURRENT side-by-side via calls see
    a stable mock. Responds by body shape:
      - alternative_routes key  -> `alternatives` collection (or direct)
      - 2 coordinates           -> direct feature
      - 3 coordinates           -> via feature, geometry offset by the signed
        lateral distance of the via point; when `via_fail_above_km` is set
        and exceeded, an unsnappable-point 400 instead (drives halving).
    """

    def callback(request):
        body = json.loads(request.body)
        coords = body["coordinates"]
        if "alternative_routes" in body:
            collection = alternatives or ors_collection(ors_feature(direct_m, direct_s))
            return (200, {}, json.dumps(collection))
        if len(coords) == 2:
            return (200, {}, json.dumps(ors_collection(ors_feature(direct_m, direct_s))))
        origin = (coords[0][1], coords[0][0])
        dest = (coords[2][1], coords[2][0])
        via = (coords[1][1], coords[1][0])  # [lon, lat] -> (lat, lon)
        off_km, side = lateral_km_and_side(origin, dest, via)
        if via_fail_above_km is not None and off_km > via_fail_above_km:
            return (400, {}, json.dumps(fail_body))
        return (200, {}, json.dumps(ors_collection(ors_feature(via_m, via_s, offset_km=off_km * side))))

    return callback


def _mock_ladder(**kwargs):
    responses.add_callback(
        responses.POST, ORS_URL, callback=ors_ladder_callback(**kwargs),
        content_type="application/json",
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
                ors_feature(18000, 1300), ors_feature(18500, 1400, offset_km=8),
                ors_feature(19000, 1500, offset_km=16),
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
        _mock_ladder(direct_m=1156048, direct_s=49208, via_m=1200000, via_s=50000)
        routes = fetch_routes(CHICAGO, ATLANTA)
        assert len(routes) == 3
        bodies = [json.loads(c.request.body) for c in responses.calls]
        assert "alternative_routes" not in bodies[0]  # long trips cannot use it
        assert len(bodies[0]["coordinates"]) == 2
        for body in bodies[1:]:
            assert len(body["coordinates"]) == 3  # origin, via, destination

    @responses.activate
    def test_unsnappable_via_point_retries_with_smaller_offset(self):
        fail_body = {"error": {"code": 2010,
                               "message": "Could not find routable point within a radius of "
                                          "350.0 meters of specified coordinate 1"}}
        # first ladder attempt (12% offset ≈ 100 km) is unsnappable; the
        # halved offset (≈ 50 km) snaps and returns a distinct route
        _mock_ladder(direct_m=1156048, direct_s=49208, via_m=1200000, via_s=50000,
                     via_fail_above_km=60, fail_body=fail_body)
        routes = fetch_routes(CHICAGO, ATLANTA)
        assert len(routes) == 3  # direct + 2 retried via routes
        assert len(responses.calls) == 5  # direct + (fail, retry) x2

    @responses.activate
    def test_short_trip_ladder_supplements_with_via_routes(self):
        # alternatives returns a duplicate of its own best route — only one
        # distinct route — so the ladder must add direct + via candidates
        alternatives = ors_collection(ors_feature(18000, 1300), ors_feature(18000, 1300))
        _mock_ladder(direct_m=18000, direct_s=1300, via_m=18500, via_s=1400,
                     alternatives=alternatives)
        routes = fetch_routes(CHICAGO, EVANSTON)
        assert len(routes) == 3
        bodies = [json.loads(c.request.body) for c in responses.calls]
        assert "alternative_routes" in bodies[0]
        direct_calls = [b for b in bodies if "alternative_routes" not in b
                        and len(b["coordinates"]) == 2]
        via_calls = [b for b in bodies if len(b["coordinates"]) == 3]
        assert len(direct_calls) == 1  # direct route tried (then deduped)
        assert len(via_calls) == 2     # one batch of two sides reaches 3

    @responses.activate
    def test_retry_on_transport_failure_then_success(self):
        responses.add(responses.POST, ORS_URL, body=requests.ConnectionError("boom"))
        responses.add(
            responses.POST, ORS_URL,
            json=ors_collection(
                ors_feature(18000, 1300), ors_feature(18500, 1400, offset_km=8),
                ors_feature(19000, 1500, offset_km=16),
            ),
        )
        routes = fetch_routes(CHICAGO, EVANSTON)
        assert len(routes) == 3
        assert len(responses.calls) == 2  # unreachable, then the retry

    @responses.activate
    def test_no_retry_on_4xx_validation_errors(self):
        responses.add(
            responses.POST, ORS_URL,
            json={"error": {"message": "unsnappable coordinate"}}, status=400,
        )
        with pytest.raises(RoutingError):
            fetch_routes(CHICAGO, EVANSTON)
        # alternatives fails 400 (no retry), the direct call falls through and
        # fails 400 too (no retry) — two calls, never three
        assert len(responses.calls) == 2

    @responses.activate
    def test_route_cache_hit_skips_ors(self):
        responses.add(
            responses.POST, ORS_URL,
            json=ors_collection(
                ors_feature(18000, 1300), ors_feature(18500, 1400, offset_km=8),
                ors_feature(19000, 1500, offset_km=16),
            ),
        )
        first = fetch_routes(CHICAGO, EVANSTON)
        assert len(responses.calls) == 1
        second = fetch_routes(CHICAGO, EVANSTON)
        assert len(responses.calls) == 1  # cache hit — no new ORS call
        assert len(second) == 3
        assert second[0].distance_mi == pytest.approx(first[0].distance_mi)

    @responses.activate
    def test_service_failure_raises_routing_error(self):
        responses.add(responses.POST, ORS_URL, json={"error": {"message": "down"}}, status=500)
        with pytest.raises(RoutingError):
            fetch_routes(CHICAGO, EVANSTON)
        # 5xx retried once in the alternatives call (2), then the direct call
        # falls through and retries once too (2) — then the error propagates
        assert len(responses.calls) == 4

    def test_dedupe_discards_duplicate_geometry(self):
        def route(coords):
            return RouteGeometry(coords=coords, anchors=[(0, 0.0, 0.0)],
                                 distance_mi=1.0, duration_h=1.0)

        base = [(41.0, -87.0), (41.5, -87.3), (42.0, -87.6)]
        twin = list(base)  # identical geometry
        offset = [(41.02, -87.0), (41.52, -87.3), (42.02, -87.6)]  # ~2 km off
        kept = dedupe_routes([route(base), route(twin), route(offset)], [])
        assert len(kept) == 2
        assert kept[0].coords == base
        assert kept[1].coords == offset
        # already-accepted routes also veto candidates
        kept2 = dedupe_routes([route(offset)], [route(base)])
        assert len(kept2) == 1
        kept3 = dedupe_routes([route(twin)], [route(base)])
        assert kept3 == []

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

    @staticmethod
    def _today(h: int) -> datetime:
        """Today's UTC clock at hour h — always inside the allowed forecast window."""
        return datetime.now(timezone.utc).replace(hour=h, minute=0, second=0, microsecond=0)

    @responses.activate
    def test_bulk_fetch_and_value_at(self):
        self._mock_two_locations()
        start = self._today(14)
        end = self._today(18)
        series = fetch_hourly([CHICAGO, ATLANTA], start, end)
        # points are sorted; Atlanta (lat 33) comes first
        assert set(series.keys()) == {(33.749, -84.388), (41.8781, -87.6298)}
        vals = value_at(series[(41.8781, -87.6298)], start)
        assert vals == pytest.approx((11.0, 0.01, 0.0))

    @responses.activate
    def test_value_at_missing_hour_is_none(self):
        self._mock_two_locations()
        start = self._today(14)
        end = self._today(18)
        series = fetch_hourly([CHICAGO], start, end)
        assert value_at(series[(41.8781, -87.6298)],
                        start + timedelta(days=1)) is None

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


class TestMetno:
    """met.no provider: unit conversion, block expansion, snow estimate, fallback."""

    BASE = datetime(2026, 12, 26, 14, 0, tzinfo=timezone.utc)

    @staticmethod
    def _step(t: str, wind_ms: float, temp_c: float, hours: int, precip_mm):
        data = {
            "instant": {"details": {"wind_speed": wind_ms, "air_temperature": temp_c}},
        }
        key = "next_1_hours" if hours == 1 else "next_6_hours"
        details = {"precipitation_amount": precip_mm} if precip_mm is not None else {}
        data[key] = {"details": details}
        return {"time": t, "data": data}

    def _mock_metno(self, steps):
        responses.add(responses.GET, METNO_URL,
                      json={"properties": {"timeseries": steps}},
                      content_type="application/json")

    @override_settings(WEATHER_PROVIDER="metno")
    @responses.activate
    def test_units_expansion_and_snow(self):
        # 10 m/s -> 22.369 mph; 5.08 mm/h -> 0.2 in/h; freezing step -> snow only
        self._mock_metno([
            self._step("2026-12-26T14:00:00Z", 10.0, 20.0, 1, 5.08),
            self._step("2026-12-26T15:00:00Z", 5.0, -2.0, 1, 1.0),
        ])
        series = fetch_hourly([CHICAGO], self.BASE, self.BASE + timedelta(hours=2))
        vals14 = value_at(series[CHICAGO], self.BASE + timedelta(minutes=30))
        vals15 = value_at(series[CHICAGO], self.BASE + timedelta(hours=1, minutes=30))
        assert vals14 == pytest.approx((22.369363, 0.2, 0.0), rel=1e-5)
        assert vals15[0] == pytest.approx(11.184681, rel=1e-5)
        assert vals15[1] == 0.0
        assert vals15[2] == pytest.approx(1.0 * 0.039370079 * 10.0, rel=1e-5)

    @override_settings(WEATHER_PROVIDER="metno")
    @responses.activate
    def test_six_hour_block_split_evenly(self):
        # 12 mm over a 6 h block -> 2 mm/h; wind held at the step instant
        self._mock_metno([
            self._step("2026-12-26T14:00:00Z", 8.0, 10.0, 6, 12.0),
        ])
        series = fetch_hourly([CHICAGO], self.BASE, self.BASE + timedelta(hours=2))
        v14 = value_at(series[CHICAGO], self.BASE)
        v15 = value_at(series[CHICAGO], self.BASE + timedelta(hours=1))
        assert v14 == pytest.approx((8.0 * 2.2369363, 2.0 * 0.039370079, 0.0), rel=1e-5)
        assert v15 == v14
        assert series[CHICAGO]["time"] == [
            "2026-12-26T14:00", "2026-12-26T15:00"]

    @override_settings(WEATHER_PROVIDER="auto")
    @responses.activate
    def test_auto_falls_back_to_openmeteo(self):
        responses.add(responses.GET, METNO_URL, json={}, status=500)
        responses.add(responses.GET, WEATHER_URL, json=[{
            "latitude": CHICAGO[0], "longitude": CHICAGO[1],
            "hourly": {"time": ["2026-12-26T14:00"], "wind_speed_10m": [12.0],
                       "rain": [0.01], "snowfall": [0.0]},
        }])
        series = fetch_hourly([CHICAGO], self.BASE, self.BASE + timedelta(hours=1))
        assert value_at(series[CHICAGO], self.BASE) == pytest.approx((12.0, 0.01, 0.0))
        assert any("met.no" in c.request.url for c in responses.calls)

    @override_settings(WEATHER_PROVIDER="openmeteo")
    @responses.activate
    def test_openmeteo_provider_skips_metno(self):
        responses.add(responses.GET, WEATHER_URL, json=[{
            "latitude": CHICAGO[0], "longitude": CHICAGO[1],
            "hourly": {"time": ["2026-12-26T14:00"], "wind_speed_10m": [9.0],
                       "rain": [0.0], "snowfall": [0.0]},
        }])
        series = fetch_hourly([CHICAGO], self.BASE, self.BASE + timedelta(hours=1))
        assert value_at(series[CHICAGO], self.BASE) == pytest.approx((9.0, 0.0, 0.0))
        assert not any("met.no" in c.request.url for c in responses.calls)

    @override_settings(WEATHER_PROVIDER="metno")
    @responses.activate
    def test_metno_500_raises_when_no_fallback(self):
        responses.add(responses.GET, METNO_URL, json={}, status=503)
        with pytest.raises(WeatherError):
            fetch_hourly([CHICAGO], self.BASE, self.BASE + timedelta(hours=1))

    @override_settings(WEATHER_PROVIDER="metno")
    @responses.activate
    def test_partial_hour_end_keeps_final_hour(self):
        # Regression: a window ending mid-hour (20:56) must still include the
        # 20:00 hour — flooring the end produced an empty window for trips
        # shorter than an hour ("no forecast available for N of N checkpoints").
        self._mock_metno([
            self._step("2026-12-28T20:00:00Z", 6.0, 3.0, 1, 0.5),
        ])
        start = datetime(2026, 12, 28, 20, 0, tzinfo=timezone.utc)
        end = datetime(2026, 12, 28, 20, 56, tzinfo=timezone.utc)
        series = fetch_hourly([CHICAGO], start, end)
        vals = value_at(series[CHICAGO], start)
        assert vals is not None
        assert vals[0] == pytest.approx(6.0 * 2.2369363, rel=1e-5)

    @override_settings(WEATHER_PROVIDER="openmeteo")
    @responses.activate
    def test_partial_hour_end_openmeteo(self):
        # Same regression on the fallback path: end_hour is sent as ceil'd.
        seen = {}

        def callback(request):
            q = parse_qs(urlparse(request.url).query)
            seen["end_hour"] = q["end_hour"][0]
            return (200, {}, json.dumps([{
                "latitude": CHICAGO[0], "longitude": CHICAGO[1],
                "hourly": {"time": ["2026-12-28T20:00"], "wind_speed_10m": [7.0],
                           "rain": [0.0], "snowfall": [0.0]},
            }]))

        responses.add_callback(responses.GET, WEATHER_URL, callback=callback,
                               content_type="application/json")
        start = datetime(2026, 12, 28, 20, 0, tzinfo=timezone.utc)
        end = datetime(2026, 12, 28, 20, 56, tzinfo=timezone.utc)
        series = fetch_hourly([CHICAGO], start, end)
        assert value_at(series[CHICAGO], start) is not None
        assert seen["end_hour"] == "2026-12-28T21:00"


class TestCache:
    def test_get_set_expiry(self):
        c = TTLCache(ttl_seconds=0.05)
        c.set("k", 1)
        assert c.get("k") == 1
        import time
        time.sleep(0.06)
        assert c.get("k") is None
