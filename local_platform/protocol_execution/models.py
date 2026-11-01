"""Only existing metadata plans and registered models may be selected."""
from pydantic import BaseModel, ConfigDict, Field


class ExecutionCreate(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    plan_id: str = Field(min_length=1, max_length=100)
    model_id: str = Field(min_length=1, max_length=100)
    capture: bool = True
    reference_seed: int | None = Field(default=None, ge=0, lt=2**31)
