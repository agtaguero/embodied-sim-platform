"""Copy only locked robot, task and evaluator fixtures for software regression."""

import argparse
import ast
from hashlib import sha256
import json
from pathlib import Path
import re
import subprocess
import tempfile
from zipfile import ZipFile, BadZipFile

from . import build_capability_image as build, openpi_sources, plan_image_updates as updates
from .image_materials import MaterialCatalog
from scripts.setup.native_materials import PANDA_REVISION


PANDA = "franka_emika_panda"
PANDA_PACK = "mujoco-menagerie-panda"
PACKAGE = ".runtimes/envs/maniskill/lib/python3.12/site-packages/mani_skill"
LOCK = "config/runtime-specs/maniskill/generation-linux-amd64-cp312-cu128.lock.txt"
SOURCES = {
    "anymal_reach": ("envs/tasks/quadruped/quadruped_reach.py", "agents/robots/anymal/anymal_c.py",
                    "agents/controllers/pd_joint_pos.py"),
    "two_robot_stack": ("utils/wrappers/flatten.py", "envs/tasks/tabletop/two_robot_stack_cube.py"),
    "two_robot_pick": ("utils/wrappers/flatten.py",),
}


def panda_arguments(parser, *, required):
    source = parser.add_mutually_exclusive_group(required=required)
    source.add_argument("--panda-repository", type=Path)
    source.add_argument("--panda-from-catalog", action="store_true", help="Use the pinned Panda pack in the test catalog")


def check_panda_revision(root, commit):
    """Never apply a working-tree pin to a different committed regression recipe."""
    raw = updates.git(root, "cat-file", "blob", commit + ":scripts/setup/native_materials.py")
    try:
        nodes = ast.parse(raw).body
    except SyntaxError as exc:
        raise ValueError("Invalid committed Panda recipe") from exc
    pins = [ast.literal_eval(node.value) for node in nodes if isinstance(node, ast.Assign)
            and any(isinstance(t, ast.Name) and t.id == "PANDA_REVISION" for t in node.targets)]
    if pins != [PANDA_REVISION] or not re.fullmatch("[0-9a-f]{40}", PANDA_REVISION):
        raise ValueError("Panda revision differs from the selected commit")


def panda_materials(root, commit, store):
    check_panda_revision(root, commit)
    key = PANDA_PACK, PANDA_REVISION
    if key not in store.packs:
        raise ValueError("Missing pinned Panda Git pack in the test catalog")
    digest, tree = store.packs[key]
    store.blob(digest)
    return dict(name=PANDA_PACK, revision=PANDA_REVISION, root_tree=tree, subtree=PANDA, sha256=digest)


def panda_files(repo):
    for entry in updates.git(repo, "ls-tree", "-rz", PANDA_REVISION, "--", PANDA).split(b"\0"):
        if not entry:
            continue
        header, path = entry.split(b"\t", 1)
        mode, kind, oid = header.decode().split()
        name = build.source_path(path.decode())
        if mode not in {"100644", "100755"} or kind != "blob" or not name.startswith(PANDA + "/"):
            raise ValueError("Panda assets must be ordinary tracked files")
        yield name, updates.git(repo, "cat-file", "blob", oid)


def maniskill_requirement(read):
    lines = build.locked_wheel_requirements(read(LOCK))
    requirement, = [line for line in lines if line.startswith("mani-skill==")]
    return requirement


def sources(wheel, read):
    pins = maniskill_requirement(read).split()[1:]
    with wheel.open("rb") as stream:
        digest = build.copy_digest(stream)
        if "--hash=sha256:" + digest not in pins:
            raise ValueError("ManiSkill wheel differs from the generation lock")
        result = {}
        with ZipFile(stream) as package:
            for task, paths in SOURCES.items():
                spec = read("config/generation/maniskill-ppo-profiles/native_ppo_" + task + ".json")
                hashes = json.loads(spec)["native_sha256"]
                for path in paths:
                    data = package.read("mani_skill/" + path)
                    if sha256(data).hexdigest() != hashes[path]:
                        raise ValueError("ManiSkill fixture differs from the task profile: " + path)
                    result[path] = data
    return digest, result


def robotwin_checkout(store, revision):
    """Prefer the smaller evaluator pack. Select by index before opening or verifying any bytes."""
    for name in ("robotwin-evaluation-source", "robotwin-worker-source"):
        if (name, revision) in store.packs:
            return name
    raise ValueError(f"Missing pinned RoboTwin Git pack in the test catalog for {revision}")


def evaluator_inputs(read, store):
    """Resolve committed evaluator inputs without opening archives or creating a checkout."""
    recipe = json.loads(read("config/runtime-specs/robocasa/evaluation-image-build.json"))
    fork = openpi_sources.robocasa_fork_inputs(read, recipe)
    if not all(store.indexes_build_input(row) for row in recipe["build_inputs"]):
        raise ValueError("Unindexed RoboCasa regression input")
    path = "scripts/eval_policy_xpolicylab.py"
    pins = set()
    for protocol in ("robotwin-easy-hard.v2", "robotwin-serial-native.v4"):
        source = openpi_sources.protocol_source(read, protocol, "robotwin")
        entry, = (item for item in source["files"] if item["path"] == path)
        pins.add((source["revision"], entry["sha256"]))
    if len(pins) != 1:
        raise ValueError("RoboTwin evaluator protocols disagree")
    (revision, digest), = pins
    return fork, (robotwin_checkout(store, revision), revision), path, digest


def evaluator_files(read, store):
    """Read the unchanged reference programs without installing an evaluator checkout."""
    fork, twin, path, digest = evaluator_inputs(read, store)
    spec = json.loads(read("config/runtime-specs/policy-pi05-robocasa/source.json"))
    store.blob(fork["repack_sha256"])
    openpi_sources.original_receipt(store.blob(fork["receipt_sha256"]), fork["receipt_sha256"], spec)
    names = {row["path"] for row in spec["files"] if row["path"].startswith("packages/openpi-client/src/")}
    names.add(openpi_sources.ENTRY)
    files = openpi_sources.fork_files(store.root, fork["repack_sha256"], spec, include=names)
    selected = {"openpi-robocasa-source/" + name: files[name] for name in sorted(names)}
    repo = store.repository(*twin)
    payload = updates.git(repo, "cat-file", "blob", twin[1] + ":" + path)
    if sha256(payload).hexdigest() != digest:
        raise ValueError("RoboTwin regression evaluator differs from the protocol lock")
    selected["robotwin-source/" + path] = payload
    return selected


def prepare(repo, wheel, output, *, catalog=None, panda_from_catalog=False):
    if (repo is None) != panda_from_catalog or (panda_from_catalog and catalog is None):
        raise ValueError("Select one Panda repository or a pinned catalog pack")
    if (output != output.resolve() or not output.parent.is_dir() or output.exists()
            or output.is_relative_to(build.ROOT) or (repo is not None and output.is_relative_to(repo.resolve()))):
        raise ValueError("Select a new absolute output outside the source trees")
    source = updates.revision(build.ROOT, "HEAD")

    def read(name):
        return updates.git(build.ROOT, "cat-file", "blob", source + ":" + name)

    digest, selected = sources(wheel, read)
    evidence = {}
    files = {}
    output.mkdir(mode=0o700)
    with tempfile.TemporaryDirectory(dir=output) as directory:
        dest = Path(directory) / "fixtures"

        def save(name, data):
            path = dest / name
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("xb") as stream:
                stream.write(data)
            files[name] = sha256(data).hexdigest()

        if catalog is not None:
            store = MaterialCatalog(*catalog, scratch=Path(directory))
            for path, content in evaluator_files(read, store).items():
                save("evaluators/" + build.source_path(path), content)
            evidence["evaluator_materials"] = store.receipt()
            if panda_from_catalog:
                evidence["panda_materials"] = panda_materials(build.ROOT, source, store)
                repo = store.repository(PANDA_PACK, PANDA_REVISION)
        for path, content in panda_files(repo):
            save(path, content)
        if PANDA + "/panda.xml" not in files:
            raise ValueError("Panda XML missing from its pinned Git tree")
        for path, content in selected.items():
            save(PACKAGE + "/" + path, content)
        dest.rename(output / "fixtures")
    return dict(source_commit=source, panda_revision=PANDA_REVISION, maniskill_wheel=digest, files=files, **evidence)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--panda-repository", type=Path, required=True)
    parser.add_argument("--maniskill-wheel", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        result = prepare(args.panda_repository, args.maniskill_wheel, args.output)
    except (ValueError, KeyError, BadZipFile, OSError, subprocess.SubprocessError) as exc:
        parser.error(str(exc))
    print(json.dumps(result, sort_keys=True, indent=2))


if __name__ == "__main__":
    main()
