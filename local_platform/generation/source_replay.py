"""Pinned data-only sources. Network access is confined to explicit setup.

No source URL, executable, policy weights or model class comes from a job input.
Workers verify the approved bytes again and never download missing resources.
"""
from __future__ import annotations

import functools
from concurrent.futures import ThreadPoolExecutor, as_completed
import hashlib
import json
import os
from pathlib import Path
import shutil
import tempfile
import threading
import time
import urllib.error
import urllib.request
import zipfile

ROOT = Path(__file__).resolve().parents[2]
SOURCES_PATH = ROOT / "config/generation/official-sources.json"


def definitions():
    value = json.loads(SOURCES_PATH.read_text())
    if value.get("schema_version") != "generation-official-sources.v1":
        raise ValueError("Invalid official source registry")
    return value["sources"]


def definition(source_id):
    for source in definitions():
        if source["id"] == source_id:
            return source
    raise ValueError("Unregistered official demonstration source")


def file_hash(path):
    h = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


@functools.lru_cache(maxsize=32)
def _cached_hash(path, stamp):
    return file_hash(path)


def checked_file(path, expected, *, fresh=False):
    path = Path(path)
    if path.is_symlink() or not path.is_file():
        raise ValueError("Official source missing or not a regular file: " + str(path))
    before = path.stat()
    if before.st_size != expected["size_bytes"]:
        raise ValueError("Official source size differs: " + str(path))
    stamp = (before.st_dev, before.st_ino, before.st_size, before.st_mtime_ns, before.st_ctime_ns)
    actual = file_hash(path) if fresh else _cached_hash(str(path), stamp)
    after = path.stat()
    after_stamp = (after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns, after.st_ctime_ns)
    if actual != expected["sha256"]:
        raise ValueError(f"Official source checksum differs: {path}; expected={expected['sha256']}; actual={actual}")
    if after_stamp != stamp:
        raise ValueError("Official source file changed during verification: " + str(path))
    return {"path": str(path.absolute()), "sha256": actual, "size_bytes": before.st_size}


def inspect_source(source, directory):
    """CPU-only structural check of pinned HDF5; never trusts embedded code."""
    import h5py
    import numpy as np
    directory = Path(directory)
    episodes = []
    with h5py.File(directory / "trajectory.h5", "r") as data:
        validate_hdf5_links(data)
        if source["benchmark_id"] == "maniskill":
            from .dataset import read_json
            meta = read_json(directory / "trajectory.json")
            env = meta["env_info"]
            if (env["env_id"] != source["task_id"] or
                    env["env_kwargs"]["control_mode"] != source["control_mode"]):
                raise ValueError("Source task/controller binding differs")
            for item in meta["episodes"]:
                if item["control_mode"] != source["control_mode"] or item["reset_kwargs"]:
                    raise ValueError("Unsupported source controller or reset options")
                name = "traj_" + str(item["episode_id"])
                group = data[name]
                actions = group["actions"]
                action_dim = 8 if source["control_mode"] == "pd_joint_delta_pos" else 4
                if actions.shape != (item["elapsed_steps"], action_dim) or "env_states" not in group:
                    raise ValueError("Incomplete native ManiSkill source trajectory")
                if not np.isfinite(actions[:]).all():
                    raise ValueError("Nonfinite official source action")
                episodes.append({"key": name, "seed": int(item["episode_seed"]),
                                 "steps": len(actions), "source_success": bool(item["success"])})
        else:
            from local_platform.runners.libero import resolve_task
            task = resolve_task(source["task_id"])
            group = data["data"]
            bddl = group.attrs.get("bddl_file_content", "")
            if isinstance(bddl, bytes):
                bddl = bddl.decode()
            if bddl and hashlib.sha256(bddl.encode()).hexdigest() != task["bddl_sha256"]:
                raise ValueError("Source BDDL differs from pinned native task")
            # These original LIBERO releases omit BDDL text and retain an older
            # collection pathname. Both task names and the current task digest
            # are explicitly bound in the reviewed fixed-file registry.
            binding = source["source_task_binding"]
            args = json.loads(group.attrs["env_args"])
            if (group.attrs.get("bddl_file_name") != binding["bddl_file_name"] or
                    group.attrs.get("tag") != binding["tag"] or
                    json.loads(group.attrs["problem_info"]) != binding["problem_info"] or
                    args["bddl_file"] != binding["legacy_bddl_file_name"] or
                    args["env_kwargs"]["bddl_file_name"] != binding["legacy_bddl_file_name"] or
                    task["bddl_sha256"] != binding["native_bddl_sha256"]):
                raise ValueError("Source LIBERO task metadata differs from pinned binding")
            for name in sorted(group, key=lambda key: int(key.removeprefix("demo_"))):
                episode = group[name]
                actions, states = episode["actions"], episode["states"]
                if (actions.ndim != 2 or actions.shape[1] != 7 or not len(actions) or
                        states.ndim != 2 or len(states) != len(actions) or
                        not episode.attrs.get("model_file")):
                    raise ValueError("Incomplete native LIBERO source trajectory")
                if not np.isfinite(actions[:]).all() or not np.isfinite(states[0]).all():
                    raise ValueError("Nonfinite official source action/state")
                episodes.append({"key": name, "steps": len(actions)})
    if not episodes or len({item["key"] for item in episodes}) != len(episodes):
        raise ValueError("Missing or repeated official source episode")
    return episodes


def validate_hdf5_links(group, visited=None):
    """Reject external/soft links, virtual datasets and external raw storage."""
    import h5py
    visited = set() if visited is None else visited
    address = h5py.h5o.get_info(group.id).addr
    if address in visited:
        return
    visited.add(address)
    if len(visited) > 100000:
        raise ValueError("Official source HDF5 object budget exceeded")
    for name in group:
        if not isinstance(group.get(name, getlink=True), h5py.HardLink):
            raise ValueError("Official source HDF5 must not reference linked external data")
        item = group[name]
        if isinstance(item, h5py.Group):
            validate_hdf5_links(item, visited)
        elif item.is_virtual or item.external:
            raise ValueError("Official source HDF5 external/virtual storage is forbidden")


def source_identity(source_id, runtime_root, *, fresh=False):
    source = definition(source_id)
    directory = Path(runtime_root) / ".local-data/source-replay" / source_id
    # Only setup-created manifests are admitted; their index is rechecked by workers.
    manifest_path = directory / "manifest.json"
    if directory.is_symlink() or not manifest_path.is_file():
        raise ValueError("官方示范尚未准备，请运行 prepare_generation_sources.py：" + source_id)
    from .dataset import read_json
    manifest = read_json(manifest_path)
    files = {name: checked_file(directory / name, expected, fresh=fresh)
             for name, expected in source["files"].items()}
    if manifest.get("source") != source or not manifest.get("episodes"):
        raise ValueError("Official source manifest differs from the approved binding")
    if fresh and inspect_source(source, directory) != manifest["episodes"]:
        raise ValueError("Official source episode index differs from pinned data")
    metadata = {}
    if source["benchmark_id"] == "maniskill":
        raw = read_json(directory / "trajectory.json")
        metadata = {"env_info": raw["env_info"], "commit_info": raw.get("commit_info", {})}
    return {"source": source, "directory": str(directory.absolute()), "files": files,
            "source_metadata": metadata, "episodes": manifest["episodes"], "manifest_sha256": file_hash(manifest_path)}


def selected_episode(spec, index):
    episodes = spec["execution"]["official_source"]["episodes"]
    if not 0 <= index < len(episodes):
        raise ValueError("Source replay cannot repeat episodes to fill a candidate budget")
    return episodes[(int(spec["request"]["seed"]) + index) % len(episodes)]


def source_family(spec, index):
    source = spec["execution"]["official_source"]["source"]
    key = selected_episode(spec, index)["key"]
    value = f"official-source-v1:{source['sha256']}:{source['task_id']}:{key}"
    return "source-" + hashlib.sha256(value.encode()).hexdigest()


def verify_source(spec):
    fixed = spec["execution"]["official_source"]
    current = source_identity(fixed["source"]["id"], spec["execution"]["runtime_root"], fresh=True)
    if current != fixed:
        raise ValueError("Official source differs from the frozen generation plan")
    source = current["source"]
    for key in ("task_id", "benchmark_id", "robot_id", "control_mode"):
        if source[key] != spec["recipe"][key]:
            raise ValueError("Official source/recipe binding differs: " + key)
    if spec["recipe"]["method"] != "SOURCE_REPLAY":
        raise ValueError("Official replay requires SOURCE_REPLAY")
    if spec["request"]["max_candidates"] > len(current["episodes"]):
        raise ValueError("Candidate budget exceeds the finite official source")
    if spec["execution"].get("physx_gpu_library"):
        library = spec["execution"]["physx_gpu_library"]
        checked_file(library["path"], library, fresh=True)
    return current


def physx_library_identity(runtime_root):
    path = Path(runtime_root) / ".runtimes/assets/maniskill/physx/105.1-physx-5.3.1.patch0/libPhysXGpu_64.so"
    if path.is_symlink() or not path.is_file():
        raise ValueError("Missing installed PhysX GPU library for source replay")
    stat = path.stat()
    stamp = (stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns)
    return {"path": str(path), "size_bytes": stat.st_size, "sha256": _cached_hash(str(path), stamp)}


def prepare(source_id, runtime_root, *, archive_path=None):
    """Explicit bounded download/setup; preserves existing sources and archives."""
    from .dataset import atomic_json
    source = definition(source_id)
    root = Path(runtime_root).resolve()
    destination = root / ".local-data/source-replay" / source_id
    if destination.exists():
        return source_identity(source_id, root, fresh=True)
    cache = root / ".cache/downloads/source-replay"
    cache.mkdir(parents=True, exist_ok=True)
    archive = Path(archive_path) if archive_path else cache / (source_id + (".zip" if source["archive"] == "zip" else ".hdf5"))
    if not archive.exists():
        with tempfile.NamedTemporaryFile(dir=cache, prefix=source_id + ".", suffix=".partial", delete=False) as out:
            temporary = Path(out.name)
            try:
                if source["size_bytes"] > 32 * 1024**2:
                    download_source_parallel(source, out)
                else:
                    download_source(source, out)
                out.flush()
                os.fsync(out.fileno())
                checked_file(temporary, source, fresh=True)
                # No overwrite of an existing user cache file.
                os.link(temporary, archive)
            finally:
                temporary.unlink(missing_ok=True)
    checked_file(archive, source, fresh=True)
    destination.parent.mkdir(parents=True, exist_ok=True)
    staging = Path(tempfile.mkdtemp(dir=destination.parent, prefix=".preparing-"))
    try:
        if source["archive"] == "zip":
            with zipfile.ZipFile(archive) as packed:
                # Copy only exact registered data members; never unpack .pt/pickle/code.
                for name, expected in source["files"].items():
                    entries = [entry for entry in packed.infolist() if entry.filename == expected["member"]]
                    if len(entries) != 1 or entries[0].file_size != expected["size_bytes"]:
                        raise ValueError("Source archive member differs from approved manifest")
                    with packed.open(entries[0]) as stream, (staging / name).open("xb") as out:
                        shutil.copyfileobj(stream, out, 1024 * 1024)
        else:
            shutil.copyfile(archive, staging / "trajectory.h5")
        for name, expected in source["files"].items():
            checked_file(staging / name, expected, fresh=True)
        atomic_json(staging / "manifest.json", {"schema_version": "generation-source.v1", "source": source,
                                               "episodes": inspect_source(source, staging)})
        staging.rename(destination)
    finally:
        if staging.exists():
            shutil.rmtree(staging)
    return source_identity(source_id, root, fresh=True)


def download_source_parallel(source, out, *, chunk_bytes=16 * 1024**2):
    """Four bounded range connections; no source is published before full SHA verification."""
    import re
    size = source["size_bytes"]
    deadline = time.monotonic() + 3600
    etag, lock = [None], threading.Lock()
    def fetch(start):
        end = min(size - 1, start + chunk_bytes - 1)
        last = None
        for attempt in range(3):
            if time.monotonic() >= deadline:
                raise ValueError("Official source download time budget exceeded")
            headers = {"Range": f"bytes={start}-{end}"}
            with lock:
                if etag[0]:
                    headers["If-Range"] = etag[0]
            try:
                request = urllib.request.Request(source["url"], headers=headers)
                with urllib.request.urlopen(request, timeout=60) as response:
                    match = re.fullmatch(r"bytes (\d+)-(\d+)/(\d+)", response.headers.get("Content-Range", ""))
                    if response.status != 206 or not match or tuple(map(int, match.groups())) != (start, end, size):
                        raise ValueError("Official source server returned an unexpected parallel byte range")
                    with lock:
                        current = response.headers.get("ETag")
                        if etag[0] and current != etag[0]:
                            raise ValueError("Official source download ETag changed between ranges")
                        etag[0] = etag[0] or current
                    chunks, remaining = [], end - start + 1
                    while remaining:
                        block = response.read(min(1024 * 1024, remaining))
                        if not block:
                            raise ConnectionError("Official source range ended early")
                        chunks.append(block)
                        remaining -= len(block)
                    return start, b"".join(chunks)
            except (urllib.error.URLError, TimeoutError, ConnectionError) as exc:
                last = exc
        raise ValueError("Official source range retry budget exceeded") from last
    with ThreadPoolExecutor(max_workers=4) as pool:
        futures = [pool.submit(fetch, start) for start in range(0, size, chunk_bytes)]
        for future in as_completed(futures):
            start, block = future.result()
            out.seek(start)
            out.write(block)


def download_source(source, out):
    """Bounded HTTP ranges tolerate interrupted large downloads; digest is final authority."""
    import re
    total, failures, deadline, etag = 0, 0, time.monotonic() + 3600, None
    size = source["size_bytes"]
    while total < size:
        if failures >= 8 or time.monotonic() >= deadline:
            raise ValueError("Official source download retry/time budget exceeded")
        end = min(size - 1, total + 16 * 1024**2 - 1)
        headers = {"Range": f"bytes={total}-{end}"}
        if etag:
            headers["If-Range"] = etag
        request = urllib.request.Request(source["url"], headers=headers)
        try:
            with urllib.request.urlopen(request, timeout=60) as response:
                response_etag = response.headers.get("ETag")
                if etag and response_etag != etag:
                    raise ValueError("Official source download ETag changed while resuming")
                etag = etag or response_etag
                if response.status == 206:
                    match = re.fullmatch(r"bytes (\d+)-(\d+)/(\d+)", response.headers.get("Content-Range", ""))
                    if not match or tuple(map(int, match.groups())) != (total, end, size):
                        raise ValueError("Official source download returned an unexpected byte range")
                    response_end = end + 1
                elif response.status == 200 and total == 0:
                    response_end = size
                else:
                    raise ValueError("Official source server ignored the resume byte range")
                while total < response_end:
                    block = response.read(min(1024 * 1024, response_end - total))
                    if not block:
                        failures += 1
                        break
                    out.write(block)
                    total += len(block)
        except (urllib.error.URLError, TimeoutError, ConnectionError):
            failures += 1
