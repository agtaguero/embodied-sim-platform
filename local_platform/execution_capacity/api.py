"""Read and adjust only this data root's finite local execution budget."""
import subprocess

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, StrictInt, StrictStr, Field

from .service import CapacityConflict, CapacityOwnershipError


class CapacityConfiguration(BaseModel):
    model_config = ConfigDict(extra="forbid")
    cpu_slots: StrictInt = Field(gt=0, le=2**63 - 1)
    gpu_devices: list[StrictInt | StrictStr] | None = None
    gpu_min_free_memory_mib: StrictInt | None = Field(default=None, ge=0, le=2**63 - 1)


def mount_execution_capacity_api(app, capacity):
    @app.get("/api/execution-capacity")
    def snapshot():
        return capacity.snapshot()

    @app.put("/api/execution-capacity/config")
    def configure(request: CapacityConfiguration):
        try:
            return capacity.configure(request.cpu_slots, request.gpu_devices, request.gpu_min_free_memory_mib)
        except CapacityConflict as exc:
            raise HTTPException(409, str(exc)) from exc
        except CapacityOwnershipError as exc:
            raise HTTPException(503, "Local execution capacity is unavailable") from exc
        except (OSError, subprocess.SubprocessError) as exc:
            raise HTTPException(503, "NVIDIA GPU discovery is unavailable") from exc
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
