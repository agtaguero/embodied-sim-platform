"""Prepare a standalone, single-commit Git checkout for offline regression."""

import argparse
import json
from pathlib import Path
import re
import subprocess
import tempfile

from . import build_capability_image as build


def _git(root, *args, stdout=subprocess.PIPE, **kwargs):
    env = build.local_git_env()
    env.pop("GIT_TRACE2_EVENT", None)
    env["GIT_ATTR_NOSYSTEM"] = "1"
    return subprocess.run(["git", "-C", root, *args], check=True, env=env, stdout=stdout, **kwargs).stdout


def _stage(root, commit, target):
    if not re.fullmatch("[0-9a-f]{40}", commit) or _git(root, "cat-file", "-t", commit) != b"commit\n":
        raise ValueError("Expected a full local commit SHA")
    tree = _git(root, "rev-parse", "--verify", commit + "^{tree}").decode().strip()
    objects = {commit, tree}
    files = size = 0
    entries = _git(root, "ls-tree", "--full-tree", "-rltz", tree)
    for entry in filter(None, entries.split(b"\0")):
        header, _ = entry.split(b"\t", 1)
        mode, kind, oid, length = header.decode().split()
        objects.add(oid)
        if (mode, kind) == ("040000", "tree"):
            continue
        if mode not in {"100644", "100755"} or kind != "blob" or not length.isdecimal():
            raise ValueError("Regression sources must be local regular files, without symlinks or submodules")
        files += 1
        size += int(length)

    # Explicit object IDs keep parent commits and unrelated blobs out of the pack.
    _git(target, "init", "--quiet", "--template=")
    with tempfile.TemporaryFile(dir=target.parent) as pack:
        _git(root, "pack-objects", "--stdout", input=("\n".join(sorted(objects)) + "\n").encode(), stdout=pack)
        pack.seek(0)
        _git(target, "index-pack", "--stdin", stdin=pack)

    packed = _git(target, "cat-file", "--batch-all-objects", "--batch-check=%(objectname)")
    if set(packed.decode().splitlines()) != objects:
        raise ValueError("Regression pack differs from the selected commit and its tree")
    repo = target / ".git"
    (repo / "shallow").write_text(commit + "\n")
    (repo / "HEAD").write_text(commit + "\n")
    _git(target, "read-tree", "HEAD")
    # Materialize raw blobs even when tracked attributes request EOL or ident expansion.
    (repo / "info").mkdir(exist_ok=True)
    attributes = repo / "info/attributes"
    attributes.write_text("* -text -crlf -ident -filter -working-tree-encoding\n")
    _git(target, "checkout-index", "--all")
    attributes.unlink()
    if (_git(target, "write-tree").decode().strip() != tree
            or _git(target, "--no-optional-locks", "status", "--porcelain", "--ignored")):
        raise ValueError("Regression checkout differs from the requested tree")
    return dict(commit=commit, tree=tree, files=files, bytes=size, objects=len(objects))


def prepare(root: Path, commit: str, output: Path):
    if output != output.resolve() or output.is_relative_to(root.resolve()) or not output.parent.is_dir():
        raise ValueError("Choose an absolute output outside the source checkout without symlinks")
    common = _git(root, "rev-parse", "--path-format=absolute", "--git-common-dir").decode().strip()
    if output.is_relative_to(common):
        raise ValueError("Choose an output outside the source Git directory")
    if output.exists():
        raise FileExistsError(output)
    with tempfile.TemporaryDirectory(prefix=".regression-", dir=output.parent) as temporary:
        target = Path(temporary) / "source"
        target.mkdir(mode=0o700)
        receipt = _stage(root, commit, target)
        # Reserve the name exclusively, including against a concurrent empty directory.
        output.mkdir(mode=0o700)
        try:
            target.rename(output)
        except OSError:
            output.rmdir()
            raise
    return receipt


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--commit", required=True)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args(argv)
    try:
        result = prepare(build.ROOT, args.commit, args.output)
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        parser.error(str(exc))
    print(json.dumps(result, sort_keys=True))


if __name__ == "__main__":
    main()
