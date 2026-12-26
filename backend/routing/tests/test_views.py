"""View tests — full pipeline with every external call mocked."""
import json
import re
from datetime import datetime, timedelta, timezone
from urllib.parse import parse_qs, urlparse

import pytest
import responses
from django.test import RequestFactory

from routing import views
from routing.services import planstore
from routing.tests.test_adapters import ors_collection, ors_feature

ORS_URL = re.compile(
    r"https://api\.heigit\.org/openrouteservice/v2/directions/driving-hgv/geojson"
)
GEOCODE_URL = re.compile(r"https://geocoding-api\.open-meteo\.com/v1/search.*")
WEATHER_URL = re.compile(r"https://api\.open-meteo\.com/v1/forecast.*")

CHICAGO = (41.8781, -87.6298)
EVANSTON = (42.045, -87.688)


def _geo_body(name, lat, lon, tz="America/Chicago"):
    return {"results": [{
        "name": name, "admin1": "Illinois", "country": "United States",
        "latitude": lat, "longitude": lon, "timezone": tz,
    }]}


def _weather_callback(request):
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
            "hourly": {
                "time": times,
                "wind_speed_10m": [10.0 + i] * len(times),
                "rain": [0.01] * len(times),
                "snowfall": [0.0] * len(times),
            },
        })
    return (200, {}, json.dumps(blocks))


def _mock_short_trip_plan_mocks():
    """Geocode x2 + one ORS alternatives call (short trip) + weather.

    The three ORS features have distinct (parallel-offset) geometries — the
    routing adapter dedupes by shared length, so identical synthetic lines
    would collapse to one route.
    """
    responses.add(responses.GET, GEOCODE_URL,
                  json=_geo_body("Chicago", CHICAGO[0], CHICAGO[1]),
                  match=[responses.matchers.query_param_matcher({"name": "Chicago"}, strict_match=False)])
    responses.add(responses.GET, GEOCODE_URL,
                  json=_geo_body("Evanston", EVANSTON[0], EVANSTON[1]),
                  match=[responses.matchers.query_param_matcher({"name": "Evanston"}, strict_match=False)])
    responses.add(responses.POST, ORS_URL, json=ors_collection(
        ors_feature(18000, 1300), ors_feature(18500, 1400, offset_km=8),
        ors_feature(19000, 1500, offset_km=16)))
    responses.add_callback(responses.GET, WEATHER_URL, callback=_weather_callback,
                           content_type="application/json")


def _post_body(**overrides):
    departure = (datetime.now(timezone.utc) + timedelta(days=1)).strftime("%Y-%m-%dT08:00")
    body = {
        "origin": "Chicago",
        "destination": "Evanston",
        "departure_local": departure,
        "load_weight_lb": 34000,
    }
    body.update(overrides)
    return body


def _post(payload):
    request = RequestFactory().post(
        "/api/plan/", data=json.dumps(payload), content_type="application/json"
    )
    return views.plan(request)


def _post_routes(payload):
    request = RequestFactory().post(
        "/api/plan/routes/", data=json.dumps(payload), content_type="application/json"
    )
    return views.plan_routes(request)


def _post_assess(payload):
    request = RequestFactory().post(
        "/api/plan/assess/", data=json.dumps(payload), content_type="application/json"
    )
    return views.plan_assess(request)


@pytest.fixture()
def weather_mocks():
    responses.add_callback(responses.GET, WEATHER_URL, callback=_weather_callback,
                           content_type="application/json")


class TestPlanValidation:
    def test_invalid_json(self):
        request = RequestFactory().post("/api/plan/", data="{oops", content_type="application/json")
        response = views.plan(request)
        assert response.status_code == 400

    @responses.activate
    def test_load_weight_must_be_positive(self):
        response = _post(_post_body(load_weight_lb=0))
        assert response.status_code == 400
        assert "load_weight_lb" in json.loads(response.content)["errors"]

    @responses.activate
    def test_load_weight_has_no_upper_limit(self):
        # huge but valid load passes validation; geocode happens next (mocked)
        responses.add(responses.GET, GEOCODE_URL, json=_geo_body("Chicago", 41.875, -87.65),
                      match=[responses.matchers.query_param_matcher({"name": "Chicago"}, strict_match=False)])
        responses.add(responses.GET, GEOCODE_URL, json={"results": []},
                      match=[responses.matchers.query_param_matcher({"name": "Evanston"}, strict_match=False)])
        response = _post(_post_body(load_weight_lb=500_000))
        assert response.status_code == 400  # fails on unknown destination, NOT weight
        assert "load_weight_lb" not in json.loads(response.content)["errors"]

    @responses.activate
    def test_past_departure_rejected(self):
        _mock_short_trip_plan_mocks()
        past = (datetime.now(timezone.utc) - timedelta(days=1)).strftime("%Y-%m-%dT08:00")
        response = _post(_post_body(departure_local=past))
        assert response.status_code == 400
        assert "departure_local" in json.loads(response.content)["errors"]

    @responses.activate
    def test_departure_beyond_forecast_horizon_rejected(self):
        _mock_short_trip_plan_mocks()
        far = (datetime.now(timezone.utc) + timedelta(days=20)).strftime("%Y-%m-%dT08:00")
        response = _post(_post_body(departure_local=far))
        assert response.status_code == 400
        assert "forecast horizon" in json.loads(response.content)["errors"]["departure_local"][0]

    @responses.activate
    def test_same_place_rejected(self):
        responses.add(responses.GET, GEOCODE_URL, json=_geo_body("Chicago", 41.875, -87.65),
                      match=[responses.matchers.query_param_matcher({"name": "Chicago"}, strict_match=False)])
        responses.add(responses.GET, GEOCODE_URL,
                      json=_geo_body("Chicago Heights", 41.875, -87.65),
                      match=[responses.matchers.query_param_matcher({"name": "Chicago Heights"}, strict_match=False)])
        response = _post(_post_body(destination="Chicago Heights"))
        assert response.status_code == 400
        assert "same place" in json.loads(response.content)["errors"]["destination"][0]


@pytest.mark.usefixtures("weather_mocks")
class TestPickedCoordinates:
    """Optional *_coords/*_timezone from the frontend place-picker.

    No geocode mocks are registered in these tests: if the view tried to
    geocode, the real HTTP call would fail and the pipeline would 502.
    """

    @responses.activate
    def test_coords_skip_geocode_and_resolve_exactly(self):
        responses.add(responses.POST, ORS_URL, json=ors_collection(
            ors_feature(18000, 1300), ors_feature(18500, 1400), ors_feature(19000, 1500)))
        departure = (datetime.now(timezone.utc) + timedelta(days=1)).strftime("%Y-%m-%dT08:00")
        response = _post({
            "origin": "Springfield, Illinois, United States",
            "destination": "Peoria, Illinois, United States",
            "origin_coords": [39.7817, -89.6501],
            "destination_coords": [40.6936, -89.589],
            "origin_timezone": "America/Chicago",
            "destination_timezone": "America/Chicago",
            "departure_local": departure,
            "load_weight_lb": 34000,
        })
        assert response.status_code == 200
        trip = json.loads(response.content)["trip"]
        assert trip["origin"] == "Springfield, Illinois, United States"
        assert trip["origin_coords"] == [39.7817, -89.6501]
        assert trip["destination_coords"] == [40.6936, -89.589]

    def test_out_of_range_coords_rejected(self):
        departure = (datetime.now(timezone.utc) + timedelta(days=1)).strftime("%Y-%m-%dT08:00")
        response = _post(_post_body(origin_coords=[95.0, -89.0], departure_local=departure))
        assert response.status_code == 400
        assert "origin_coords" in json.loads(response.content)["errors"]


@pytest.mark.usefixtures("weather_mocks")
class TestPlanHappyPath:
    @responses.activate
    def test_plan_returns_three_scored_routes(self):
        _mock_short_trip_plan_mocks()
        response = _post(_post_body())
        assert response.status_code == 200
        payload = json.loads(response.content)

        assert payload["plan_id"]
        assert len(payload["routes"]) == 3
        trip = payload["trip"]
        assert trip["departure_utc"].endswith("+00:00") or trip["departure_utc"].endswith("Z")
        assert trip["load_weight_lb"] == 34000

        rec = payload["recommendation"]
        assert rec["route_id"] == "route-1"  # tie on risk, shortest duration wins
        assert rec["reasons"]

        for route in payload["routes"]:
            assert route["geometry"], "geometry must be present for the map"
            cps = route["checkpoints"]
            assert cps[0]["mile"] == 0.0
            assert cps[-1]["mile"] == pytest.approx(route["distance_mi"], rel=1e-6)
            assert all("eta_utc" in c for c in cps)
            assert all(c["unknown"] is False for c in cps)
            # band miles sum exactly to the route distance
            assert sum(route["risk_miles"].values()) == pytest.approx(
                route["distance_mi"], rel=1e-9
            )
        # gentle mock weather -> every checkpoint Low, nothing blocked
        first = payload["routes"][0]
        assert first["risk_miles"]["low"] == pytest.approx(first["distance_mi"])
        assert first["blocked"] is False
        assert first["recommended"] is True


@pytest.mark.usefixtures("weather_mocks")
class TestStagedPlan:
    """POST /api/plan/routes/ (stage 1) and POST /api/plan/assess/
    (stage 2): the staged contract the progressive-loading frontend uses.
    """

    @responses.activate
    def test_routes_stage_returns_plan_without_weather(self):
        _mock_short_trip_plan_mocks()
        response = _post_routes(_post_body())
        assert response.status_code == 200
        payload = json.loads(response.content)

        assert payload["status"] == "routed"
        assert payload["plan_id"]
        assert len(payload["routes"]) == 3
        trip = payload["trip"]
        assert trip["load_weight_lb"] == 34000
        assert "recommendation" not in payload

        for route in payload["routes"]:
            assert route["geometry"], "geometry must be present for the map"
            assert route["duration_h"] > 0
            cps = route["checkpoints"]
            assert cps[0]["mile"] == 0.0
            assert cps[-1]["mile"] == pytest.approx(route["distance_mi"], rel=1e-6)
            # stage 1 carries positions/timing only — no weather risk yet
            assert all(set(c.keys()) == {"mile", "lat", "lon", "eta_utc"} for c in cps)

    @responses.activate
    def test_assess_completes_staged_plan(self):
        _mock_short_trip_plan_mocks()
        routed = json.loads(_post_routes(_post_body()).content)

        response = _post_assess({"plan_id": routed["plan_id"], "load_weight_lb": 34000})
        assert response.status_code == 200
        payload = json.loads(response.content)

        assert payload["plan_id"] == routed["plan_id"]
        rec = payload["recommendation"]
        assert rec["route_id"] == "route-1"
        first = payload["routes"][0]
        assert first["recommended"] is True
        assert first["risk_miles"]["low"] == pytest.approx(first["distance_mi"])
        assert all(c["unknown"] is False for c in first["checkpoints"])
        # geometry survives the merge
        assert first["geometry"] == routed["routes"][0]["geometry"]

    @responses.activate
    def test_assess_unknown_plan_is_404(self):
        response = _post_assess({"plan_id": "nope123", "load_weight_lb": 34000})
        assert response.status_code == 404

    @responses.activate
    def test_assess_validates_load_weight(self):
        _mock_short_trip_plan_mocks()
        routed = json.loads(_post_routes(_post_body()).content)
        response = _post_assess({"plan_id": routed["plan_id"], "load_weight_lb": 0})
        assert response.status_code == 400
        assert "load_weight_lb" in json.loads(response.content)["errors"]

    @responses.activate
    def test_routes_stage_validates_load_weight(self):
        response = _post_routes(_post_body(load_weight_lb=0))
        assert response.status_code == 400
        assert "load_weight_lb" in json.loads(response.content)["errors"]


@pytest.mark.usefixtures("weather_mocks")
class TestHeatmap:
    @responses.activate
    def test_heatmap_grid_for_recommended_route(self):
        _mock_short_trip_plan_mocks()
        plan_response = _post(_post_body())
        assert plan_response.status_code == 200
        plan_id = json.loads(plan_response.content)["plan_id"]

        request = RequestFactory().get(f"/api/plan/heatmap/?plan_id={plan_id}")
        response = views.plan_heatmap(request)
        assert response.status_code == 200
        grid = json.loads(response.content)
        assert grid["source"] == "recommended route corridor"
        assert len(grid["hours_utc"]) == 48
        n_points = len(grid["points"])
        assert 40 <= n_points <= 200
        assert len(grid["risk"]) == n_points
        assert all(len(row) == 48 for row in grid["risk"])
        assert all(v >= -1 for row in grid["risk"] for v in row)

    def test_unknown_plan_id_is_404(self):
        request = RequestFactory().get("/api/plan/heatmap/?plan_id=nope")
        response = views.plan_heatmap(request)
        assert response.status_code == 404

    @responses.activate
    def test_reassess_clears_cached_heatmap(self):
        _mock_short_trip_plan_mocks()
        routes_response = _post_routes(_post_body())
        assert routes_response.status_code == 200
        plan_id = json.loads(routes_response.content)["plan_id"]

        assess_response = _post_assess({"plan_id": plan_id, "load_weight_lb": 30000})
        assert assess_response.status_code == 200

        # A grid cached before a re-assessment must not survive it: the
        # recommendation may move to a different route.
        planstore.attach_heatmap(plan_id, {"stale": True})
        reassess_response = _post_assess({"plan_id": plan_id, "load_weight_lb": 30000})
        assert reassess_response.status_code == 200
        assert planstore.get(plan_id)["heatmap"] is None
