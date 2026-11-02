"""Clients select saved cases and registered versions, never submit results."""
from typing import Literal
from pydantic import Field, model_validator

from ..evaluation_protocols import digest
from ..robotwin_execution.models import RunBudget
from ..robocasa_execution.models import RunBudget as RoboCasaBudget

from ..protocol_execution.models import ExecutionCreate
from ..protocol_plans.models import Named, StrictModel


class NativeSelection(StrictModel):
    source_kind: Literal["robotwin_native"]
    plan_id: str = Field(min_length=1, max_length=100)
    model_id: str = Field(min_length=1, max_length=100)
    capture: bool = True
    native_budget: RunBudget = Field(default_factory=RunBudget)


class RoboCasaSelection(StrictModel):
    source_kind: Literal["robocasa_native_stream"]
    plan_id: str = Field(min_length=1, max_length=100)
    model_id: str = Field(min_length=1, max_length=100)
    capture: bool = True
    native_budget: RoboCasaBudget = Field(default_factory=RoboCasaBudget)


class Create(Named):
    members: list[ExecutionCreate | NativeSelection | RoboCasaSelection] = Field(min_length=2, max_length=32)

    @model_validator(mode="after")
    def unique_members(self):
        selections = [digest(member.model_dump()) for member in self.members]
        if len(set(selections)) != len(selections):
            raise ValueError("Duplicate member selections are not permitted")
        return self


class Copy(Named):
    members: list[ExecutionCreate | NativeSelection | RoboCasaSelection] | None = Field(default=None, min_length=2, max_length=32)

    @model_validator(mode="after")
    def unique_members(self):
        if self.members is not None:
            selections = [digest(member.model_dump()) for member in self.members]
            if len(set(selections)) != len(selections):
                raise ValueError("Duplicate member selections are not permitted")
        return self


class Dispatch(StrictModel):
    allow_partial: bool = False


class RunCreate(StrictModel):
    pass
