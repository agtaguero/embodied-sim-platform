"""Read and adjust only this data root's finite local execution budget."""
import subprocess
from typing import Annotated, Literal

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, StrictInt, StrictStr, Field, model_validator

from .service import CapacityConflict, CapacityOwnershipError


class CapacityConfiguration(BaseModel):
    model_config = ConfigDict(extra="forbid")
    cpu_slots: Annotated[StrictInt, Field(gt=0, le=2**63 - 1)] | Literal['auto'] | None = None
    gpu_devices: list[StrictInt | StrictStr] | Literal['auto'] | None = None
    gpu_min_free_memory_mib: StrictInt | None = Field(default=None, ge=0, le=2**63 - 1)
    task_cpu_slots: StrictInt | None = Field(default=None, gt=0, le=2**63 - 1)
    execution_cpu_slots: Annotated[StrictInt, Field(gt=0, le=2**63 - 1)] | Literal['auto'] | None = None

    memory_mib: Annotated[StrictInt, Field(gt=0, le=2**63 - 1)] | Literal['auto'] | None = None
    ephemeral_storage_mib: Annotated[StrictInt, Field(gt=0, le=2**63 - 1)] | Literal['auto'] | None = None
    task_memory_mib: Annotated[StrictInt, Field(gt=0, le=2**63 - 1)] | Literal['auto'] | None = None
    task_ephemeral_storage_mib: Annotated[StrictInt, Field(gt=0, le=2**63 - 1)] | Literal['auto'] | None = None
    task_gpu_memory_mib: Annotated[StrictInt, Field(gt=0, le=2**63 - 1)] | Literal['whole_device'] | None = None

    @model_validator(mode='after')
    def nonempty(self):
        if all(value is None for value in self.model_dump().values()):
            raise ValueError('At least one resource pool setting is required')
        return self


def mount_execution_capacity_api(app, capacity):
    def describe(value):
        return {**value, 'execution_backend': 'kubernetes' if getattr(capacity, 'cluster_execution', None) is not None else 'local',
                'budget_scope': value.get('budget_scope', 'controller_local')}

    @app.get("/api/execution-capacity")
    def snapshot():
        return describe(capacity.snapshot())

    @app.put("/api/execution-capacity/config")
    def configure(request: CapacityConfiguration):
        try:
            return describe(capacity.configure(request.cpu_slots, request.gpu_devices, request.gpu_min_free_memory_mib,
                                      request.task_cpu_slots, request.execution_cpu_slots,
                                      **request.model_dump(include={'memory_mib', 'ephemeral_storage_mib', 'task_memory_mib',
                                                                    'task_ephemeral_storage_mib', 'task_gpu_memory_mib'})))
        except CapacityConflict as exc:
            raise HTTPException(409, str(exc)) from exc
        except CapacityOwnershipError as exc:
            raise HTTPException(503, "Local execution capacity is unavailable") from exc
        except (OSError, subprocess.SubprocessError) as exc:
            raise HTTPException(503, "Execution resource discovery is unavailable") from exc
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
