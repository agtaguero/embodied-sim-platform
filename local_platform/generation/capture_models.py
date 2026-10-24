"""Bounded device-neutral input contract for native demonstration capture."""
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

PROTOCOL = "local-capture-input.v1"


class CaptureRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    recipe_id: str = Field(min_length=1, max_length=160)
    device: Literal["keyboard_mouse", "gamepad", "external"] = "keyboard_mouse"
    seed: int = Field(default=42, ge=0, le=2**31 - 1)
    split: Literal["TRAIN", "DEV"] = "TRAIN"
    max_steps: int = Field(default=600, ge=1, le=1200)
    max_wall_seconds: int = Field(default=300, ge=10, le=600)
    max_bytes: int = Field(default=96 * 1024**2, ge=1024**2, le=128 * 1024**2)


class CaptureInput(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    protocol: Literal["local-capture-input.v1"] = PROTOCOL
    sequence: int = Field(ge=1, le=100000)
    deadman: bool
    # Velocity is in the documented task world frame, never a robot action.
    velocity_m_s: tuple[float, float, float]

    def bounded_velocity(self):
        import math
        if any(abs(value) > .1 for value in self.velocity_m_s) or math.sqrt(sum(value**2 for value in self.velocity_m_s)) > .15:
            raise ValueError("输入速度须每轴不超过 0.1 m/s，合速度不超过 0.15 m/s")
        return self.velocity_m_s
