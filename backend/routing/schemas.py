"""Pydantic schemas for API input validation."""
from pydantic import BaseModel, Field, field_validator


class PlanRequest(BaseModel):
    """Body of POST /api/plan/ (the compatibility orchestrator) and — with
    the same shape — POST /api/plan/routes/ (stage 1 of the split flow).

    departure_local: naive ISO local wall-clock at the origin
    ("2026-12-25T08:00"). A timezone-aware ISO string is also accepted and
    treated as an absolute instant.
    load_weight_lb: cargo + vehicle load in pounds; required, > 0, no upper
    limit. Validated in BOTH stages: stage 1 carries it so the plan id and
    trip summary are stable, stage 2 applies it to the risk thresholds.

    origin/destination may also carry optional *_coords (and *_timezone)
    from a frontend place-picker. When coordinates are present the text is
    used as the display label and the geocoder is skipped — the request is
    resolved exactly as the user picked it. Text-only callers keep the
    geocode path unchanged.
    """

    origin: str = Field(min_length=2, max_length=200)
    destination: str = Field(min_length=2, max_length=200)
    origin_coords: tuple[float, float] | None = None
    destination_coords: tuple[float, float] | None = None
    origin_timezone: str | None = Field(default=None, max_length=64)
    destination_timezone: str | None = Field(default=None, max_length=64)
    departure_local: str
    load_weight_lb: float = Field(gt=0)

    @field_validator("origin", "destination")
    @classmethod
    def strip(cls, v: str) -> str:
        v = v.strip()
        if not v:
            raise ValueError("must not be blank")
        return v

    @field_validator("origin_coords", "destination_coords")
    @classmethod
    def coord_range(cls, v: tuple[float, float] | None) -> tuple[float, float] | None:
        if v is None:
            return v
        lat, lon = v
        if not (-90 <= lat <= 90):
            raise ValueError("latitude must be between -90 and 90")
        if not (-180 <= lon <= 180):
            raise ValueError("longitude must be between -180 and 180")
        return v

    @field_validator("origin_timezone", "destination_timezone")
    @classmethod
    def tz_blank_to_none(cls, v: str | None) -> str | None:
        if v is None:
            return v
        v = v.strip()
        return v or None


class PlanRoutesRequest(PlanRequest):
    """Body of POST /api/plan/routes/ — stage 1: validate, geocode, route,
    place checkpoints. Same fields as the orchestrator body; the load rides
    along so the plan id and trip summary are stable across stages.
    """

    pass


class PlanAssessRequest(BaseModel):
    """Body of POST /api/plan/assess/ — stage 2: bulk weather, risk
    classification and the recommendation for a stored plan.
    load_weight_lb must ride here because the risk thresholds depend on it.
    """

    plan_id: str = Field(min_length=4, max_length=64)
    load_weight_lb: float = Field(gt=0)
