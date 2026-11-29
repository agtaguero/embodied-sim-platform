"""Control-plane inputs. Provider implementation paths are never user inputs."""
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class GenerationRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    recipe_id: str = Field(min_length=1, max_length=160)
    # Keep requests saved before version selection byte-for-byte replayable.
    recipe_target: str | None = Field(default=None, pattern="^[a-f0-9]{64}$", exclude_if=lambda value: value is None)
    purpose: Literal["DATASET", "NATIVE_VALIDATION"] = "DATASET"
    target_episodes: int = Field(default=1, ge=1, le=1000)
    max_candidates: int = Field(default=10, ge=1, le=10000)
    max_wall_seconds: int = Field(default=600, ge=10, le=86400)
    max_steps: int = Field(default=1000, ge=1, le=200000)
    seed: int = Field(default=42, ge=0, le=2**31 - 1)
    max_bytes: int = Field(default=512 * 1024 * 1024, ge=1024, le=8 * 1024**3)
    source_dataset_id: str | None = Field(default=None, min_length=1, max_length=128)
    split: Literal["TRAIN", "DEV"] = "TRAIN"


class GenerationSubmit(BaseModel):
    model_config = ConfigDict(extra="forbid")
    plan_id: str = Field(min_length=1, max_length=128)
