from pydantic import BaseModel, ConfigDict, Field


class ExecutionCreate(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    plan_id: str = Field(min_length=1, max_length=100)
    model_id: str = Field(min_length=1, max_length=100)
    name: str | None = Field(default=None, min_length=1, max_length=160)


class RunBudget(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    wall_seconds: int = Field(default=86400, ge=1, le=2592000)
    startup_seconds: int = Field(default=600, ge=1, le=3600)
    log_bytes: int = Field(default=8 * 1024**2, ge=1024, le=8 * 1024**2)
