"""Bounded public requests; physical instance seeds remain separate from policy RNG."""
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from ..resources.models import Reference


class ResourceEvaluationRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    model_id: str = Field(min_length=1, max_length=100)
    instances: list[Reference] = Field(min_length=1, max_length=16)
    instruction_text: str = Field(default="Push the cube to the goal marker.", min_length=1, max_length=2000)
    instruction_locale: Literal["en", "zh", "und"] = "en"
    policy_seed: int = Field(default=42, ge=0, le=2**31 - 1)
    max_steps: int = Field(default=360, ge=1, le=600)
    capture: bool = True
    max_wall_seconds: int = Field(default=600, ge=10, le=7200)

    @field_validator("instruction_text")
    @classmethod
    def instruction(cls, value):
        if not value.strip():
            raise ValueError("Instruction cannot be blank")
        return value

    @field_validator("instances")
    @classmethod
    def unique_instances(cls, value):
        if any(item.kind != "instance" for item in value):
            raise ValueError("Only fixed instance versions can be evaluated")
        if len({item.version_id for item in value}) != len(value):
            raise ValueError("Instance versions cannot repeat")
        return value
