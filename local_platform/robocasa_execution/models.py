from pydantic import BaseModel, ConfigDict, Field


class ExecutionCreate(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    plan_id: str = Field(min_length=1, max_length=100)
    model_id: str = Field(min_length=1, max_length=100)
    name: str | None = Field(default=None, min_length=1, max_length=160)
    capture: bool = True


class RunBudget(BaseModel):
    """One explicit invocation, including prefix reconstruction, never a score reset."""
    model_config = ConfigDict(extra="forbid", strict=True)
    case_budget: int = Field(default=1, ge=1, le=2500)
    action_budget: int = Field(default=20000, ge=1, le=20_000_000)
    wall_seconds: int = Field(default=1800, ge=1, le=86400)


class ModelValidation(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    name: str | None = Field(default=None, min_length=1, max_length=120)
