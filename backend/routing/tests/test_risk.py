"""Boundary tests for the risk engine — every threshold edge pinned."""
import pytest

from routing.services.risk import (
    HIGH,
    LOW,
    MODERATE,
    NO_TRAVEL,
    SEVERE,
    classify_checkpoint,
    classify_rain,
    classify_snow,
    classify_wind,
)


@pytest.mark.parametrize("mph,expected", [
    (0, LOW), (24.9, LOW), (25.0, MODERATE), (34.9, MODERATE),
    (35.0, HIGH), (44.9, HIGH), (45.0, SEVERE), (54.9, SEVERE),
    (55.0, NO_TRAVEL), (80, NO_TRAVEL),
])
def test_wind_bands(mph, expected):
    assert classify_wind(mph) == expected


@pytest.mark.parametrize("inch,expected", [
    (0, LOW), (0.09, LOW), (0.10, MODERATE), (0.249, MODERATE),
    (0.25, HIGH), (0.499, HIGH), (0.50, SEVERE), (0.999, SEVERE),
    (1.00, SEVERE), (1.01, NO_TRAVEL),
])
def test_rain_bands(inch, expected):
    assert classify_rain(inch) == expected


@pytest.mark.parametrize("inch,expected", [
    (0, LOW), (0.49, LOW), (0.50, MODERATE), (0.999, MODERATE),
    (1.00, HIGH), (1.99, HIGH), (2.00, SEVERE), (2.99, SEVERE),
    (3.00, SEVERE), (3.01, NO_TRAVEL),
])
def test_snow_bands(inch, expected):
    assert classify_snow(inch) == expected


def test_worst_of_conditions():
    risk = classify_checkpoint(10, 0.02, 0.0, 15000)
    assert risk.wind == LOW and risk.rain == LOW and risk.snow == LOW
    assert risk.level == LOW and not risk.no_travel and risk.rule is None


def test_worst_condition_wins():
    # gentle wind, heavy rain -> checkpoint is High (rain drives it)
    risk = classify_checkpoint(10, 0.30, 0.0, 15000)
    assert risk.level == HIGH and risk.no_travel is False


def test_load_rule_wind55_no_travel_any_load():
    risk = classify_checkpoint(56, 0.0, 0.0, 5000)
    assert risk.level == NO_TRAVEL and risk.no_travel and risk.rule


def test_load_rule_45k_boundary_30000_exactly_does_not_trigger():
    risk = classify_checkpoint(50, 0.0, 0.0, 30_000)
    assert risk.level == SEVERE and not risk.no_travel  # wind band only


def test_load_rule_45_54_over_30k_is_no_travel():
    risk = classify_checkpoint(50, 0.0, 0.0, 30_001)
    assert risk.level == NO_TRAVEL and risk.no_travel and risk.rule


def test_load_rule_35_44_over_40k_raises_to_severe():
    risk = classify_checkpoint(40, 0.02, 0.0, 40_001)
    assert risk.level == SEVERE and not risk.no_travel and risk.rule


def test_load_rule_40k_exactly_does_not_trigger():
    risk = classify_checkpoint(40, 0.0, 0.0, 40_000)
    assert risk.level == HIGH  # no rule, but wind 40 mph is High by the table
    assert risk.rule is None and not risk.no_travel


def test_load_rules_only_raise():
    # conditions already Severe; the 35-44 + >40k rule matches but changes nothing
    risk = classify_checkpoint(42, 0.0, 0.0, 50_000)
    assert risk.level == SEVERE and risk.rule  # rule recorded, level unchanged
