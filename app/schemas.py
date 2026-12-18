"""Request models and validation helpers."""
import hashlib
import json
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, StrictBool, field_validator

# Numbers must be real JSON numbers: "12", true and NaN are rejected rather than guessed.
Latitude = Annotated[float, Field(strict=True, ge=-90, le=90, allow_inf_nan=False)]
Longitude = Annotated[float, Field(strict=True, ge=-180, le=180, allow_inf_nan=False)]
PositiveAmount = Annotated[float, Field(strict=True, gt=0, allow_inf_nan=False)]


class Order(BaseModel):
    """One delivery order. Every field is required except `customer`.

    `temp_controlled` and `hazmat` have no default on purpose: a caller that forgets
    the hazmat flag must not get hazardous goods put on an unapproved truck.
    """

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    order_id: str = Field(min_length=1, max_length=64, pattern=r"^[A-Za-z0-9_-]+$")
    customer: str | None = Field(default=None, max_length=200)
    pickup_lat: Latitude
    pickup_lon: Longitude
    drop_lat: Latitude
    drop_lon: Longitude
    weight_kg: Annotated[PositiveAmount, Field(le=100_000)]
    volume_m3: Annotated[PositiveAmount, Field(le=1_000)]
    temp_controlled: StrictBool
    hazmat: StrictBool
    priority: Literal["express", "standard"]

    @field_validator("priority", mode="before")
    @classmethod
    def _normalise_priority(cls, value: Any) -> Any:
        return value.strip().lower() if isinstance(value, str) else value

    @property
    def is_express(self) -> bool:
        return self.priority == "express"

    def fingerprint(self) -> str:
        """Stable hash of the order body, used to tell a retry from a different order."""
        canonical = json.dumps(self.model_dump(), sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(canonical.encode()).hexdigest()


class BatchRequest(BaseModel):
    """Items are validated one by one in the service, so one bad order does not sink the batch."""

    model_config = ConfigDict(extra="forbid")

    orders: list[Any] = Field(min_length=1)


def describe_validation_errors(errors: list[dict]) -> list[dict]:
    """Turn pydantic errors into short `{field, problem}` entries."""
    details = []
    for err in errors:
        location = [str(part) for part in err.get("loc", ()) if part != "body"]
        details.append({
            "field": ".".join(location) or "body",
            "problem": err.get("msg", "invalid value"),
            "type": err.get("type", "value_error"),
        })
    return details
