"""Frozen references and finite parent budgets; no runtime overrides."""
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator


class MemberReference(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    kind: Literal["generation"]
    plan_id: str = Field(min_length=1, max_length=128, pattern=r"^[A-Za-z0-9_-]+$")
    expected_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")


class BatchRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    name: str = Field(min_length=1, max_length=160)
    members: list[MemberReference] = Field(min_length=1, max_length=32)
    max_inflight: int | None = Field(default=None, ge=1, le=32)
    max_elapsed_seconds: int = Field(default=3600, ge=1, le=604800)
    max_dispatches: int | None = Field(default=None, ge=1, le=1024)
    max_reserved_output_bytes: int | None = Field(default=None, ge=1024, le=1024**4)

    @model_validator(mode="after")
    def distinct_members(self):
        keys = {(m.kind, m.plan_id) for m in self.members}
        if len(keys) != len(self.members):
            raise ValueError("同一冻结计划不能重复加入批次")
        if not self.name.strip():
            raise ValueError("批次名称不能为空")
        return self
