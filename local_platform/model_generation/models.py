"""Bounded model collection plans; no caller paths or policy overrides."""
from typing import Literal
from pydantic import Field, model_validator
from ..resource_evaluation.models import ResourceEvaluationRequest


class ModelGenerationRequest(ResourceEvaluationRequest):
    name: str = Field(default='模型采集', min_length=1, max_length=120)
    split: Literal['TRAIN', 'DEV', 'TEST'] = 'TRAIN'
    target_episodes: int = Field(default=1, ge=1, le=100)
    max_candidates: int = Field(default=1, ge=1, le=100)
    max_total_seconds: int = Field(default=1800, ge=10, le=86400)
    max_storage_bytes: int = Field(default=2*1024**3, ge=2*1024**2, le=64*1024**3)
    max_attempt_bytes: int = Field(default=512*1024**2, ge=1024**2, le=16*1024**3)
    minimum_free_bytes: int = Field(default=1024**3, ge=0, le=1024**4)

    @model_validator(mode='after')
    def budgets(self):
        if self.max_candidates < self.target_episodes:
            raise ValueError('候选预算不能少于目标回合数')
        if self.max_storage_bytes < 2*self.max_attempt_bytes:
            raise ValueError('存储预算至少容纳一次采集与独立发布副本')
        if self.policy_seed + self.max_candidates - 1 > 2**31-1:
            raise ValueError('候选策略种子序列超过上限')
        return self
