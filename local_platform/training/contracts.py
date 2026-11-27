"""Public training fields; execution resources remain deployment-owned."""
from pydantic import BaseModel, ConfigDict, Field, field_validator

HANDLER = "cli.lerobot_train"
SCOPE = "training"


class TrainingRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    dataset_id: str = Field(pattern=r"^dataset-[a-zA-Z0-9_-]+$", max_length=128)
    export_id: str = Field(pattern=r"^export-[0-9a-f]{32}$")
    observation_keys: list[str] = Field(min_length=1, max_length=32)
    action_key: str = Field(default="action", min_length=1, max_length=128)
    steps: int = Field(default=20, ge=1, le=1000, strict=True)
    batch_size: int = Field(default=32, ge=1, le=256, strict=True)
    hidden_dim: int = Field(default=32, ge=4, le=256, strict=True)
    learning_rate: float = Field(default=0.001, gt=0, le=0.1, allow_inf_nan=False)
    seed: int = Field(default=7, ge=0, le=2**32 - 1, strict=True)

    @field_validator("observation_keys")
    @classmethod
    def observations(cls, keys):
        if len(set(keys)) != len(keys) or any(not key.startswith("observation.")
                or key.startswith("observation.images.") or len(key) > 128 for key in keys):
            raise ValueError("训练只接受明确选择的不同数值 observation 字段")
        return keys

    @field_validator("action_key")
    @classmethod
    def action(cls, value):
        if value != "action" and not value.startswith("action."):
            raise ValueError("动作必须来自导出的 action 字段")
        return value
