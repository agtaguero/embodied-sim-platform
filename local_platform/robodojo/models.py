from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class ExecutionCreate(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    plan_id: str = Field(min_length=1, max_length=100)
    model_id: Literal["robodojo-pi05-seed0", "robodojo-pi05-seed1", "robodojo-pi05-seed2"] | None = None
    name: str | None = Field(default=None, min_length=1, max_length=160)
    asset_component: Literal["assets", "assets-stack-bowls-seed0"] = "assets"


class RunBudget(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    wall_seconds: int = Field(default=3600, ge=1, le=86400)
    log_bytes: int = Field(default=128 * 1024**2, ge=1024, le=1024**3)
