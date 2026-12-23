"""Pydantic schemas for API input validation."""
from pydantic import BaseModel, Field, field_validator


class PlanRequest(BaseModel):
    """Body of POST /api/plan/.

    departure_local: naive ISO local wall-clock at the origin
    ("2026-12-25T08:00"). A timezone-aware ISO string is also accepted and
    treated as an absolute instant.
    load_weight_lb: cargo + vehicle load in pounds; required, > 0, no upper
    limit.
    """

    origin: str = Field(min_length=2, max_length=200)
    destination: str = Field(min_length=2, max_length=200)
    departure_local: str
    load_weight_lb: float = Field(gt=0)

    @field_validator("origin", "destination")
    @classmethod
    def strip(cls, v: str) -> str:
        v = v.strip()
        if not v:
            raise ValueError("must not be blank")
        return v
