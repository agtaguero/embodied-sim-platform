"""Prepare only the source trees and locked samples used by the seven native source checks."""

import argparse
import ast
from hashlib import sha256
import json
from pathlib import Path
import re
import subprocess
import tempfile

from . import build_capability_image as build, openpi_sources, plan_image_updates as updates
from .image_materials import MaterialCatalog
from .regression_fixtures import robotwin_checkout


OBSERVATION = ".local-data/vla-fixtures/libero10-task0-init0.npz"
LIBERO = "libero/libero"
OPENPI = "examples/libero/main.py"


def _generators(read, store):
    """The three upstream catalog generators inspect HEAD, including the Simpler gitlink."""
    twin = json.loads(read("config/runtime-specs/robotwin/tasks.json"))
    selections = {
        "robocasa": ["robocasa/utils/dataset_registry.py", "robocasa/__init__.py"],
        "robotwin": ["env_cfg/eval/all_tasks.yml", "env_cfg/task_config/_eval_step_limit.yml",
                     *(task["source_file"] for task in twin["tasks"])],
        "simpler": ["simpler_env/__init__.py"],
    }
    revision = json.loads(read("config/runtime-specs/robotwin/source.json"))["revision"]
    catalogs = {"robocasa": "robocasa-evaluation-source", "robotwin": robotwin_checkout(store, revision)}
    sources = []
    for family, paths in selections.items():
        name = family + "-source"
        sources.append(dict(family=family, name=name, checkout=catalogs.get(family, name), paths=paths))
    nested = "simpler-source/ManiSkill2_real2sim"
    sources.append(dict(family="simpler", component="native", name="simpler-native", checkout=nested,
                        destination=nested, paths=["mani_skill2_real2sim/envs/custom_scenes"]))
    return sources


def _samples(read, store, stage, libero, fixture):
    """Use exact task and observation pins from the tested commit, without importing its code."""
    tasks = json.loads(read("config/runtime-specs/libero/tasks.json"))
    source = openpi_sources.protocol_source(read, "libero-vla-default.v1", "libero")
    nodes = ast.parse(read("local_platform/integration/checkpoint_mapping.py")).body
    reference, = (ast.literal_eval(n.value) for n in nodes if isinstance(n, ast.Assign)
                  and any(isinstance(t, ast.Name) and t.id == "SOURCE_REFERENCE" for t in n.targets))
    revision = source["revision"]
    if (tasks["source"]["revision"] != revision or reference["source_revision"] != revision
            or len(tasks["tasks"]) != 130 or len(source["files"]) != 3):
        raise ValueError("LIBERO task, protocol and reference registrations disagree")

    def save(path, data, pin):
        if sha256(data).hexdigest() != pin:
            raise ValueError("Source fixture digest mismatch: " + path.name)
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("xb") as dest:
            dest.write(data)

    def external(path):
        if path != path.resolve() or not path.is_file() or not 0 < path.stat().st_size <= 16 * 2**20:
            raise ValueError("Missing, indirect or oversized source fixture: " + path.name)
        return path.read_bytes()

    save(stage / OBSERVATION, external(fixture), reference["fixture_sha256"])
    sources = stage / ".runtimes/sources"
    target = sources / "libero-source"
    for task in tasks["tasks"]:
        for field, tree in (("bddl", "bddl_files"), ("init_state", "init_files")):
            name = build.source_path(task[field + "_file"])
            if not name.startswith(tree + "/"):
                raise ValueError("Unexpected LIBERO task directory")
            save(target / LIBERO / name, external(libero / name), task[field + "_sha256"])

    repo = store.repository("libero-source", revision)
    for item in source["files"]:
        name = build.source_path(item["path"])
        save(target / name, updates.git(repo, "cat-file", "blob", revision + ":" + name), item["sha256"])
    # The task map is pinned by the upstream commit. Its literal contents are checked against all five suites.
    name = build.source_path(tasks["source"]["task_map"])
    path = target / name
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("xb") as dest:
        dest.write(updates.git(repo, "cat-file", "blob", revision + ":" + name))

    policy = json.loads(read("config/runtime-specs/policy-pi05/source.json"))
    repo = store.repository("openpi-source", policy["revision"])
    save(sources / "openpi-source" / OPENPI, updates.git(repo, "cat-file", "blob", policy["revision"] + ":" + OPENPI),
         policy["files_sha256"][OPENPI])


def prepare(root, commit, output, *, catalog, libero, fixture):
    if not re.fullmatch("[a-f0-9]{40}", commit) or updates.revision(root, commit) != commit:
        raise ValueError("Select an exact local commit")
    common = updates.git(root, "rev-parse", "--path-format=absolute", "--git-common-dir").decode().strip()
    inputs = (root.resolve(), common, Path(catalog[0]).resolve().parent.parent.parent, libero.resolve())
    if (output != output.resolve() or output.exists() or not output.parent.is_dir()
            or any(output.is_relative_to(p) for p in inputs)):
        raise ValueError("Choose a new absolute output outside the project, Git and input directories")

    def read(path):
        return updates.git(root, "cat-file", "blob", commit + ":" + path)

    with tempfile.TemporaryDirectory(dir=output.parent) as scratch:
        store = MaterialCatalog(*catalog, scratch=Path(scratch))
        stage = Path(scratch) / "stage"
        stage.mkdir(mode=0o700)
        _samples(read, store, stage, libero, fixture)
        build.stage_registered_sources(_generators(read, store), read, None, stage / ".runtimes", store=store,
                                       min_free_bytes=0)
        files = {}
        for path in stage.rglob("*"):
            if path.is_file():
                path.chmod(path.stat().st_mode & 0o555)
                name = path.relative_to(stage)
                if ".git" not in name.parts:
                    files[name.as_posix()] = sha256(path.read_bytes()).hexdigest()
        output.mkdir(mode=0o700)
        try:
            stage.rename(output)
        except OSError:
            output.rmdir()
            raise
    return dict(source_commit=commit, materials=store.receipt(), files=files)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--commit", required=True)
    parser.add_argument("--material-catalog", type=Path, required=True)
    parser.add_argument("--catalog-sha256", required=True)
    parser.add_argument("--libero", type=Path, required=True, help="Directory containing bddl_files and init_files")
    parser.add_argument("--fixture", type=Path, required=True, help="Frozen libero10-task0-init0.npz")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        result = prepare(build.ROOT, args.commit, args.output, catalog=(args.material_catalog, args.catalog_sha256),
                         libero=args.libero, fixture=args.fixture)
    except (KeyError, OSError, SyntaxError, TypeError, ValueError, subprocess.CalledProcessError) as exc:
        parser.error(str(exc))
    print(json.dumps(result, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
