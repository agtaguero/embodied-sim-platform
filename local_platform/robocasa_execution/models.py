from pydantic import BaseModel, ConfigDict, Field


class ModelValidation(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    name: str | None = Field(default=None, min_length=1, max_length=120)
