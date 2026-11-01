"""Strict metadata contracts. User declarations never grant execution capability."""
from __future__ import annotations

import json
import math
from pathlib import PurePosixPath
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, JsonValue, StringConstraints, field_validator, model_validator

Kind = Literal["asset", "adaptation", "scene", "task", "instance"]
Identifier = Annotated[str, StringConstraints(pattern=r"^[A-Za-z][A-Za-z0-9_.-]{0,127}$")]
Sha256 = Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{64}$")]
Vector3 = Annotated[list[float], Field(min_length=3, max_length=3)]
Quaternion = Annotated[list[float], Field(min_length=4, max_length=4)]
JsonObject = dict[str, JsonValue]


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)

    @model_validator(mode="before")
    @classmethod
    def bounded_json(cls, value):
        def visit(item, depth=0):
            if depth > 16:
                raise ValueError("Metadata nesting exceeds 16 levels")
            if isinstance(item, float) and not math.isfinite(item):
                raise ValueError("Metadata numbers must be finite")
            if isinstance(item, dict):
                if len(item) > 1024:
                    raise ValueError("Metadata object is too large")
                for key, child in item.items():
                    if not isinstance(key, str) or len(key) > 240:
                        raise ValueError("Metadata keys must be bounded strings")
                    visit(child, depth + 1)
            elif isinstance(item, (list, tuple)):
                if len(item) > 2048:
                    raise ValueError("Metadata list is too large")
                for child in item:
                    visit(child, depth + 1)
        visit(value)
        return value


class Reference(StrictModel):
    kind: Kind
    resource_id: Identifier
    version_id: Identifier
    content_sha256: Sha256


class Source(StrictModel):
    origin: Literal["custom", "official"] = "custom"
    uri: str | None = Field(default=None, max_length=2000)
    upstream_version: str | None = Field(default=None, max_length=240)
    license: str | None = Field(default=None, max_length=500)


class FileDeclaration(StrictModel):
    path: str = Field(min_length=1, max_length=500)
    size_bytes: int = Field(ge=0, le=2**63 - 1)
    sha256: Sha256

    @field_validator("path")
    @classmethod
    def relative_path(cls, value):
        path = PurePosixPath(value)
        if (path.is_absolute() or str(path) != value or "\\" in value or ":" in value
                or any(ord(char) < 32 or ord(char) == 127 for char in value)
                or any(part in {".", ".."} or part.startswith(".") for part in path.parts)):
            raise ValueError("File paths must be normalized relative resource paths")
        return value


class FileMetadata(StrictModel):
    entrypoint: str | None = Field(default=None, max_length=500)
    files: list[FileDeclaration] = Field(default_factory=list, max_length=512)

    @model_validator(mode="after")
    def file_set(self):
        paths = [item.path for item in self.files]
        if len(paths) != len(set(paths)):
            raise ValueError("Resource file declarations must be unique")
        if self.entrypoint is not None and self.entrypoint not in paths:
            raise ValueError("Entrypoint must belong to the declared resource files")
        if paths and self.entrypoint is None:
            raise ValueError("Declared resource files require an entrypoint")
        return self


class AssetData(FileMetadata):
    asset_type: Literal["robot", "gripper", "object", "furniture", "environment", "material"]
    format: Literal["urdf", "mjcf", "glb", "primitive", "other"]
    units: Literal["m", "cm", "mm"] = "m"
    coordinate_frame: Literal["right_handed_z_up", "right_handed_y_up", "other"] = "right_handed_z_up"
    declared_properties: JsonObject = Field(default_factory=dict)


class AdaptationData(FileMetadata):
    asset: Reference
    engine: Literal["mujoco", "isaacsim", "sapien", "other"]
    engine_version: str = Field(min_length=1, max_length=120)
    method: Literal["native", "converted"] = "native"
    limitations: list[str] = Field(default_factory=list, max_length=100)

    @field_validator("asset")
    @classmethod
    def asset_reference(cls, value):
        if value.kind != "asset":
            raise ValueError("Adaptations require an asset reference")
        return value


class Pose(StrictModel):
    position: Vector3 = Field(default_factory=lambda: [0., 0., 0.])
    quaternion: Quaternion = Field(default_factory=lambda: [1., 0., 0., 0.])

    @field_validator("quaternion")
    @classmethod
    def unit_quaternion(cls, value):
        if not math.isclose(sum(number * number for number in value), 1., abs_tol=1e-6):
            raise ValueError("Quaternion must have unit length in wxyz order")
        return value


class SceneObject(Pose):
    node_id: Identifier
    asset: Reference
    adaptation: Reference | None = None
    roles: list[Identifier] = Field(default_factory=list, max_length=20)
    parameters: JsonObject = Field(default_factory=dict)

    @model_validator(mode="after")
    def reference_types(self):
        if self.asset.kind != "asset" or (self.adaptation and self.adaptation.kind != "adaptation"):
            raise ValueError("Scene nodes require asset and adaptation references")
        return self


class Camera(StrictModel):
    name: Identifier
    position: Vector3
    target: Vector3
    fov_deg: float = Field(default=50., gt=0, lt=180)

    @model_validator(mode="after")
    def direction(self):
        if sum((a - b) ** 2 for a, b in zip(self.position, self.target)) < 1e-12:
            raise ValueError("Camera position and target must differ")
        return self


class Light(StrictModel):
    name: Identifier
    position: Vector3
    color: Vector3 = Field(default_factory=lambda: [1., 1., 1.])
    intensity: float = Field(default=1., ge=0, le=100000)

    @field_validator("color")
    @classmethod
    def color_range(cls, value):
        if any(number < 0 or number > 1 for number in value):
            raise ValueError("Light colors must be in [0, 1]")
        return value


class Randomization(StrictModel):
    node_id: Identifier
    parameter: Literal["position.x", "position.y", "position.z", "yaw"]
    minimum: float
    maximum: float

    @model_validator(mode="after")
    def interval(self):
        if self.minimum > self.maximum:
            raise ValueError("Randomization interval must be ordered")
        return self


class Constraint(StrictModel):
    kind: Literal["minimum_distance", "above_support"]
    nodes: list[Identifier] = Field(min_length=2, max_length=2)
    value: float = Field(ge=0)

    @field_validator("nodes")
    @classmethod
    def distinct_nodes(cls, value):
        if len(set(value)) != 2:
            raise ValueError("Constraints require two different nodes")
        return value


class SceneData(StrictModel):
    objects: list[SceneObject] = Field(min_length=1, max_length=256)
    cameras: list[Camera] = Field(default_factory=list, max_length=32)
    lights: list[Light] = Field(default_factory=list, max_length=32)
    physics: JsonObject = Field(default_factory=dict)
    randomization: list[Randomization] = Field(default_factory=list, max_length=256)
    constraints: list[Constraint] = Field(default_factory=list, max_length=256)

    @model_validator(mode="after")
    def node_bindings(self):
        nodes = {item.node_id for item in self.objects}
        if len(nodes) != len(self.objects):
            raise ValueError("Scene node IDs must be unique")
        for values in (self.cameras, self.lights):
            if len({item.name for item in values}) != len(values):
                raise ValueError("Camera/light names must be unique")
        keys = [(item.node_id, item.parameter) for item in self.randomization]
        if len(keys) != len(set(keys)) or any(node not in nodes for node, _ in keys):
            raise ValueError("Randomization requires unique existing node parameters")
        if any(not set(item.nodes) <= nodes for item in self.constraints):
            raise ValueError("Constraints must reference existing scene nodes")
        return self


class Rule(StrictModel):
    rule: Identifier
    parameters: JsonObject = Field(default_factory=dict)


class Initialization(StrictModel):
    mode: Literal["fixed", "sampled", "saved"] = "fixed"
    parameters: JsonObject = Field(default_factory=dict)


class TaskData(StrictModel):
    scene: Reference
    instruction: str = Field(default="", max_length=4000)
    category: Identifier = "manipulation"
    template_id: Identifier
    robot_node_id: Identifier | None = None
    control_mode: Identifier
    observation_mode: Identifier
    initialization: Initialization = Field(default_factory=Initialization)
    success: Rule
    failure: Rule | None = None
    termination: Rule = Field(default_factory=lambda: Rule(rule="time_limit"))
    reward: Rule | None = None
    max_steps: int = Field(default=120, ge=1, le=200000)

    @field_validator("scene")
    @classmethod
    def scene_reference(cls, value):
        if value.kind != "scene":
            raise ValueError("Tasks require a scene reference")
        return value


class InitialState(StrictModel):
    object_poses: dict[Identifier, Pose] = Field(default_factory=dict)
    joint_positions: dict[Identifier, list[float]] = Field(default_factory=dict)

    @model_validator(mode="after")
    def populated(self):
        if not self.object_poses and not self.joint_positions:
            raise ValueError("Instances require an explicit initial state, not only a seed")
        if any(not values or len(values) > 256 for values in self.joint_positions.values()):
            raise ValueError("Joint positions must be nonempty bounded arrays")
        return self


class InstanceData(StrictModel):
    task: Reference
    seed: int = Field(ge=0, le=2**63 - 1)
    sampling_method: Literal["fixed", "seeded", "saved_state"]
    sampled_parameters: JsonObject = Field(default_factory=dict)
    initial_state: InitialState
    static_configuration: JsonObject = Field(default_factory=dict)

    @field_validator("task")
    @classmethod
    def task_reference(cls, value):
        if value.kind != "task":
            raise ValueError("Instances require a task reference")
        return value


PAYLOADS = {"asset": AssetData, "adaptation": AdaptationData, "scene": SceneData,
            "task": TaskData, "instance": InstanceData}


class ResourceContent(StrictModel):
    kind: Kind
    name: str = Field(min_length=1, max_length=200)
    description: str = Field(default="", max_length=8000)
    tags: list[str] = Field(default_factory=list, max_length=40)
    source: Source = Field(default_factory=Source)
    data: JsonObject
    derived_from: Reference | None = None

    @field_validator("name")
    @classmethod
    def nonempty_name(cls, value):
        if not value.strip():
            raise ValueError("Resource name must not be blank")
        return value.strip()

    @field_validator("tags")
    @classmethod
    def normalized_tags(cls, values):
        if any(not item.strip() or len(item.strip()) > 80 for item in values):
            raise ValueError("Tags must be nonempty strings of at most 80 characters")
        return sorted(set(item.strip() for item in values))

    @model_validator(mode="after")
    def typed_payload(self):
        self.data = PAYLOADS[self.kind].model_validate(self.data).model_dump(mode="json")
        if self.derived_from and self.derived_from.kind != self.kind:
            raise ValueError("Derived resources must retain their source resource kind")
        if len(json.dumps(self.model_dump(mode="json"), ensure_ascii=False).encode()) > 2 * 1024**2:
            raise ValueError("Resource metadata exceeds 2 MiB")
        return self


class VersionRecord(ResourceContent):
    schema_version: Literal["resource-version.v1"] = "resource-version.v1"
    resource_id: Identifier
    version_id: Identifier
    revision: int = Field(ge=1)
    content_sha256: Sha256
    created_at: str = Field(min_length=1, max_length=80)


class VersionRequest(StrictModel):
    expected_version_id: Identifier
    content: ResourceContent


class CopyRequest(StrictModel):
    version_id: Identifier | None = None
    name: str = Field(min_length=1, max_length=200)


class MetadataBundle(StrictModel):
    schema_version: Literal["resource-metadata-bundle.v1"]
    includes_files: Literal[False]
    roots: list[Reference] = Field(min_length=1, max_length=20)
    versions: list[VersionRecord] = Field(min_length=1, max_length=500)
    sha256: Sha256
