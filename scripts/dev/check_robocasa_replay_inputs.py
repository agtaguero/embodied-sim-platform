"""Check the optional RoboCasa source replay materials in an empty scratch tree, offline."""

import argparse
from functools import cache
from hashlib import sha256
import json
from pathlib import Path
import subprocess
import tarfile
import tempfile
from zipfile import BadZipFile
import zlib

from . import build_capability_image as build, check_candidate_sources as sources
from . import check_candidate_wheels as wheels, check_robocasa_inputs as evaluation
from . import evaluation_sources, plan_image_updates as updates
from .image_materials import MaterialCatalog

ROLE = "replay-robocasa"
SPECS = "config/runtime-specs/robocasa/"


def inventory(read):
    raw = read(build.REPLAY_WHEELS)
    versions, pins = wheels.wheel_pins(raw)
    # The historical replay was a separate environment with a dataset-only supplement.
    # The evaluation and MimicGen inventories have other optional dependencies and versions.
    base = wheels.versions(ROLE, read(SPECS + "requirements.txt"))
    supplement = wheels.versions(ROLE, read(SPECS + "replay-imports.lock"))
    if not base.items() <= versions.items() or not supplement.items() <= versions.items():
        raise ValueError("Replay lock differs from its simulator or playback requirements")
    if "robocasa" in versions or "robosuite" in versions:
        raise ValueError("An editable replay source cannot also be a wheel")
    return versions, pins, sha256(raw).hexdigest()


def replay_sources(store, read, reserve):
    from local_platform.generation.robocasa_shared.replay import runtime_identity
    from local_platform.robocasa_execution.native import _source_identity

    root = store.scratch / "validation"
    runtimes = root / ".runtimes"
    runtimes.mkdir(parents=True)
    inputs = evaluation_sources.selection(read, evaluation.ROLE)
    records, pending = sources.registered_checkouts(inputs, ROLE, read, store, runtimes, reserve)
    if pending:
        raise ValueError("Replay requires both original Git packs")
    checked = runtime_identity(root)
    projects = {}
    requirements = {}
    for record in records:
        destination = record["destination"]
        name, version = evaluation_sources.PROJECTS[destination]
        commit = record["commit"]
        if checked[name]["revision"] != commit or not checked[name]["tracked_source_clean"]:
            raise ValueError("Replay identity differs from checked-out source")
        folder = runtimes / "sources" / destination
        for tree in evaluation_sources.EXTERNAL[destination]:
            if (folder / tree).exists() or (folder / tree).is_symlink():
                raise ValueError("Replay checkout includes separately mounted assets")
        identity = _source_identity(folder, name, commit)
        requirements[name] = evaluation.requirements((folder / "setup.py").read_bytes(), name, version)
        projects[name] = {"version": version, "commit": commit, "files": len(identity["files"]),
                          "files_sha256": identity["files_sha256"]}
    if set(projects) != {"robocasa", "robosuite"}:
        raise ValueError("Missing original replay source")
    return projects, requirements


def review(store, read, reserve):
    versions, pins, checksum = inventory(read)
    projects, requirements = replay_sources(store, read, reserve)
    providers = {**versions, **{name: entry["version"] for name, entry in projects.items()}}
    requested = {}
    conflicts = []
    for owner, dependencies in requirements.items():
        for name, req in dependencies.items():
            found = providers.get(name)
            if found is None or not req.specifier.contains(found, prereleases=True):
                conflicts.append([owner, name, str(req.specifier), found])
            if req.extras:
                requested.setdefault(name, set()).update(req.extras)
    review, _ = wheels.review_wheels(store, "3.11", providers, pins, verify=True, requested=requested)
    return {
        "role": ROLE, "target": "linux/amd64", "python": "3.11", "wheel_lock_sha256": checksum,
        "wheel_pins": len(pins), "source_checkouts": projects, "editable_conflicts": conflicts,
        "catalog_sha256": store.checksum, "built": False, "assets_checked": False,
        "runtime_verified": False, **review,
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--material-catalog", type=Path, required=True)
    parser.add_argument("--catalog-sha256", required=True)
    parser.add_argument("--min-free-bytes", type=int, required=True)
    parser.add_argument("--scratch-root", type=Path)
    args = parser.parse_args(argv)
    try:
        revision = updates.revision(build.ROOT, "HEAD")

        @cache
        def read(path):
            raw = updates.git(build.ROOT, "cat-file", "blob", revision + ":" + path)
            if (build.ROOT / path).read_bytes() != raw:
                raise ValueError("Replay inputs differ from HEAD")
            return raw

        with tempfile.TemporaryDirectory(dir=args.scratch_root) as tmp:
            store = MaterialCatalog(args.material_catalog, args.catalog_sha256, Path(tmp))
            result = review(store, read, args.min_free_bytes)
    except (OSError, ValueError, KeyError, TypeError, RuntimeError, SyntaxError, subprocess.CalledProcessError,
            tarfile.TarError, EOFError, BadZipFile, zlib.error) as exc:
        parser.error(str(exc))
    print(json.dumps(dict(result, source_commit=revision), indent=2, sort_keys=True))
    return int(any(result[key] for key in ("missing_sha256", "base_dependency_conflicts", "editable_conflicts",
                                           "unverified_extras", "extra_dependency_conflicts")))


if __name__ == "__main__":
    raise SystemExit(main())
