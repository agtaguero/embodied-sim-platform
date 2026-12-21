"""Run requests and immutable worker-result contracts."""
from __future__ import annotations

from typing import Any, Literal
from pydantic import BaseModel, ConfigDict, Field, model_validator


MAX_RUN_STEPS = 20_000


class SimulationDefaults(BaseModel):
    @model_validator(mode="before")
    @classmethod
    def select_native_default(cls, values):
        if isinstance(values, dict) and "simulation_backend" not in values:
            values = {**values, "simulation_backend": (
                "physx_cuda" if values.get("benchmark_id") == "maniskill" else "physx_cpu")}
        return values


class RunCreate(SimulationDefaults):
    model_config = ConfigDict(extra="forbid")
    benchmark_id: str = Field(min_length=1, max_length=100)
    task_id: str = Field(min_length=1, max_length=240)
    backend_id: str = Field(min_length=1, max_length=100)
    policy_id: str = "random"
    episodes: int = Field(default=3, ge=1, le=50)
    max_steps: int = Field(default=200, ge=1, le=MAX_RUN_STEPS)
    seed: int = Field(default=42, ge=0, le=2**31 - 1)
    max_wall_seconds: int = Field(default=600, ge=10, le=7200)
    capture_mode: Literal["none", "preview", "video"] = "none"
    purpose: Literal["environment_smoke_test", "model_evaluation"] = "environment_smoke_test"
    model_id: str | None = None
    init_state_index: int = Field(default=0, ge=0, le=49)
    robot_id: str | None = Field(default=None, max_length=100)
    control_mode: str | None = Field(default=None, max_length=100)
    observation_mode: str | None = Field(default=None, max_length=100)
    simulation_backend: Literal["physx_cpu", "physx_cuda"] = "physx_cuda"
    robotwin_task_config: Literal["clean", "randomized"] = "clean"
    dataset_split: Literal["pretrain", "target"] = "target"
    simpler_preset: str | None = Field(default=None, min_length=1, max_length=240)


class BatchCreate(SimulationDefaults):
    model_config = ConfigDict(extra="forbid")
    benchmark_id: str = Field(min_length=1, max_length=100)
    suite: str | None = Field(default=None, max_length=100)
    task_ids: list[str] | None = Field(default=None, min_length=1, max_length=1000)
    episodes: int = Field(default=1, ge=1, le=50)
    max_steps: int | None = Field(default=None, ge=1, le=MAX_RUN_STEPS)
    seed: int = Field(default=42, ge=0, le=2**31 - 1)
    policy_id: Literal["random", "zero"] = "random"
    capture_mode: Literal["none", "preview", "video"] = "none"
    max_wall_seconds: int = Field(default=600, ge=10, le=7200)
    init_state_index: int = Field(default=0, ge=0, le=49)
    robot_id: str | None = Field(default=None, max_length=100)
    control_mode: str | None = Field(default=None, max_length=100)
    observation_mode: str | None = Field(default=None, max_length=100)
    simulation_backend: Literal["physx_cpu", "physx_cuda"] = "physx_cuda"
    robotwin_task_config: Literal["clean", "randomized"] = "clean"
    dataset_split: Literal["pretrain", "target"] = "target"
    simpler_preset: str | None = Field(default=None, min_length=1, max_length=240)


class EpisodeResult(BaseModel):
    model_config = ConfigDict(strict=True, extra="allow")
    episode: int = Field(ge=1)
    seed: int | None = None
    reward: float
    steps: int = Field(ge=0)
    success: bool | None
    terminated: bool
    truncated: bool


class ResultProvenance(BaseModel):
    model_config = ConfigDict(strict=True, extra="allow")
    benchmark: str
    task: str
    backend: str
    policy: str
    seed: int
    versions: dict[str, str | None]
    python: str
    executable: str
    is_mock: Literal[False]
    eligible_for_comparison: bool


class WorkerResult(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    validation_kind: Literal["environment_smoke_test", "model_evaluation"]
    episodes: list[EpisodeResult]
    provenance: ResultProvenance
    summary: dict[str, Any]
    trajectory: list[dict[str, Any]]
