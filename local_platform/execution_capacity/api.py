"""Read and adjust only this data root's finite local execution budget."""
from typing import Literal
import subprocess

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, StrictInt, Field, field_validator

from .service import CapacityConflict, CapacityOwnershipError


class CapacityConfiguration(BaseModel):
    model_config = ConfigDict(extra="forbid")
    cpu_slots: Literal[1, 2]
    gpu_devices: list[StrictInt] | None = Field(default=None, max_length=2)

    @field_validator("cpu_slots", mode="before")
    @classmethod
    def integer_slots(cls, value):
        if type(value) is not int:
            raise ValueError("cpu_slots must be the integer 1 or 2")
        return value


def mount_execution_capacity_api(app, capacity):
    @app.get("/api/execution-capacity")
    def snapshot():
        return capacity.snapshot()

    @app.put("/api/execution-capacity/config")
    def configure(request: CapacityConfiguration):
        try:
            return capacity.configure(request.cpu_slots, request.gpu_devices)
        except CapacityConflict as exc:
            raise HTTPException(409, str(exc)) from exc
        except CapacityOwnershipError as exc:
            raise HTTPException(503, "Local execution capacity is unavailable") from exc
        except (OSError, subprocess.SubprocessError) as exc:
            raise HTTPException(503, "NVIDIA GPU discovery is unavailable") from exc
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
