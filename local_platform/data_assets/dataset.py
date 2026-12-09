"""Versioned, bounded episode storage and a NumPy-only training reader.

Commands describe what was submitted to a controller. ``state__`` arrays are
measured/privileged state and are never silently made policy observations.
"""
from __future__ import annotations

import hashlib
import json
import math
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import uuid
import zipfile

import numpy as np

from local_platform.native.content import canonical, digest, file_digest, safe_path

EPISODE_SCHEMA = "local-generation-episode.v1"
DATASET_SCHEMA = "local-generation-dataset.v1"
MAX_BYTES = 512 * 1024 * 1024
MAX_JSON = 4 * 1024 * 1024
MAX_ENTRIES = 4096
_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$")


def atomic_json(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = canonical(value)
    temporary = path.with_name(path.name + "." + uuid.uuid4().hex + ".tmp")
    try:
        with temporary.open("xb") as stream:
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def read_json(path, max_bytes=MAX_JSON):
    path = Path(path)
    if not path.is_file() or path.stat().st_size > max_bytes:
        raise ValueError("Missing or oversized JSON artifact")
    value = json.loads(path.read_bytes())
    canonical(value)  # Reject NaN and infinity accepted by Python's JSON decoder.
    return value


def _archive_entries(archive, max_bytes, *, npz=False):
    entries = archive.infolist()
    if not entries or len(entries) > MAX_ENTRIES:
        raise ValueError("Archive entry count exceeds its limit")
    names, total = set(), 0
    for entry in entries:
        name = PurePosixPath(entry.filename)
        if (entry.filename in names or entry.is_dir() or name.is_absolute() or "\\" in entry.filename
                or any(p in {"", ".", ".."} for p in entry.filename.split("/")) or (entry.external_attr >> 16) & 0o170000 == 0o120000
                or entry.flag_bits & 1):
            raise ValueError("Unsafe or duplicate archive member")
        if npz and (len(name.parts) != 1 or not entry.filename.endswith(".npy")):
            raise ValueError("NPZ must contain only named NPY arrays")
        names.add(entry.filename)
        total += entry.file_size
        if total > max_bytes or entry.file_size > max_bytes:
            raise ValueError("Archive uncompressed byte budget exceeded")
    return entries


def load_arrays(path, max_bytes=MAX_BYTES):
    path = Path(path)
    if not path.is_file() or path.stat().st_size > max_bytes:
        raise ValueError("Missing or oversized episode array file")
    with zipfile.ZipFile(path) as archive:
        entries = _archive_entries(archive, max_bytes, npz=True)
        for entry in entries:
            with archive.open(entry) as stream:
                version = np.lib.format.read_magic(stream)
                if version == (1, 0):
                    shape, _, dtype = np.lib.format.read_array_header_1_0(stream)
                elif version == (2, 0):
                    shape, _, dtype = np.lib.format.read_array_header_2_0(stream)
                else:
                    raise ValueError("Unsupported NPY version")
                if dtype.hasobject or dtype.kind not in "buif" or not shape or len(shape) > 6:
                    raise ValueError("Only bounded numeric non-object episode arrays are allowed")
                expected = math.prod(shape) * dtype.itemsize
                if any(type(n) is not int or n <= 0 for n in shape) or expected > max_bytes:
                    raise ValueError("Array shape exceeds its byte budget")
                if stream.tell() + expected != entry.file_size:
                    raise ValueError("NPY shape and stored bytes differ")
    with np.load(path, allow_pickle=False) as data:
        return {name: data[name] for name in data.files}


ROBOTWIN_PLAN = "episode__robotwin_joint_path"


def validate_arrays(arrays, max_bytes=MAX_BYTES, *, profile=None):
    if not isinstance(arrays, dict) or not 5 <= len(arrays) <= 256:
        raise ValueError("Episode requires a bounded named array mapping")
    required = {"rewards", "terminated", "truncated", "sim_time_ns"}
    if not required <= arrays.keys() or not any(k.startswith("obs__") for k in arrays) or not any(k.startswith("command__") for k in arrays):
        raise ValueError("Episode requires observations, commands, rewards, flags and simulation time")
    rewards = np.asarray(arrays["rewards"])
    if rewards.ndim != 1 or not 1 <= len(rewards) <= 200000:
        raise ValueError("Episode transition count must be 1..200000")
    steps, total = len(rewards), 0
    result = {}
    official_capture = isinstance(profile, dict) and profile.get("timing_mode") == "robotwin_official_capture"
    # The original solver captured Gym flags throughout the complete trajectory.
    solver_signals = (isinstance(profile, dict) and profile.get("benchmark_id") == "maniskill"
                      and profile.get("end_condition") == "complete official solver trajectory with final native success"
                      and "success" in arrays)
    allowed = required | {"success"} if solver_signals else required
    for key, raw in arrays.items():
        plan = official_capture and key == ROBOTWIN_PLAN
        if not isinstance(key, str) or not _NAME.fullmatch(key) or (not plan and key not in allowed and not key.startswith(("obs__", "state__", "command__"))):
            raise ValueError("Unknown episode array name")
        value = np.asarray(raw)
        if value.dtype.hasobject or value.dtype.kind not in "buif" or not 1 <= value.ndim <= 6 or any(n <= 0 for n in value.shape):
            raise ValueError("Episode arrays must be finite numeric arrays without pickle")
        if value.dtype.kind == "f" and not np.isfinite(value).all():
            raise ValueError("Episode contains non-finite values")
        expected = steps + 1 if key.startswith(("obs__", "state__")) or key == "sim_time_ns" else steps
        if plan and (value.dtype != np.uint8 or value.ndim != 1):
            raise ValueError("RoboTwin joint path must contain the original file bytes")
        if not plan and len(value) != expected:
            raise ValueError("Episode violates T+1/T alignment: " + key)
        if key == "success" and (value.shape != (steps,) or value.dtype != np.dtype(bool)):
            raise ValueError("ManiSkill success must be one boolean per transition")
        total += value.nbytes
        if total > max_bytes:
            raise ValueError("Episode uncompressed byte budget exceeded")
        result[key] = np.ascontiguousarray(value)
    for key in ("terminated", "truncated"):
        value = result[key]
        if value.shape != (steps,) or value.dtype != np.dtype(bool) or (not solver_signals and value[:-1].any()):
            raise ValueError("Terminal flags must be boolean and only mark the final transition")
    times = result["sim_time_ns"]
    # Official RoboTwin can capture the two sides of a primitive boundary at the same instant.
    if times.dtype != np.dtype("int64") or times.shape != (steps + 1,) or times[0] != 0:
        raise ValueError("Simulation time must be int64 with T+1 entries and start at zero")
    backwards = times[1:] < times[:-1] if official_capture else times[1:] <= times[:-1]
    if backwards.any():
        raise ValueError("Simulation time must be int64, start at zero and increase strictly")
    return result, steps, total


def validate_metadata(metadata):
    if not isinstance(metadata, dict) or not isinstance(metadata.get("task_id"), str) or not metadata["task_id"]:
        raise ValueError("Episode requires a task identity")
    if not isinstance(metadata.get("profile"), dict) or not metadata["profile"]:
        raise ValueError("Episode requires an explicit data profile")
    if not isinstance(metadata.get("provenance"), dict) or not isinstance(metadata.get("quality"), dict):
        raise ValueError("Episode requires provenance and quality evidence")
    if metadata.get("split", "TRAIN") not in {"TRAIN", "DEV", "TEST"}:
        raise ValueError("Unknown dataset split")
    if len(canonical(metadata)) > MAX_JSON // 2:
        raise ValueError("Episode metadata exceeds its limit")
    return metadata


def verify_robotwin_plan(metadata, arrays):
    if ROBOTWIN_PLAN in arrays:
        checksum = hashlib.sha256(arrays[ROBOTWIN_PLAN]).hexdigest()
        if checksum != metadata["provenance"].get("dual_arm_path_sha256"):
            raise ValueError("RoboTwin joint path differs from the replayed file")


def write_episode(output_dir, candidate_id, arrays, metadata, *, max_bytes=MAX_BYTES):
    """Write an immutable episode and return its relative JSON index path."""
    if not isinstance(candidate_id, str) or not _NAME.fullmatch(candidate_id):
        raise ValueError("Invalid candidate identity")
    metadata = dict(validate_metadata(metadata), split=metadata.get("split", "TRAIN"))
    arrays, steps, uncompressed = validate_arrays(arrays, max_bytes, profile=metadata["profile"])
    verify_robotwin_plan(metadata, arrays)
    # A derived episode may start from reader metadata; storage identity always
    # belongs to this newly written artifact, never to its parent index.
    for key in ("sha256", "schema_version", "candidate_id", "T", "array_file", "array_sha256", "size_bytes", "uncompressed_bytes", "arrays"):
        metadata.pop(key, None)
    directory = Path(output_dir) / "episodes"
    directory.mkdir(parents=True, exist_ok=True)
    filename = candidate_id + ".npz"
    destination, index = directory / filename, directory / (candidate_id + ".json")
    if destination.exists() or index.exists():
        raise ValueError("An immutable candidate episode already exists")
    temporary = destination.with_name(destination.name + ".tmp")
    try:
        with temporary.open("xb") as stream:
            np.savez_compressed(stream, **arrays)
            stream.flush()
            os.fsync(stream.fileno())
        if temporary.stat().st_size > max_bytes:
            raise ValueError("Episode stored byte budget exceeded")
        temporary.replace(destination)
        value = dict(metadata, schema_version=EPISODE_SCHEMA, candidate_id=candidate_id, T=steps,
                     array_file="episodes/" + filename, array_sha256=file_digest(destination),
                     size_bytes=destination.stat().st_size, uncompressed_bytes=uncompressed,
                     arrays={name: {"shape": list(value.shape), "dtype": str(value.dtype)} for name, value in arrays.items()})
        value["sha256"] = digest(value)
        atomic_json(index, value)
    except BaseException:
        temporary.unlink(missing_ok=True)
        if not index.exists():
            destination.unlink(missing_ok=True)
        raise
    return "episodes/" + index.name


def read_episode(directory, relative, *, max_bytes=MAX_BYTES):
    metadata = read_json(safe_path(directory, relative))
    if metadata.get("schema_version") != EPISODE_SCHEMA or metadata.get("sha256") != digest({k: v for k, v in metadata.items() if k != "sha256"}):
        raise ValueError("Episode index identity is invalid")
    validate_metadata(metadata)
    arrays_path = safe_path(directory, metadata["array_file"])
    if arrays_path.stat().st_size != metadata["size_bytes"] or file_digest(arrays_path) != metadata["array_sha256"]:
        raise ValueError("Episode array checksum or size differs")
    arrays, steps, uncompressed = validate_arrays(load_arrays(arrays_path, max_bytes), max_bytes, profile=metadata.get("profile"))
    verify_robotwin_plan(metadata, arrays)
    descriptors = {name: {"shape": list(value.shape), "dtype": str(value.dtype)} for name, value in arrays.items()}
    if steps != metadata["T"] or descriptors != metadata["arrays"] or uncompressed != metadata["uncompressed_bytes"]:
        raise ValueError("Episode arrays differ from their declared profile")
    return metadata, arrays


def read_manifest(directory):
    manifest = read_json(Path(directory) / "manifest.json")
    if manifest.get("schema_version") != DATASET_SCHEMA or manifest.get("sha256") != digest({k: v for k, v in manifest.items() if k != "sha256"}):
        raise ValueError("Dataset manifest identity is invalid")
    if manifest.get("status") not in {"READY", "PARTIAL", "REJECTED"} or not isinstance(manifest.get("episodes"), list):
        raise ValueError("Dataset manifest has an invalid state")
    if manifest.get("accepted_episodes") != len(manifest["episodes"]):
        raise ValueError("Dataset accepted count differs from its episodes")
    return manifest


def iter_episodes(directory, manifest=None):
    """Yield (metadata, arrays); callers explicitly choose observation fields."""
    manifest = read_manifest(directory) if manifest is None else manifest
    for entry in manifest["episodes"]:
        metadata, arrays = read_episode(directory, entry["path"])
        if metadata["sha256"] != entry["sha256"]:
            raise ValueError("Dataset and episode identities differ")
        yield metadata, arrays


def iter_transitions(directory, *, observation_keys=None):
    """Training reader: no privileged state enters the observation dictionary."""
    for metadata, arrays in iter_episodes(directory):
        keys = observation_keys or [k for k in arrays if k.startswith("obs__")]
        if any(k not in arrays or not k.startswith("obs__") for k in keys):
            raise ValueError("Training observations require an explicit obs__ field")
        commands = [k for k in arrays if k.startswith("command__")]
        for step in range(metadata["T"]):
            final = step == metadata["T"] - 1
            yield {"episode_id": metadata["candidate_id"], "step": step,
                   "observation": {k: arrays[k][step] for k in keys},
                   "next_observation": {k: arrays[k][step + 1] for k in keys},
                   "command": {k: arrays[k][step] for k in commands},
                   "reward": float(arrays["rewards"][step]), "terminated": final and bool(arrays["terminated"][step]),
                   "truncated": final and bool(arrays["truncated"][step]), "metadata": metadata,
                   **({"success": bool(arrays["success"][step])} if "success" in arrays else {})}


def source_fingerprint(metadata, arrays):
    """Changing imported episode IDs cannot create another source family."""
    result = hashlib.sha256(canonical({"task_id": metadata["task_id"], "profile": metadata["profile"]}))
    for key in sorted(arrays):
        value = arrays[key]
        result.update(canonical({"key": key, "shape": list(value.shape), "dtype": str(value.dtype)}))
        result.update(value.tobytes())
    return result.hexdigest()


def publish_dataset(source_dir, dataset_root, manifest, episode_paths, *, max_bytes=MAX_BYTES):
    """Validate every episode, copy into staging, then publish one directory."""
    dataset_root = Path(dataset_root)
    dataset_root.mkdir(parents=True, exist_ok=True)
    identifier = manifest["id"]
    if not _NAME.fullmatch(identifier):
        raise ValueError("Invalid dataset identity")
    destination = dataset_root / identifier
    if destination.exists():
        existing = read_manifest(destination)
        if existing.get("generation_id") == manifest.get("generation_id") and manifest.get("generation_id"):
            for key in ("plan_sha256", "task_id", "recipe_id"):
                if key in manifest and existing.get(key) != manifest[key]:
                    raise ValueError("Existing publication belongs to a different " + key)
            for _ in iter_episodes(destination, existing):
                pass
            return existing
        raise ValueError("Dataset identity already exists")
    staging = dataset_root / ("." + identifier + "." + uuid.uuid4().hex + ".partial")
    staging.mkdir()
    from local_platform.data_assets.export_summary import ExportSummary
    summary = ExportSummary()
    total, entries, identities = 0, [], set()
    try:
        for relative in episode_paths:
            metadata, arrays = read_episode(source_dir, relative, max_bytes=max_bytes)
            summary.add(metadata, arrays)
            if metadata["candidate_id"] in identities:
                raise ValueError("Duplicate candidate cannot be published twice")
            identities.add(metadata["candidate_id"])
            if metadata["quality"].get("accepted") is not True or metadata["quality"].get("native_success") is not True:
                raise ValueError("Only episodes passing their complete quality gate may be published")
            if manifest.get("task_id") and metadata["task_id"] != manifest["task_id"]:
                raise ValueError("Dataset cannot combine unrelated tasks")
            for name in (relative, metadata["array_file"]):
                path = safe_path(source_dir, name)
                total += path.stat().st_size
                if total > max_bytes:
                    raise ValueError("Dataset stored byte budget exceeded")
                target = safe_path(staging, name)
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(path, target)
            copied, _ = read_episode(staging, relative, max_bytes=max_bytes)
            if copied["sha256"] != metadata["sha256"]:
                raise ValueError("Episode changed while copying into publication")
            entries.append({"path": relative, "sha256": metadata["sha256"], "candidate_id": metadata["candidate_id"],
                            "T": metadata["T"], "source_family_id": metadata.get("source_family_id"), "split": metadata["split"]})
        value = dict(manifest, schema_version=DATASET_SCHEMA, episodes=entries, accepted_episodes=len(entries), size_bytes=total, export_summary=summary.result())
        value["sha256"] = digest(value)
        atomic_json(staging / "manifest.json", value)
        staging.replace(destination)
        return value
    finally:
        if staging.exists():
            shutil.rmtree(staging)


def export_dataset(directory, destination):
    directory, destination = Path(directory), Path(destination)
    manifest = read_manifest(directory)
    names = ["manifest.json"]
    for entry in manifest["episodes"]:
        metadata, _ = read_episode(directory, entry["path"])
        names.extend((entry["path"], metadata["array_file"]))
    temporary = destination.with_name(destination.name + ".tmp")
    try:
        with zipfile.ZipFile(temporary, "w", compression=zipfile.ZIP_STORED) as archive:
            for name in names:
                archive.write(safe_path(directory, name), name)
        temporary.replace(destination)
    finally:
        temporary.unlink(missing_ok=True)
    return destination


def unpack_dataset(archive_path, destination, *, max_bytes=MAX_BYTES):
    """Bounded import validation; caller runs this in a CPU-limited process."""
    destination = Path(destination)
    destination.mkdir(parents=True, exist_ok=False)
    try:
        if Path(archive_path).stat().st_size > max_bytes:
            raise ValueError("Import upload byte budget exceeded")
        with zipfile.ZipFile(archive_path) as archive:
            entries = _archive_entries(archive, max_bytes)
            for entry in entries:
                path = safe_path(destination, entry.filename)
                path.parent.mkdir(parents=True, exist_ok=True)
                with archive.open(entry) as source, path.open("xb") as target:
                    shutil.copyfileobj(source, target, 1024 * 1024)
        manifest = read_manifest(destination)
        names = {"manifest.json"}
        total = 0
        identities = set()
        for entry in manifest["episodes"]:
            metadata, arrays = read_episode(destination, entry["path"], max_bytes=max_bytes)
            if entry["sha256"] != metadata["sha256"] or metadata["candidate_id"] in identities:
                raise ValueError("Imported episode identity is inconsistent or duplicated")
            identities.add(metadata["candidate_id"])
            total += sum(value.nbytes for value in arrays.values())
            if total > max_bytes:
                raise ValueError("Import nested uncompressed byte budget exceeded")
            names.update((entry["path"], metadata["array_file"]))
        if names != {entry.filename for entry in entries}:
            raise ValueError("Import contains undeclared files or lacks declared artifacts")
        return manifest
    except BaseException:
        shutil.rmtree(destination)
        raise
