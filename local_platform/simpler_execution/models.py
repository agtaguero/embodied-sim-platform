from pydantic import BaseModel, ConfigDict, Field


class ExecutionCreate(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    model_id: str | None = Field(default=None, min_length=1, max_length=100, pattern=r"^[a-zA-Z0-9][a-zA-Z0-9_.-]*$", exclude_if=lambda v: v is None)
    plan_id: str = Field(min_length=1, max_length=100)
    name: str | None = Field(default=None, min_length=1, max_length=160)


class RunBudget(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    wall_seconds: int = Field(default=3600, ge=1, le=86400)
    startup_seconds: int = Field(default=600, ge=1, le=3600)
    log_bytes: int = Field(default=8 * 1024**2, ge=1024, le=8 * 1024**2)
