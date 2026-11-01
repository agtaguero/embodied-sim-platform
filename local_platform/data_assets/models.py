"""Strict registration inputs; computed identity and check results are not inputs."""
from __future__ import annotations

import json
from pathlib import PurePosixPath
from typing import Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

Split = Literal["TRAIN", "DEV", "TEST"]
Purpose = Literal["PRETRAIN", "FINETUNE", "VALIDATION", "EVALUATION", "OTHER"]


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True)


class FileClaim(Input):
    path: str = Field(min_length=1, max_length=240)
    sha256: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$")
    size_bytes: int | None = Field(default=None, ge=0, le=2**63 - 1)
    format: str = Field(default="unknown", min_length=1, max_length=80)

    @field_validator("path")
    @classmethod
    def relative_name(cls, value):
        path = PurePosixPath(value)
        if (path.is_absolute() or "\\" in value or str(path) != value
                or any(part in {"", ".", ".."} for part in value.split("/"))
                or any(ord(char) < 32 for char in value)):
            raise ValueError("File names must be canonical relative POSIX paths")
        return value


class CustomSource(Input):
    publisher: str = Field(default="", max_length=200)
    source_url: str | None = Field(default=None, max_length=2000)
    release_revision: str | None = Field(default=None, min_length=1, max_length=200)
    claimed_official: bool = False
    benchmark_id: str | None = Field(default=None, min_length=1, max_length=100)
    task_ids: list[str] = Field(default_factory=list, max_length=1000)
    robot_ids: list[str] = Field(default_factory=list, max_length=100)
    control_modes: list[str] = Field(default_factory=list, max_length=100)
    declared_purposes: list[Purpose] = Field(default_factory=list, max_length=5)
    declared_split: Split | None = None
    files: list[FileClaim] = Field(default_factory=list, max_length=1000)

    @field_validator("source_url")
    @classmethod
    def public_url(cls, value):
        if value is None:
            return value
        try:
            parsed = urlsplit(value)
            valid = (parsed.scheme in {"http", "https"} and bool(parsed.hostname)
                     and not parsed.username and not parsed.password and not parsed.fragment
                     and not parsed.query and parsed.port != 0)
        except ValueError:
            valid = False
        if not valid or any(char.isspace() for char in value):
            raise ValueError("Source URL must be HTTP(S), without credentials, query or fragment")
        return value

    @field_validator("task_ids", "robot_ids", "control_modes")
    @classmethod
    def identifiers(cls, values):
        if any(not value.strip() or len(value) > 240 for value in values):
            raise ValueError("Source identities must be nonempty strings of at most 240 characters")
        if len(set(values)) != len(values):
            raise ValueError("Source identities cannot repeat")
        return values

    @model_validator(mode="after")
    def unique_files(self):
        if len({entry.path for entry in self.files}) != len(self.files):
            raise ValueError("File names cannot repeat")
        return self


class RegisterAsset(Input):
    name: str = Field(min_length=1, max_length=200)
    description: str = Field(default="", max_length=4000)
    official_source_id: str | None = Field(default=None, min_length=1, max_length=160)
    custom_source: CustomSource | None = None
    purposes: list[Purpose] = Field(default_factory=list, max_length=5)
    split: Split | None = None

    @model_validator(mode="after")
    def one_source(self):
        if (self.official_source_id is None) == (self.custom_source is None):
            raise ValueError("Choose exactly one official_source_id or custom_source")
        return self


class DeriveVersion(Input):
    parent_version_ids: list[str] = Field(min_length=1, max_length=100)
    process_kind: Literal["CONVERSION", "REPLAY", "AUGMENTATION", "COMPOSITION"]
    method_id: str = Field(default="", max_length=200)
    parameters: dict = Field(default_factory=dict)
    purposes: list[Purpose] = Field(default_factory=list, max_length=5)
    split: Split | None = None

    @field_validator("parent_version_ids")
    @classmethod
    def unique_parents(cls, values):
        if any(not value or len(value) > 100 for value in values) or len(values) != len(set(values)):
            raise ValueError("Parents must be distinct version identifiers")
        return values

    @field_validator("parameters")
    @classmethod
    def bounded_parameters(cls, value):
        try:
            payload = json.dumps(value, allow_nan=False, ensure_ascii=False)
        except (ValueError, TypeError, RecursionError) as exc:
            raise ValueError("Parameters must be finite JSON") from exc
        if len(payload.encode()) > 65536:
            raise ValueError("Parameters exceed 64 KiB")
        return value


class Reference(Input):
    owner_kind: Literal["GENERATION_PLAN", "EVALUATION_PLAN", "EXPORT", "EXTERNAL_CONSUMER"]
    owner_id: str = Field(min_length=1, max_length=200)


class ArchiveVersion(Input):
    archived: bool


class PublishedDataset(Input):
    dataset_id: str = Field(min_length=1, max_length=128, pattern=r"^[A-Za-z0-9][A-Za-z0-9_.-]*$")
    manifest_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    name: str | None = Field(default=None, min_length=1, max_length=200)


class CompositionSelection(Input):
    version_id: str = Field(min_length=1, max_length=100, pattern=r'^[A-Za-z0-9_.-]+$')
    episode_ids: list[str] = Field(default_factory=list, max_length=256)

    @field_validator('episode_ids')
    @classmethod
    def episode_names(cls, values):
        import re
        if any(not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,127}', item) for item in values):
            raise ValueError('Invalid episode identifier')
        return values


class CompositionPreview(Input):
    name: str = Field(min_length=1, max_length=200)
    selections: list[CompositionSelection] = Field(min_length=1, max_length=32)


class CompositionPublish(CompositionPreview):
    preview_sha256: str = Field(pattern=r'^[a-f0-9]{64}$')


class OfficialAcquisition(Input):
    version_id: str = Field(min_length=1, max_length=100, pattern=r'^[A-Za-z0-9_.-]+$')
    max_network_bytes: int = Field(default=0, ge=0, le=32*1024**3)
    max_storage_bytes: int = Field(default=8*1024**3, ge=1024**2, le=64*1024**3)
    max_expanded_bytes: int = Field(default=4*1024**3, ge=1024, le=32*1024**3)
    minimum_free_bytes: int = Field(default=1024**3, ge=0, le=1024**4)
    max_seconds: int = Field(default=600, ge=1, le=14400)
    max_requests: int = Field(default=512, ge=1, le=4096)
