"""Bounded declarations. Execution and validation results are never public inputs."""
from __future__ import annotations

import ipaddress
import json
import re
from typing import Annotated, Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, field_validator, model_validator

from ..vla.catalog import MODELS

SCHEMA = "external-policy-model.v1"
SUPPORTED_TARGETS = ("libero-panda-osc-v1",)
SUPPORTED_ALGORITHMS = tuple(MODELS)
Sha256 = Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{64}$")]
Identifier = Annotated[str, StringConstraints(pattern=r"^[A-Za-z][A-Za-z0-9_-]{0,95}$")]
Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)


class Provenance(StrictModel):
    source: str | None = Field(default=None, min_length=1, max_length=1000)
    license: str | None = Field(default=None, min_length=1, max_length=500)


class Descriptor(StrictModel):
    schema_version: Literal["external-policy-model.v1"] = SCHEMA
    algorithm: str = Field(min_length=1, max_length=128, json_schema_extra={"enum": list(SUPPORTED_ALGORITHMS)})
    release_id: str = Field(min_length=1, max_length=128)
    weights_sha256: Sha256
    input_profile: Literal["robot-observation-v1"]
    output_profile: Literal["robot-action-v1"]
    prediction_horizon: int = Field(ge=1, le=100)
    execution_horizon: int = Field(ge=1, le=100)
    targets: list[str] = Field(min_length=1, max_length=32)
    provenance: Provenance | None = None
    weights_attestation: Literal["provider_declared"] = "provider_declared"

    @field_validator("algorithm")
    @classmethod
    def supported_algorithm(cls, value):
        if value not in SUPPORTED_ALGORITHMS:
            raise ValueError("Unsupported algorithm; choose one of: " + ", ".join(SUPPORTED_ALGORITHMS))
        return value

    @field_validator("release_id")
    @classmethod
    def nonblank(cls, value):
        if not value.strip():
            raise ValueError("release_id cannot be blank")
        return value.strip()

    @field_validator("targets")
    @classmethod
    def targets_supported(cls, values):
        if len(set(values)) != len(values):
            raise ValueError("Targets cannot repeat")
        if any(not re.fullmatch(r"[A-Za-z0-9_.-]{1,128}", value) for value in values):
            raise ValueError("Targets must be bounded physical target identifiers")
        return values

    @model_validator(mode="after")
    def horizons(self):
        if self.execution_horizon > self.prediction_horizon:
            raise ValueError("execution_horizon cannot exceed prediction_horizon")
        return self


class FamilyCreate(StrictModel):
    name: Name
    description: str = Field(default="", max_length=4000)


class FamilyUpdate(StrictModel):
    expected_revision: int = Field(ge=1, le=2**31-1)
    name: Name | None = None
    description: str | None = Field(default=None, max_length=4000)
    archived: bool | None = None

    @model_validator(mode="after")
    def change_required(self):
        if all(value is None for value in (self.name, self.description, self.archived)):
            raise ValueError("Provide at least one family change")
        return self


class VersionCreate(StrictModel):
    name: Name
    descriptor: Descriptor
    expected_revision: int = Field(ge=1, le=2**31-1)


class DeploymentCreate(StrictModel):
    endpoint_url: str = Field(min_length=1, max_length=2048)
    auth_env_var: str | None = Field(default=None, pattern=r"^[A-Z_][A-Z0-9_]{0,127}$")
    expected_revision: int = Field(ge=0, le=2**31-1)

    @field_validator("endpoint_url")
    @classmethod
    def loopback_http(cls, value):
        try:
            url = urlsplit(value)
            host = url.hostname
            loopback = host == "localhost" or (host is not None and ipaddress.ip_address(host).is_loopback)
            valid = (url.scheme == "http" and loopback and url.port is not None and url.port > 0
                     and not url.username and not url.password and not url.query and not url.fragment
                     and not any(char.isspace() or ord(char) < 32 for char in value)
                     and "\\" not in value and "%" not in (host or ""))
        except ValueError:
            valid = False
        if not valid:
            raise ValueError("Endpoint must be loopback HTTP with an explicit port, without credentials, query or fragment")
        return value.rstrip("/")


class ValidationRequest(StrictModel):
    deployment_id: Identifier


class ValidationResult(StrictModel):
    consumer_runtime_identity: Sha256
    passed: bool
    checks: dict[str, bool] = Field(min_length=1, max_length=64)
    error: str | None = Field(default=None, max_length=2000)

    @field_validator("checks")
    @classmethod
    def bounded_checks(cls, value):
        if any(not key or len(key) > 120 for key in value):
            raise ValueError("Check names must contain 1 to 120 characters")
        if len(json.dumps(value).encode()) > 16384:
            raise ValueError("Validation checks exceed 16 KiB")
        return value

    @model_validator(mode="after")
    def no_false_success(self):
        if self.passed and (not all(self.checks.values()) or self.error is not None):
            raise ValueError("Passing validation requires passing checks and no error")
        return self
