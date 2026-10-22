"""Internal per-environment interface; no transport/database/framework imports.
Worker owns batching, authorization, ordering, budgets and protocol aggregation.
Native adapters alone own native env.step. This module can be ported to Python 3.8.
"""
from dataclasses import dataclass
from typing import Any, Dict, List, Mapping, Optional, Protocol, Sequence
@dataclass(frozen=True)
class ResolvedCase:
    case_id: str
    repeat_id: int
    environment_seed: int
    initial_state_path: Optional[str]  # trusted, verified LOCAL path, never user URL
    initial_state_index: Optional[int]
    instruction: str
    parameters: Mapping[str, Any]  # validated by registered case-specific schema
@dataclass(frozen=True)
class Frame:
    observations: Mapping[str, Any]  # registered ndarray types/shapes only
    instruction_id: str
    instruction_text: str
    locale: str
    context_version: str
@dataclass(frozen=True)
class NativeTransition:
    frame: Frame
    reward: float
    native_done: bool
    success_now: Optional[bool]
    task_failure: bool
    metrics: Mapping[str, float]  # bounded registered keys, not policy-visible info
class TaskRuntime(Protocol):
    def reset(self, case: ResolvedCase) -> Frame: ...
    def step(self, environment_action: Any) -> NativeTransition: ...
    def close(self) -> None: ...
class BenchmarkAdapter(Protocol):
    def discover(self, verified_source_root: str) -> Sequence[Mapping[str, Any]]: ...
    def create(self, resolved_binding: Mapping[str, Any]) -> TaskRuntime: ...
# Only the independent policy runtime implements/imports these interfaces.
# Engine workers depend on the PolicyInference gRPC client, never on an adapter implementation.
class PolicyAdapter(Protocol):
    def load(self, verified_local_artifacts: Mapping[str,str], configuration: Mapping[str,Any]) -> None: ...
    def reset(self, env_ids: Sequence[str]) -> None: ...
    def predict(self, policy_inputs: Mapping[str,Any]) -> Any: ... # [N,H,Da], model-space
    def close(self) -> None: ...
# Stateful history, preprocessing, inverse-normalization and chunk scheduling all
# live in the policy service; training reuses the same implementation on its own platform.
class PolicyIO(Protocol):
    def reset_history(self, env_ids: Sequence[str], first_frames: Sequence[Frame]) -> None: ...
    def prepare_inputs(self, frames: Sequence[Frame]) -> Mapping[str,Any]: ...
    def consume_chunk(self, predictions: Any) -> None: ...
    def next_environment_actions(self) -> Any: ... # [N,Da], denormalize exactly once
class Generator(Protocol):
    def initialize(self, verified_recipe: Mapping[str,Any], source_paths: Sequence[str]) -> None: ...
    def propose(self, candidate_id: str, seed: int) -> ResolvedCase: ...
    def next_action(self, frame: Frame, privileged_state: Mapping[str,Any]) -> Any: ...
    def on_transition(self, transition: NativeTransition) -> None: ...
    def finish_candidate(self) -> Mapping[str,Any]: ... # registered quality result schema
class Recorder(Protocol):
    def begin(self, metadata: Mapping[str,Any], initial_frame: Frame) -> None: ...
    def append(self, requested_action: Any, transition: NativeTransition, terminated: bool, truncated: bool) -> None: ...
    def finalize(self) -> str: ... # local immutable episode-shard ZIP; verified before upload

# 0.5 portable path. These are implementation contracts, not native simulator implementations.
@dataclass(frozen=True)
class SemanticState:
    """SI, right-handed world Z-up; poses use position xyz + quaternion wxyz.
    Values must match the registered semantic_state_schema_id. This privileged
    state must NOT be forwarded wholesale to external policies or training RPC.
    """
    schema_id: str
    control_step: int
    simulation_time_ns: int
    values: Mapping[str, Any]

@dataclass(frozen=True)
class SemanticGoal:
    """Goal is held for one control period, recomputed using current feedback.
    JOINT_POSITION: named joints (rad/m); EE_POSE: xyz metres, quaternion wxyz,
    reference_frame; GRIPPER_WIDTH: metres. Payload is validated by goal schema.
    """
    schema_id: str
    kind: str
    target_role: str
    reference_frame: str
    payload: Mapping[str, Any]

class BackendAdapter(Protocol):
    def initialize(self, verified_binding: Mapping[str, Any]) -> None: ...
    def apply_initial_state(self, canonical_case: Mapping[str, Any]) -> None: ...
    def read_semantic_state(self) -> SemanticState: ...
    def read_frame(self) -> Frame: ...
    def apply_environment_command(self, command: Any) -> None: ...
    def advance_control_period(self) -> None: ...  # ONLY owner of physics advancement
    def close(self) -> None: ...

class GoalController(Protocol):
    def reset(self) -> None: ...
    def to_environment_command(self, goal: SemanticGoal, state: SemanticState) -> Any: ...
    # Pure mapping/planning; no physics advancement. Runtime.step advances once.

class PortableTaskLogic(Protocol):
    def initialize(self, state: SemanticState) -> None: ...
    def evaluate(self, previous: SemanticState, action: Any, current: SemanticState) -> Mapping[str, Any]: ...
    # registered reward/success/failure; hold time measured in simulation time once

class SemanticGenerator(Protocol):
    def initialize(self, verified_recipe: Mapping[str,Any], source_paths: Sequence[str]) -> None: ...
    def propose(self, candidate_id: str, seed: int) -> ResolvedCase: ...
    def next_goal(self, frame: Frame, state: SemanticState) -> SemanticGoal: ...
    def on_transition(self, transition: NativeTransition) -> None: ...
    def finish_candidate(self) -> Mapping[str,Any]: ...

class PortableTaskRuntime(TaskRuntime, Protocol):
    def read_semantic_state(self) -> SemanticState: ...
    def realized_initialization(self) -> Mapping[str,Any]: ...
    # Training still calls step(environment_action), NOT Generator or PolicyAdapter.
