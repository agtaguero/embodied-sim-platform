from pydantic import BaseModel, ConfigDict, Field


class ExecutionCreate(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    plan_id: str = Field(min_length=1, max_length=100)
    model_id: str = Field(min_length=1, max_length=100)
    name: str | None = Field(default=None, min_length=1, max_length=160)
    capture: bool = True


class RunBudget(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    candidate_budget: int = Field(default=1000, ge=1, le=100000)
    wall_seconds: int = Field(default=7200, ge=10, le=2592000)
    candidate_wall_seconds: int = Field(default=1800, ge=10, le=7200)


class ModelValidation(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    name: str | None = Field(default=None, min_length=1, max_length=120)
