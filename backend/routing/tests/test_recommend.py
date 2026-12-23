"""Tests for route metrics and the recommendation ranking."""
from routing.services.recommend import RouteMetrics, recommend, route_metrics
from routing.services.risk import HIGH, LOW, MODERATE, NO_TRAVEL, SEVERE


def _metrics(owned_levels, total_mi=None):
    total = total_mi if total_mi is not None else sum(o for o, _ in owned_levels)
    return route_metrics(owned_levels, total)


def test_risk_miles_sum_to_distance():
    m = _metrics([(30, LOW), (50, HIGH), (20, MODERATE)])
    assert sum(m.risk_miles.values()) == 100


def test_unknown_miles_excluded_from_bands():
    m = _metrics([(50, HIGH), (50, None)])
    assert m.risk_miles[HIGH] == 50
    assert m.unknown_miles == 50
    assert m.avg_risk == 2.0  # weighted over known miles only


def test_no_travel_blocks_route():
    m = _metrics([(100, NO_TRAVEL)])
    assert m.blocked is True
    assert m.severe_plus_mi == 100  # folded into the severe key


def test_over_half_unknown_is_unusable():
    m = _metrics([(40, LOW), (60, None)])
    assert m.unusable is True
    m2 = _metrics([(50, LOW), (50, None)])
    assert m2.unusable is False  # exactly 50% is still usable


def test_cleanest_route_wins_even_if_slower():
    a = ("route-1", _metrics([(100, SEVERE)]), 10.0)
    b = ("route-2", _metrics([(60, HIGH), (40, LOW)]), 11.0)
    c = ("route-3", _metrics([(100, LOW)]), 12.0)
    rid, reasons, warnings = recommend([a, b, c])
    assert rid == "route-3"
    assert "fewest severe-or-worse miles" in reasons
    assert warnings == []


def test_blocked_route_excluded_but_reported():
    a = ("route-1", _metrics([(100, NO_TRAVEL)]), 10.0)
    b = ("route-2", _metrics([(50, SEVERE), (50, MODERATE)]), 12.0)
    rid, reasons, warnings = recommend([a, b])
    assert rid == "route-2"
    assert warnings == ["some routes are blocked by No-Travel conditions"]


def test_all_blocked_recommends_least_bad_with_warning():
    a = ("route-1", _metrics([(40, NO_TRAVEL), (60, HIGH)]), 10.0)
    b = ("route-2", _metrics([(90, NO_TRAVEL)]), 12.0)
    rid, reasons, warnings = recommend([a, b])
    assert rid == "route-1"
    assert any("ALL routes" in w for w in warnings)


def test_unusable_route_loses_to_usable():
    a = ("route-1", _metrics([(40, LOW), (60, None)]), 10.0)  # unusable
    b = ("route-2", _metrics([(100, MODERATE)]), 12.0)
    rid, _, warnings = recommend([a, b])
    assert rid == "route-2"
    assert warnings == ["some routes lack sufficient forecast data"]


def test_tie_breaks_to_shortest_duration():
    a = ("route-1", _metrics([(100, LOW)]), 11.0)
    b = ("route-2", _metrics([(100, LOW)]), 9.0)
    rid, _, _ = recommend([a, b])
    assert rid == "route-2"


def test_no_routes():
    rid, _, warnings = recommend([])
    assert rid is None and warnings
