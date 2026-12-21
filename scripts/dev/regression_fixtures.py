"""Copy just the software regression fixtures from a pinned Panda Git tree and a locked ManiSkill wheel."""

import argparse
from hashlib import sha256
import json
from pathlib import Path
import subprocess
import tempfile
from zipfile import ZipFile, BadZipFile

from . import build_capability_image as build, plan_image_updates as updates
from scripts.setup.native_materials import PANDA_REVISION


PANDA = "franka_emika_panda"
PACKAGE = ".runtimes/envs/maniskill/lib/python3.12/site-packages/mani_skill"
LOCK = "config/runtime-specs/maniskill/generation-linux-amd64-cp312-cu128.lock.txt"
SOURCES = {
    "anymal_reach": ("envs/tasks/quadruped/quadruped_reach.py", "agents/robots/anymal/anymal_c.py",
                    "agents/controllers/pd_joint_pos.py"),
    "two_robot_stack": ("utils/wrappers/flatten.py", "envs/tasks/tabletop/two_robot_stack_cube.py"),
    "two_robot_pick": ("utils/wrappers/flatten.py",),
}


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


def sources(wheel, read):
    lines = build.locked_wheel_requirements(read(LOCK))
    pins, = [line.split()[1:] for line in lines if line.startswith("mani-skill==")]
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


def prepare(repo, wheel, output):
    if (output != output.resolve() or not output.parent.is_dir() or output.exists()
            or output.is_relative_to(build.ROOT) or output.is_relative_to(repo.resolve())):
        raise ValueError("Select a new absolute output outside the source trees")
    source = updates.revision(build.ROOT, "HEAD")
    digest, selected = sources(wheel, lambda name: updates.git(build.ROOT, "cat-file", "blob", source + ":" + name))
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

        for path, content in panda_files(repo):
            save(path, content)
        if PANDA + "/panda.xml" not in files:
            raise ValueError("Panda XML missing from its pinned Git tree")
        for path, content in selected.items():
            save(PACKAGE + "/" + path, content)
        dest.rename(output / "fixtures")
    return dict(source_commit=source, panda_revision=PANDA_REVISION, maniskill_wheel=digest, files=files)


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
