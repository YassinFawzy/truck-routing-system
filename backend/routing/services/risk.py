"""Weather risk classification — pure functions, no I/O, no Django.

Band convention — half-open intervals [lower, upper):
A value equal to a shared band edge belongs to the HIGHER band. This matches
the wind column of the spec, where 25 mph is Moderate (not Low) and 45 mph is
Severe (not High). The No-Travel column keeps the spec's explicit
comparators — wind >= 55, rain > 1.00, snow > 3.00 — so rain at exactly
1.00 in/hr stays Severe and snow at exactly 3.00 in/hr stays Severe.

Examples (pin in tests):
    wind  24.9 -> low        wind  25.0 -> moderate   wind  55.0 -> no_travel
    rain  0.25 -> high       rain  0.50 -> severe     rain  1.00 -> severe
    snow  1.00 -> high       snow  2.00 -> severe     snow  3.00 -> severe

Load rules (from the spec, strict inequalities):
    1. wind >= 55 mph                  -> No Travel, any load
    2. 45 <= wind < 55 + load > 30,000 lb -> No Travel
    3. 35 <= wind < 45 + load > 40,000 lb -> at least Severe
Rules only ever RAISE a checkpoint's level, never lower it.
"""
from __future__ import annotations

from dataclasses import dataclass

LOW = "low"
MODERATE = "moderate"
HIGH = "high"
SEVERE = "severe"
NO_TRAVEL = "no_travel"

LEVEL_RANK: dict[str, int] = {
    LOW: 0,
    MODERATE: 1,
    HIGH: 2,
    SEVERE: 3,
    NO_TRAVEL: 4,
}

RULE_WIND_55 = "wind >= 55 mph -> No Travel (any load)"
RULE_WIND_45_HEAVY = "wind 45-54 mph + load > 30,000 lb -> No Travel"
RULE_WIND_35_HEAVIER = "wind 35-44 mph + load > 40,000 lb -> Severe"

HEAVY_LOAD_30K = 30_000.0  # strict > comparison
HEAVY_LOAD_40K = 40_000.0  # strict > comparison


def classify_wind(wind_mph: float) -> str:
    if wind_mph >= 55:
        return NO_TRAVEL
    if wind_mph >= 45:
        return SEVERE
    if wind_mph >= 35:
        return HIGH
    if wind_mph >= 25:
        return MODERATE
    return LOW


def classify_rain(rain_in_hr: float) -> str:
    if rain_in_hr > 1.00:
        return NO_TRAVEL
    if rain_in_hr >= 0.50:
        return SEVERE
    if rain_in_hr >= 0.25:
        return HIGH
    if rain_in_hr >= 0.10:
        return MODERATE
    return LOW


def classify_snow(snow_in_hr: float) -> str:
    if snow_in_hr > 3.00:
        return NO_TRAVEL
    if snow_in_hr >= 2.00:
        return SEVERE
    if snow_in_hr >= 1.00:
        return HIGH
    if snow_in_hr >= 0.50:
        return MODERATE
    return LOW


def worst(levels: list[str]) -> str:
    return max(levels, key=lambda lv: LEVEL_RANK[lv])


@dataclass(frozen=True)
class CheckpointRisk:
    wind: str
    rain: str
    snow: str
    level: str  # worst of the three conditions, after load rules
    no_travel: bool
    rule: str | None  # the load rule that fired, if any


def _load_rule(wind_mph: float, load_lb: float) -> tuple[str | None, bool]:
    """Return (forced_level_or_None, is_no_travel)."""
    if wind_mph >= 55:
        return NO_TRAVEL, True
    if 45 <= wind_mph < 55 and load_lb > HEAVY_LOAD_30K:
        return NO_TRAVEL, True
    if 35 <= wind_mph < 45 and load_lb > HEAVY_LOAD_40K:
        return SEVERE, False
    return None, False


def classify_checkpoint(
    wind_mph: float, rain_in_hr: float, snow_in_hr: float, load_lb: float
) -> CheckpointRisk:
    """Classify one checkpoint: weather bands, then load rules on top."""
    wind = classify_wind(wind_mph)
    rain = classify_rain(rain_in_hr)
    snow = classify_snow(snow_in_hr)

    level = worst([wind, rain, snow])
    forced, no_travel = _load_rule(wind_mph, load_lb)
    rule = None
    if forced is not None and LEVEL_RANK[forced] > LEVEL_RANK[level]:
        level = forced
        rule = RULE_WIND_45_HEAVY if forced == NO_TRAVEL and wind_mph < 55 else (
            RULE_WIND_55 if wind_mph >= 55 else RULE_WIND_35_HEAVIER
        )
    elif forced is not None:
        # Rule fired but does not raise the level (e.g. conditions already
        # worse). Still record which rule matched for transparency.
        no_travel = no_travel or level == NO_TRAVEL
        rule = RULE_WIND_55 if wind_mph >= 55 else (
            RULE_WIND_45_HEAVY if 45 <= wind_mph < 55 else RULE_WIND_35_HEAVIER
        )
    return CheckpointRisk(wind=wind, rain=rain, snow=snow, level=level,
                          no_travel=no_travel, rule=rule)
