"""Separate pinned LIBERO suites, preserving existing replay provider identities."""
from __future__ import annotations

import os
from pathlib import Path
import shutil
import tempfile

from local_platform.data_assets.dataset import atomic_json, read_json
from ..source_replay import checked_file, download_source_parallel, file_hash, inspect_source

ROOT = Path(__file__).resolve().parents[3]
SOURCES_PATH = ROOT / "config/generation/libero-suite-sources.json"


def definitions():
    value = read_json(SOURCES_PATH)
    if value.get("schema_version") != "generation-official-sources.v1":
        raise ValueError("Invalid LIBERO suite source registry")
    sources = value["sources"]
    if len({source["id"] for source in sources}) != len(sources):
        raise ValueError("Repeated LIBERO suite source identity")
    for source in sources:
        if (source["benchmark_id"] != "libero" or source["robot_id"] != "Panda" or
                source["control_mode"] != "OSC_POSE" or source["archive"] != "hdf5" or
                set(source["files"]) != {"trajectory.h5"}):
            raise ValueError("Unsupported LIBERO suite source binding")
    return sources


def definition(source_id):
    for source in definitions():
        if source["id"] == source_id:
            return source
    raise ValueError("Unregistered LIBERO suite source")


def source_identity(source_id, runtime_root, *, fresh=False):
    source = definition(source_id)
    directory = Path(runtime_root) / ".local-data/source-replay" / source_id
    manifest_path = directory / "manifest.json"
    if directory.is_symlink() or manifest_path.is_symlink() or not manifest_path.is_file():
        raise ValueError("官方示范尚未准备，请运行 prepare_generation_sources.py：" + source_id)
    manifest = read_json(manifest_path)
    files = {name: checked_file(directory / name, expected, fresh=fresh)
             for name, expected in source["files"].items()}
    if (manifest.get("schema_version") != "generation-source.v1" or
            manifest.get("source") != source or not manifest.get("episodes")):
        raise ValueError("LIBERO suite source manifest differs from its approved binding")
    if fresh and inspect_source(source, directory) != manifest["episodes"]:
        raise ValueError("LIBERO suite episode index differs from the pinned data")
    return {"source": source, "directory": str(directory.absolute()), "files": files,
            "source_metadata": {}, "episodes": manifest["episodes"],
            "manifest_sha256": file_hash(manifest_path)}


def verify_source(spec):
    fixed = spec["execution"]["official_source"]
    current = source_identity(fixed["source"]["id"], spec["execution"]["runtime_root"], fresh=True)
    if current != fixed:
        raise ValueError("LIBERO suite source differs from the frozen plan")
    for key in ("task_id", "benchmark_id", "robot_id", "control_mode"):
        if current["source"][key] != spec["recipe"][key]:
            raise ValueError("LIBERO suite source/recipe binding differs: " + key)
    if (spec["recipe"]["method"] != "SOURCE_REPLAY" or
            spec["recipe"]["provider"] != "libero_suite_source_replay" or
            spec["request"]["max_candidates"] > len(current["episodes"])):
        raise ValueError("LIBERO suite source provider or finite candidate budget differs")
    return current


def prepare(source_id, runtime_root, *, archive_path=None):
    """Install verified regular HDF5 bytes; same-filesystem hardlinks avoid duplication."""
    source = definition(source_id)
    root = Path(runtime_root).resolve()
    destination = root / ".local-data/source-replay" / source_id
    if destination.exists():
        return source_identity(source_id, root, fresh=True)
    cache = root / ".cache/downloads/source-replay/libero-suite-expansion"
    cache.mkdir(parents=True, exist_ok=True)
    archive = Path(archive_path) if archive_path else cache / (source_id + ".hdf5")
    if not archive.exists():
        with tempfile.NamedTemporaryFile(dir=cache, prefix=source_id + ".", suffix=".partial", delete=False) as out:
            temporary = Path(out.name)
            try:
                download_source_parallel(source, out)
                out.flush()
                os.fsync(out.fileno())
                checked_file(temporary, source, fresh=True)
                os.link(temporary, archive)
            finally:
                temporary.unlink(missing_ok=True)
    checked_file(archive, source, fresh=True)
    destination.parent.mkdir(parents=True, exist_ok=True)
    staging = Path(tempfile.mkdtemp(dir=destination.parent, prefix=".preparing-libero-suite-"))
    try:
        try:
            os.link(archive, staging / "trajectory.h5")
        except OSError as exc:
            import errno
            if exc.errno != errno.EXDEV:
                raise
            shutil.copyfile(archive, staging / "trajectory.h5")
        checked_file(staging / "trajectory.h5", source["files"]["trajectory.h5"], fresh=True)
        atomic_json(staging / "manifest.json", {"schema_version": "generation-source.v1", "source": source,
                                               "episodes": inspect_source(source, staging)})
        if destination.exists():
            raise FileExistsError("LIBERO suite source appeared during installation")
        staging.rename(destination)
    finally:
        if staging.exists():
            shutil.rmtree(staging)
    return source_identity(source_id, root, fresh=True)
