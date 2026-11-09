"""Clients select saved cases and registered versions, never submit results."""
from pydantic import Field, model_validator

from ..evaluation_protocols import digest

from ..protocol_execution.models import ExecutionCreate
from ..protocol_plans.models import Named, StrictModel


class Create(Named):
    members: list[ExecutionCreate] = Field(min_length=2, max_length=32)

    @model_validator(mode="after")
    def unique_members(self):
        selections = [digest(member.model_dump()) for member in self.members]
        if len(set(selections)) != len(selections):
            raise ValueError("Duplicate member selections are not permitted")
        return self


class Copy(Named):
    members: list[ExecutionCreate] | None = Field(default=None, min_length=2, max_length=32)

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
