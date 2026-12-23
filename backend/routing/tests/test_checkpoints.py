"""Tests for checkpoint spacing, ETA math, and mile ownership."""
from datetime import datetime, timedelta, timezone

import pytest

from routing.services.checkpoints import (
    Checkpoint,
    build_point_profile,
    effective_spacing,
    place_checkpoints,
    select_miles,
    spacing_for,
)

DEPARTURE = datetime(2026, 12, 25, 14, 0, tzinfo=timezone.utc)


def synthetic_route(total_mi: float):
    """Route along the equator: 0.05-deg steps (~3.46 mi) with linear anchors.

    Returns (coords, anchors, total_mi) — geometry [(lat, lon)], anchors
    [(index, cum_dist_m, cum_dur_s)] with 25 m/s constant speed.
    """
    meters = total_mi * 1609.344
    n_gaps = 100
    step_m = meters / n_gaps
    step_deg = step_m / 111_319.49
    coords = [(0.0, round(i * step_deg, 7)) for i in range(n_gaps + 1)]
    anchors = [(i, i * step_m, (i * step_m) / 25.0) for i in range(n_gaps + 1)]
    return coords, anchors, total_mi


def test_spacing_tiers():
    assert spacing_for(99.9) == 10.0
    assert spacing_for(100) == 25.0
    assert spacing_for(300) == 25.0
    assert spacing_for(300.1) == 50.0


def test_effective_spacing_respects_cap():
    # 2500 mi at tier 50 would need 50 spacing points > 38 -> widened
    assert effective_spacing(2500) >= 50
    assert effective_spacing(2500) == 66  # ceil(2500/38)


def test_select_miles_origin_and_destination_always_present():
    assert select_miles(345.8)[0] == 0.0
    assert select_miles(345.8)[-1] == pytest.approx(345.8)
    assert select_miles(8) == [0.0, 8.0]  # trip shorter than spacing
    assert select_miles(10) == [0.0, 10.0]  # exactly one spacing interval


def test_select_miles_drops_point_next_to_destination():
    miles = select_miles(12.0)  # spacing 10 -> [0, 10, 12]; 12-10 = 2 < 5 -> drop
    assert miles == [0.0, 12.0]


def test_cap_limits_checkpoint_count():
    miles = select_miles(2500)
    assert len(miles) <= 40


def test_place_checkpoints_mile_zero_and_destination():
    coords, anchors, total_mi = synthetic_route(345.8)
    cps = place_checkpoints(coords, anchors, total_mi, DEPARTURE)
    assert cps[0].mile == 0.0
    assert pytest.approx(cps[-1].mile, rel=1e-9) == total_mi
    assert cps[0].lat == 0.0 and cps[0].lon == 0.0
    assert cps[0].eta_utc == DEPARTURE  # driving time starts at departure


def test_eta_is_departure_plus_cumulative_drive_time():
    coords, anchors, total_mi = synthetic_route(345.8)
    cps = place_checkpoints(coords, anchors, total_mi, DEPARTURE)
    total_s = anchors[-1][2]
    for cp in cps:
        expected = DEPARTURE + timedelta(seconds=total_s * cp.mile / total_mi)
        assert abs((cp.eta_utc - expected).total_seconds()) < 5


def test_checkpoint_positions_follow_the_road():
    coords, anchors, total_mi = synthetic_route(345.8)
    cps = place_checkpoints(coords, anchors, total_mi, DEPARTURE)
    # the 50-mile checkpoint sits ~50/345.8 of the way along the lon span
    total_deg = coords[-1][1]
    expected_lon = total_deg * (50 / total_mi)
    fifty = next(c for c in cps if c.mile == 50.0)
    assert fifty.lon == pytest.approx(expected_lon, abs=1e-6)
    assert fifty.lat == 0.0


def test_ownership_sums_to_total():
    coords, anchors, total_mi = synthetic_route(345.8)
    cps = place_checkpoints(coords, anchors, total_mi, DEPARTURE)
    assert cps[0].owned_miles == 0.0  # mile 0 owns nothing
    assert sum(c.owned_miles for c in cps) == pytest.approx(total_mi, rel=1e-9)


def test_build_point_profile_fills_gaps():
    coords = [(0.0, i * 0.1) for i in range(5)]
    anchors = [(0, 0.0, 0.0), (2, 100.0, 50.0), (4, 200.0, 100.0)]
    cum_d, cum_t = build_point_profile(coords, anchors)
    assert cum_d == [0.0, 50.0, 100.0, 150.0, 200.0]
    assert cum_t == [0.0, 25.0, 50.0, 75.0, 100.0]
