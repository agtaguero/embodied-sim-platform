"""Complete byte bindings for RoboTwin generation, separate from evaluation.

Archive revision markers cannot identify installed URDFs, object meshes or
textures. Every identity call reads current bytes; no stat-keyed cache grants
admission. Runtime guards additionally retain file and directory observations
so a write followed by restoration during a candidate is still rejected.
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import shlex
import stat
import xml.etree.ElementTree as ET

import yaml

from .source_replay_assets import _references as mesh_references, TEXT_BUDGET

FIELD = "robotwin_generation_assets"
SCHEMA = "robotwin-generation-assets.v1"
ROBOT = "assets/embodiments/aloha-agilex"
TEXT_LIMIT = 4 * 1024**2


def _digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":"),
                                    allow_nan=False).encode()).hexdigest()


def _stamp(value):
    return (value.st_dev, value.st_ino, value.st_mode, value.st_size,
            value.st_mtime_ns, value.st_ctime_ns)


def _root(source_path, variant, robot_id):
    if variant not in {"clean", "randomized"} or robot_id != "aloha-agilex":
        raise ValueError("Unsupported RoboTwin generation asset binding")
    source = Path(source_path).absolute()
    if source.resolve(strict=True) != source or not source.is_dir():
        raise ValueError("RoboTwin generation source must be a canonical directory")
    return source


def _snapshot(source, variant):
    required = [ROBOT, "assets/objects"]
    if variant == "randomized":
        required.append("assets/background_texture")
    # Observe the parent of optional roots too: create/use/remove of a previously
    # absent texture tree must not disappear between candidate boundaries.
    result = {"assets": _stamp((source / "assets").lstat())}
    for name in [*required, "assets/textures"]:
        directory = source / name
        if name not in required and not directory.exists() and not directory.is_symlink():
            result[name] = None
            continue
        if directory.resolve(strict=True) != directory or not directory.is_dir():
            raise ValueError("Missing or linked RoboTwin asset tree: " + name)
        result[name] = _stamp(directory.lstat())
        files = 0
        for path in sorted(directory.rglob("*")):
            info = path.lstat()
            if not (stat.S_ISDIR(info.st_mode) or stat.S_ISREG(info.st_mode)):
                raise ValueError("RoboTwin assets must be regular files/directories: " + str(path))
            result[path.relative_to(source).as_posix()] = _stamp(info)
            files += stat.S_ISREG(info.st_mode)
        if not files:
            raise ValueError("Empty RoboTwin asset tree: " + name)
    return result


def _hash_file(path, expected):
    checksum = hashlib.sha256()
    with path.open("rb") as stream:
        if _stamp(os.fstat(stream.fileno())) != expected:
            raise ValueError("RoboTwin asset changed before reading")
        for block in iter(lambda: stream.read(1024**2), b""):
            checksum.update(block)
        if _stamp(os.fstat(stream.fileno())) != expected:
            raise ValueError("RoboTwin asset changed during reading")
    if _stamp(path.lstat()) != expected:
        raise ValueError("RoboTwin asset replaced during reading")
    return checksum.hexdigest()


class _UniqueLoader(yaml.SafeLoader):
    pass


def _mapping(loader, node):
    result = {}
    for key_node, value_node in node.value:
        key = loader.construct_object(key_node)
        if not isinstance(key, str) or key in result:
            raise ValueError("RoboTwin configuration requires unique string keys")
        result[key] = loader.construct_object(value_node)
    return result


_UniqueLoader.add_constructor(yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG, _mapping)


def _text(path):
    with path.open("rb") as stream:
        value = stream.read(TEXT_LIMIT + 1)
    if len(value) > TEXT_LIMIT:
        raise ValueError("RoboTwin asset metadata exceeds parsing budget")
    return value


def _yaml(path):
    try:
        value = yaml.load(_text(path), Loader=_UniqueLoader)
    except (yaml.YAMLError, UnicodeError) as exc:
        raise ValueError("Invalid RoboTwin asset configuration") from exc
    if not isinstance(value, dict):
        raise ValueError("RoboTwin asset configuration must be a mapping")
    return value


def _bound_file(value, parent, source, snapshot, *, required=True):
    if (not isinstance(value, str) or not value or len(value) > TEXT_BUDGET or
            any(character in value for character in (":", "%", "\\", "?", "#"))):
        raise ValueError("Unsupported RoboTwin asset resource URI")
    path = (parent / value).resolve()
    if not path.is_relative_to(source):
        raise ValueError("RoboTwin asset reference escapes the frozen trees")
    name = path.relative_to(source).as_posix()
    trees = [tree for tree in (ROBOT, "assets/objects", "assets/background_texture", "assets/textures")
             if tree in snapshot]
    if not any(name.startswith(tree + "/") for tree in trees):
        raise ValueError("RoboTwin asset reference escapes the frozen trees")
    record = snapshot.get(name)
    if record is None and not required and not path.exists() and not path.is_symlink():
        return path  # Missing packaged-model edges are bound as absence below.
    if record is None or not stat.S_ISREG(record[2]):
        raise ValueError("RoboTwin asset reference is outside the frozen files")
    return path


class _ColladaResources:
    """Discard geometry character data while retaining image initializers."""
    def __init__(self):
        self.stack, self.edges = [], []
        self.initializer = None

    def start(self, tag, attributes):
        tag = tag.rsplit("}", 1)[-1]
        if tag == "init_from" and self.stack[-1:] == ["image"]:
            self.initializer = {"depth": len(self.stack), "text": [], "ref": [], "children": False,
                                "ref_seen": False, "size": 0}
        elif self.initializer is not None:
            self.initializer["children"] = True
        self.stack.append(tag)

    def data(self, value):
        current = self.initializer
        if current is None:
            return
        current["size"] += len(value)
        if current["size"] > TEXT_BUDGET:
            raise ValueError("RoboTwin Collada image URI exceeds parsing budget")
        if len(self.stack) == current["depth"] + 1:
            current["text"].append(value)
        elif self.stack[-1] == "ref" and not current["ref_seen"]:
            current["ref"].append(value)

    def end(self, tag):
        current = self.initializer
        if current is not None:
            if self.stack[-1] == "ref":
                current["ref_seen"] = True
            if len(self.stack) == current["depth"] + 1:
                self.edges.append("".join(current["ref"] if current["children"] else current["text"]))
                if len(self.edges) > 100000:
                    raise ValueError("RoboTwin Collada resource graph exceeds parsing budget")
                self.initializer = None
        self.stack.pop()

    def close(self):
        return self.edges


def _mesh_edges(path):
    if path.suffix.lower() == ".dae":
        parser = ET.XMLParser(target=_ColladaResources())
        try:
            with path.open("rb") as stream:
                for block in iter(lambda: stream.read(1024**2), b""):
                    parser.feed(block)
            for value in parser.close():
                yield value, False
        except ET.ParseError as exc:
            raise ValueError("Invalid RoboTwin Collada metadata") from exc
        return
    if path.suffix.lower() != ".obj":
        try:
            yield from mesh_references(path)
        except (ET.ParseError, UnicodeError, json.JSONDecodeError, AttributeError, TypeError) as exc:
            raise ValueError("Invalid RoboTwin mesh/material metadata") from exc
        return
    if path.stat().st_size > TEXT_BUDGET:
        raise ValueError("RoboTwin mesh metadata exceeds parsing budget")
    # Vertex/face rows contain no resource edges. Avoid shell-tokenizing millions
    # of numeric rows while retaining complete byte hashing in _read.
    with path.open(encoding="utf-8") as stream:
        for line in stream:
            keyword = line.lstrip().split(None, 1)[:1]
            if keyword and keyword[0].lower() == "mtllib":
                for value in shlex.split(line, comments=True)[1:]:
                    yield value, False


def _references(source, snapshot):
    robot = source / ROBOT
    config = _yaml(robot / "config.yml")
    urdfs = {_bound_file(config.get("urdf_path"), robot, source, snapshot): True}
    _bound_file(config.get("srdf_path"), robot, source, snapshot)
    for arm in ("left", "right"):
        config = _yaml(robot / f"curobo_{arm}.yml")
        try:
            kinematics = config["robot_cfg"]["kinematics"]
            if kinematics.get("use_usd_kinematics", False) is not False or kinematics.get("asset_root_path") is not None:
                raise ValueError("Unsupported RoboTwin external kinematics assets")
            urdfs[_bound_file(kinematics["urdf_path"], robot, source, snapshot)] = True
            spheres = kinematics["collision_spheres"]
            if isinstance(spheres, str):
                _bound_file(spheres, robot, source, snapshot)
            elif not isinstance(spheres, dict):
                raise ValueError("Unsupported RoboTwin collision sphere configuration")
        except (KeyError, TypeError, AttributeError) as exc:
            raise ValueError("Invalid RoboTwin kinematics configuration") from exc
    pending = []
    for name, record in snapshot.items():
        if record is None or not stat.S_ISREG(record[2]) or not name.startswith("assets/objects/"):
            continue
        path = source / name
        if path.suffix.lower() == ".urdf":
            urdfs.setdefault(path, False)
        elif path.suffix.lower() in {".obj", ".mtl", ".dae", ".gltf", ".glb"}:
            pending.append((path, False, name))
    for path, required in urdfs.items():
        try:
            model = ET.fromstring(_text(path))
        except ET.ParseError as exc:
            raise ValueError("Invalid RoboTwin asset URDF") from exc
        for node in model.iter():
            if node.tag in {"mesh", "texture"} and node.get("filename"):
                target = _bound_file(node.get("filename"), path.parent, source, snapshot, required=required)
                pending.append((target, required, path.relative_to(source).as_posix()))
    visited, missing = set(), set()
    while pending:
        path, required, origin = pending.pop()
        name = path.relative_to(source).as_posix()
        if name not in snapshot:
            missing.add((origin, name))
            continue
        if (path, required) in visited:
            continue
        visited.add((path, required))
        if len(visited) > 100000:
            raise ValueError("RoboTwin asset reference graph exceeds parsing budget")
        for value, inline_allowed in _mesh_edges(path):
            if isinstance(value, str):
                value = value.strip()
            if inline_allowed and isinstance(value, str) and value.startswith("data:"):
                continue
            target = _bound_file(value, path.parent, source, snapshot, required=required)
            pending.append((target, required, name))
    # The official archive also contains unused models with missing local
    # mesh/material files. Preserve and fingerprint that absence; do not repair
    # assets or claim those models can execute. Installing a missing file changes
    # the complete inventory/content digest and invalidates prior admission.
    return sorted(missing)


def _read(source_path, variant, robot_id):
    source = _root(source_path, variant, robot_id)
    before = _snapshot(source, variant)
    files = {}
    for name, info in before.items():
        if info is not None and stat.S_ISREG(info[2]):
            files[name] = {"bytes": info[3], "sha256": _hash_file(source / name, info)}
    missing = _references(source, before)
    if _root(source_path, variant, robot_id) != source or _snapshot(source, variant) != before:
        raise ValueError("RoboTwin assets changed during identity verification")
    identity = {"schema_version": SCHEMA, "source_path": str(source), "variant": variant,
                "robot_id": robot_id, "file_count": len(files),
                "size_bytes": sum(row["bytes"] for row in files.values()),
                "files_sha256": _digest(files),
                "missing_packaged_references": len(missing),
                "missing_references_sha256": _digest(missing),
                "optional_textures_present": before["assets/textures"] is not None}
    return identity, before


def asset_identity(source_path, variant, robot_id="aloha-agilex"):
    return _read(source_path, variant, robot_id)[0]


def guarded_generate(spec, output_dir, emit, delegate):
    """Reject changed assets before simulation and at every candidate boundary."""
    execution, recipe = spec["execution"], spec["recipe"]
    variant, robot = recipe["robotwin_task_config"], recipe["robot_id"]
    if not isinstance(execution.get(FIELD), dict):
        raise ValueError("RoboTwin assets differ from frozen execution: missing binding")
    binding, snapshot = _read(execution["source_path"], variant, robot)
    if binding != execution.get(FIELD):
        raise ValueError("RoboTwin assets differ from frozen execution")
    source = Path(binding["source_path"])
    failure = None
    checks = {"before_candidate": 0, "after_candidate": 0, "after_delegate": 0}

    def check(stage):
        nonlocal failure
        if failure is not None:
            raise failure
        try:
            if (_root(execution["source_path"], variant, robot) != source or
                    _snapshot(source, variant) != snapshot):
                raise ValueError("RoboTwin assets changed during generation")
        except Exception as exc:
            failure = exc
            raise
        checks[stage] += 1

    def guarded_emit(event, **payload):
        if event == "progress":
            check("before_candidate")
        elif event == "candidate":
            check("after_candidate")
        return emit(event, **payload)

    result = delegate(spec, output_dir, guarded_emit)
    check("after_delegate")
    if (not isinstance(result, dict) or not isinstance(result.get("candidates"), list) or
            checks["before_candidate"] != len(result["candidates"]) or
            checks["after_candidate"] != len(result["candidates"])):
        raise ValueError("RoboTwin delegate omitted guarded candidate boundaries")
    return {**result, "robotwin_asset_verification": {"binding": binding, "checks": checks}}
