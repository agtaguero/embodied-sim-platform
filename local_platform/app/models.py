"""Client-writable application settings."""
from __future__ import annotations

from pydantic import BaseModel, ConfigDict


class RuntimeSetting(BaseModel):
    model_config = ConfigDict(extra="forbid")
    python: str = ""
    source_path: str = ""


class SettingsUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    runtimes: dict[str, RuntimeSetting]
