"""Only existing metadata plans and registered models may be selected."""
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from .capture import capture_mode


class ExecutionCreate(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    plan_id: str = Field(min_length=1, max_length=100)
    model_id: str = Field(min_length=1, max_length=100)
    capture: bool = True
    capture_mode: Literal["none", "preview", "video"] | None = None
    reference_seed: int | None = Field(default=None, ge=0, lt=2**31)

    @model_validator(mode="before")
    @classmethod
    def normalize_capture(cls, value):
        if isinstance(value, dict):
            mode = capture_mode(value)
            return {**value, "capture": mode != "none", "capture_mode": mode}
        return value
