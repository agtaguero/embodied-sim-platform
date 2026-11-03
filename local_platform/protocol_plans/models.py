"""Bounded requests: clients select metadata and cannot supply execution results."""
from __future__ import annotations

from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

Identifier = Annotated[str, Field(min_length=1, max_length=240)]


class StrictModel(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")


class Selection(StrictModel):
    protocol_id: Identifier
    expected_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    configuration_ids: list[Identifier] | None = Field(default=None, min_length=1, max_length=1000)
    overrides: dict[str, Any] = Field(default_factory=dict)


class Named(StrictModel):
    name: str = Field(min_length=1, max_length=100)

    @field_validator("name")
    @classmethod
    def nonblank(cls, value):
        if not value.strip():
            raise ValueError("Name cannot be blank")
        return value.strip()


class SourceReference(StrictModel):
    kind: Literal["plan", "task_set"]
    id: Identifier
    plan_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")


class Create(Named):
    selection: Selection
    source: SourceReference | None = None


class Archive(StrictModel):
    archived: bool = True
