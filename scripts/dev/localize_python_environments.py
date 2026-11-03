#!/usr/bin/env python3
"""Prepare local Python bases and rewire existing environments without downloads.

Preview is the default. Stop workers and installers before --apply. External
sources are retained. The prepare phase does not change existing venv entries;
the rewire phase requires all prepared interpreters to pass a startup check.
This tool deliberately does not update settings, model manifests or evidence.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import tempfile


UV_NAMES = ("cpython-3.11.16-linux-x86_64-gnu", "cpython-3.12.14-linux-x86_64-gnu")
CONDA_NAMES = ("alpha-seed-mujoco", "robocasa")
MARKER = ".sim-platform-local-python.json"


def safe_target(path: Path, root: Path, *, leaf_link: bool = False) -> None:
    """Reject writes through links, including apparently local alias parents."""
    path.relative_to(root)
    for part in (path, *path.parents):
        if part == root:
            return
        if part.is_symlink() and not (leaf_link and part == path):
            raise ValueError(f"Destination traverses a symlink: {part}")
    raise ValueError(f"Destination escapes root: {path}")


def digest(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as stream:
        for data in iter(lambda: stream.read(1024 * 1024), b""):
            h.update(data)
    return h.hexdigest()


def atomic_write(path: Path, data: bytes, *, expected: bytes | None = None) -> bool:
    if path.is_symlink():
        raise ValueError(f"Refusing to rewrite linked file: {path}")
    old = path.read_bytes() if path.exists() else None
    if expected is not None and old != expected:
        raise ValueError(f"File changed during migration: {path}")
    if old == data:
        return False
    mode = stat.S_IMODE(path.stat().st_mode) if old is not None else 0o644
    with tempfile.NamedTemporaryFile(dir=path.parent, prefix=".localize-", delete=False) as out:
        temporary = Path(out.name)
        out.write(data)
    try:
        temporary.chmod(mode)
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)
    return True


def replace_text(data: bytes, replacements: dict[str, str]) -> bytes:
    if b"\0" in data:
        return data
    try:
        value = data.decode("utf-8")
    except UnicodeDecodeError:
        return data
    for old, new in sorted(replacements.items(), key=lambda item: len(item[0]), reverse=True):
        value = value.replace(old, new)
    return value.encode("utf-8")


def rewrite_tree_text(destination: Path, replacements: dict[str, str]) -> int:
    changed = 0
    needles = [old.encode() for old in replacements]
    for parent, directories, files in os.walk(destination, followlinks=False):
        directories[:] = [name for name in directories if not (Path(parent) / name).is_symlink()]
        for name in files:
            path = Path(parent) / name
            if path.is_symlink() or path.suffix in {".pyc", ".pyo"}:
                continue
            # Text configuration and entry points are small; avoid loading GPU
            # libraries/weights into memory merely to discover they are binary.
            if path.stat().st_size > 16 * 1024 * 1024:
                continue
            data = path.read_bytes()
            if not any(needle in data for needle in needles):
                continue
            changed += atomic_write(path, replace_text(data, replacements), expected=data)
    return changed


def package_sources(conda_root: Path) -> list[dict]:
    packages = {}
    for name in CONDA_NAMES:
        environment = conda_root / "envs" / name
        records = sorted((environment / "conda-meta").glob("*.json"))
        if not records:
            raise ValueError(f"Conda metadata is missing: {environment}")
        for record in records:
            value = json.loads(record.read_text())
            source = Path(value["link"]["source"])
            source.resolve().relative_to((conda_root / "pkgs").resolve())
            filename = value["fn"]
            if Path(filename).name != filename:
                raise ValueError(f"Invalid package archive filename: {filename}")
            if not (source / "info" / "index.json").is_file():
                raise ValueError(f"Extracted package is missing: {source}")
            archive = source.parent / filename
            if not archive.is_file():
                raise ValueError(f"Offline package archive is missing: {archive}")
            packages[source.name] = {"source": source, "archive": archive}
    return list(packages.values())


def stage_packages(root: Path, conda_root: Path) -> int:
    target = root / ".cache" / "conda"
    safe_target(target, root)
    target.mkdir(parents=True, exist_ok=True)
    packages = package_sources(conda_root)
    urls = []
    for package in packages:
        source, archive = package["source"], package["archive"]
        destination = target / source.name
        safe_target(destination, root)
        if destination.exists():
            for name in ("index.json", "paths.json", "repodata_record.json"):
                original = source / "info" / name
                copied = destination / "info" / name
                if original.exists() and (not copied.is_file() or digest(original) != digest(copied)):
                    raise ValueError(f"Existing package cache differs: {copied}")
        else:
            shutil.copytree(source, destination, symlinks=True)
        copied_archive = target / archive.name
        safe_target(copied_archive, root)
        if copied_archive.exists():
            if digest(archive) != digest(copied_archive):
                raise ValueError(f"Existing archive differs: {copied_archive}")
        else:
            shutil.copy2(archive, copied_archive)
        metadata = source / "info" / "repodata_record.json"
        if metadata.exists():
            url = json.loads(metadata.read_text()).get("url")
            if url:
                urls.append(url)
    # Conda 26 treats a cache without this magic file as uninitialized and
    # query_all silently omits it, even if every extracted package is present.
    urls_file = target / "urls.txt"
    safe_target(urls_file, root)
    existing = urls_file.read_text().splitlines() if urls_file.exists() else []
    atomic_write(urls_file, ("\n".join(dict.fromkeys(existing + urls)) + "\n").encode())
    return len(packages)


# Run with the installed Conda Python so its own prefix replacement algorithm
# is used. For binaries, rebuilding from the cached original is essential:
# replacing an already shortened prefix with a longer one is unsafe.
RELOCATE_BINARY = r'''
import json, os, sys
from pathlib import Path
from conda.core.portability import replace_prefix
from conda.models.enums import FileMode
source, target, cache = map(Path, sys.argv[1:])
count = 0
for record in sorted((source / "conda-meta").glob("*.json")):
    info = json.loads(record.read_text())
    package = cache / Path(info["link"]["source"]).name
    for entry in info.get("paths_data", {}).get("paths", []):
        if entry.get("file_mode") != "binary" or not entry.get("prefix_placeholder"):
            continue
        relative = Path(entry["_path"])
        if relative.is_absolute() or ".." in relative.parts:
            raise ValueError(f"Invalid package path: {relative}")
        original = package / relative
        installed = source / relative
        destination = target / relative
        # copytree preserves links. A reused or unusual source environment may
        # therefore contain an intermediate directory link: never write through
        # one even when the final binary itself is a regular file.
        for parent in (destination, *destination.parents):
            if parent.is_symlink():
                raise ValueError(f"Prefix binary destination traverses a symlink: {parent}")
            if parent == target:
                break
        else:
            raise ValueError(f"Prefix binary destination escapes target: {destination}")
        if original.is_symlink() or installed.is_symlink() or destination.is_symlink():
            raise ValueError(f"Unexpected prefix-bearing symlink: {relative}")
        raw = original.read_bytes()
        expected = replace_prefix(FileMode.binary, raw, entry["prefix_placeholder"], str(source), info.get("subdir", "linux-64"))
        if installed.read_bytes() != expected:
            raise ValueError(f"Modified source binary; refusing to replace: {installed}")
        relocated = replace_prefix(FileMode.binary, raw, entry["prefix_placeholder"], str(target), info.get("subdir", "linux-64"))
        if destination.read_bytes() not in (expected, relocated):
            raise ValueError(f"Destination changed: {destination}")
        if destination.read_bytes() != relocated:
            destination.write_bytes(relocated)
            count += 1
print(json.dumps({"relocated_binary_files": count}))
'''


def run(command: list[str], *, env: dict | None = None) -> str:
    result = subprocess.run(command, text=True, capture_output=True, env=env)
    if result.returncode:
        raise RuntimeError(f"{command[0]} exited {result.returncode}:\n"
                           f"{result.stdout[-2000:]}\n{result.stderr[-4000:]}")
    return result.stdout


def python_probe(prefix: Path) -> dict:
    executable = prefix / "bin" / "python"
    if not executable.exists():
        matches = sorted((prefix / "bin").glob("python3.*"))
        executable = next((p for p in matches if re.fullmatch(r"python3\.\d+", p.name)), executable)
    script = (
        "import sys,sysconfig,json,ssl,sqlite3,zlib,ctypes; "
        "print(json.dumps({'prefix':sys.prefix,'base_prefix':sys.base_prefix,"
        "'stdlib':sysconfig.get_path('stdlib'),'executable':sys.executable}))"
    )
    data = json.loads(run([str(executable), "-I", "-B", "-c", script]))
    if Path(data["base_prefix"]).resolve() != prefix.resolve():
        raise ValueError(f"Prepared Python still uses an external base: {data}")
    Path(data["stdlib"]).resolve().relative_to(prefix.resolve())
    return data


def write_marker(destination: Path, source: Path, kind: str) -> None:
    value = {"schema": "local-python-base.v1", "source": str(source), "kind": kind}
    atomic_write(destination / MARKER, (json.dumps(value, indent=2) + "\n").encode())


def prepare(root: Path, conda_root: Path, uv_root: Path, *, reuse_prepared: bool = False) -> dict:
    report = {"cached_packages": stage_packages(root, conda_root), "interpreters": []}
    for name in UV_NAMES:
        source, destination = uv_root / name, root / ".runtimes" / "python" / name
        safe_target(destination, root)
        if not source.is_dir():
            raise ValueError(f"UV Python installation is missing: {source}")
        if not destination.exists():
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.copytree(source, destination, symlinks=True)
        elif not (destination / MARKER).exists() and not reuse_prepared:
            raise ValueError(f"Unrecognized prepared directory; inspect then use --reuse-prepared: {destination}")
        report["interpreters"].append(python_probe(destination))
        write_marker(destination, source, "uv-python-copy")
        alias_name = re.sub(r"(cpython-3\.\d+)\.\d+", r"\1", name)
        alias = destination.parent / alias_name
        safe_target(alias, root, leaf_link=True)
        if os.path.lexists(alias):
            if not alias.is_symlink() or alias.resolve() != destination.resolve():
                raise ValueError(f"Python alias conflict: {alias}")
        else:
            alias.symlink_to(name)
    environment = os.environ.copy()
    environment.update(CONDA_PKGS_DIRS=str(root / ".cache" / "conda"),
                       CONDA_REGISTER_ENVS="false", CONDA_OFFLINE="true",
                       CONDA_ALWAYS_COPY="true", PYTHONDONTWRITEBYTECODE="1")
    for name in CONDA_NAMES:
        source, destination = conda_root / "envs" / name, root / ".runtimes" / "conda" / name
        safe_target(destination, root)
        existed = destination.exists()
        if existed and not (destination / MARKER).exists() and not reuse_prepared:
            raise ValueError(f"Unrecognized prepared directory; inspect then use --reuse-prepared: {destination}")
        if not existed:
            destination.parent.mkdir(parents=True, exist_ok=True)
            if name == "alpha-seed-mujoco":
                # Conda clone would overwrite pip's installed setuptools and
                # packaging versions with stale conda-meta package versions.
                shutil.copytree(source, destination, symlinks=True)
            else:
                run([str(conda_root / "bin" / "conda"), "create", "--prefix", str(destination),
                     "--clone", str(source), "--offline", "--copy", "--no-default-packages", "--yes"],
                    env=environment)
        elif name == "robocasa" and not (destination / "conda-meta").is_dir():
            # A failed offline clone can finish copying pip files before its
            # package-cache lookup fails. Resume only the missing Conda phase.
            resume = (
                "import json,sys; from pathlib import Path; from conda.misc import explicit; "
                "records=sorted((Path(sys.argv[1])/'conda-meta').glob('*.json')); "
                "explicit([json.loads(p.read_text())['url'] for p in records],sys.argv[2])"
            )
            run([str(conda_root / "bin" / "python"), "-B", "-c", resume,
                 str(source), str(destination)], env=environment)
        if name == "alpha-seed-mujoco":
            report["alpha_binary_relocation"] = json.loads(run(
                [str(conda_root / "bin" / "python"), "-B", "-c", RELOCATE_BINARY,
                 str(source), str(destination), str(root / ".cache" / "conda")], env=environment))
        report[f"{name}_text_rewrites"] = rewrite_tree_text(destination, {str(source): str(destination)})
        report["interpreters"].append(python_probe(destination))
        write_marker(destination, source, "faithful-copy" if name == "alpha-seed-mujoco" else "conda-offline-clone")
    return report


def dynamic_rpaths(path: Path) -> list[str]:
    output = run(["readelf", "-d", str(path)])
    return re.findall(r"\((?:RUNPATH|RPATH)\).*?\[([^\]]*)\]", output)


def patch_elf_rpaths(prefix: Path, old_prefix: Path) -> list[str]:
    """Replace old absolute RPATH slots by shorter $ORIGIN paths, in place.

    This changes only a uniquely identified, NUL-terminated dynamic string. Its
    length/offset and all ELF sections stay unchanged; readelf verifies the new
    dynamic entry. Other native/debug strings are not rewritten.
    """
    changed = []
    for path in prefix.glob("lib/python*/site-packages/**/*.so*"):
        if not path.is_file() or path.is_symlink():
            continue
        with path.open("rb") as stream:
            if stream.read(4) != b"\x7fELF":
                continue
        old_rpaths = dynamic_rpaths(path)
        replacements = {}
        for old in old_rpaths:
            entries = []
            for entry in old.split(":"):
                if entry == str(old_prefix) or entry.startswith(str(old_prefix) + "/"):
                    new = prefix / Path(entry).relative_to(old_prefix)
                    entry = "$ORIGIN/" + os.path.relpath(new, path.parent)
                entries.append(entry)
            new = ":".join(entries)
            if new != old:
                replacements[old] = new
        if not replacements:
            continue
        original = path.read_bytes()
        result = original
        for old, new in replacements.items():
            before, after = old.encode() + b"\0", new.encode() + b"\0"
            if len(after) > len(before) or result.count(before) != 1:
                raise ValueError(f"RPATH needs a full ELF editor; refusing unsafe patch: {path}")
            result = result.replace(before, after + b"\0" * (len(before) - len(after)))
        atomic_write(path, result, expected=original)
        if dynamic_rpaths(path) != [replacements.get(value, value) for value in old_rpaths]:
            atomic_write(path, original, expected=result)
            raise ValueError(f"RPATH verification failed; restored destination: {path}")
        changed.append(str(path))
    return changed


def prefix_mapping(root: Path, conda_root: Path, uv_root: Path) -> dict[str, str]:
    result = {str(conda_root / "envs" / name): str(root / ".runtimes" / "conda" / name)
              for name in CONDA_NAMES}
    for name in UV_NAMES:
        for entry in (name, re.sub(r"(cpython-3\.\d+)\.\d+", r"\1", name)):
            result[str(uv_root / entry)] = str(root / ".runtimes" / "python" / entry)
    return result


def mapped_path(path: Path, mapping: dict[str, str]) -> Path:
    for old, new in sorted(mapping.items(), key=lambda item: len(item[0]), reverse=True):
        try:
            relative = path.relative_to(old)
        except ValueError:
            continue
        return Path(new) / relative
    return path


def rewire_plan(root: Path, conda_root: Path, uv_root: Path) -> list[dict]:
    mapping = prefix_mapping(root, conda_root, uv_root)
    operations = []
    cfg_files, python_links = [], []
    for tree in (root / ".venv", root / ".runtimes", root / ".cache"):
        for parent, directories, files in os.walk(tree, followlinks=False):
            directories[:] = [name for name in directories if name not in {".git", "__pycache__"}
                               and not (Path(parent) / name).is_symlink()]
            if "pyvenv.cfg" in files:
                cfg_files.append(Path(parent) / "pyvenv.cfg")
            if Path(parent).name == "bin":
                python_links.extend(Path(parent) / name for name in files if name.startswith("python"))
    for cfg in sorted(cfg_files):
        safe_target(cfg, root)
        old = cfg.read_bytes()
        new = replace_text(old, mapping)
        if old != new:
            operations.append({"kind": "text", "path": str(cfg), "before": old.decode(), "after": new.decode()})
    for path in sorted(python_links):
        if not path.is_symlink() or not re.fullmatch(r"python(?:3(?:\.\d+)?)?", path.name):
            continue
        safe_target(path, root, leaf_link=True)
        resolved = path.resolve()
        replaced = mapped_path(resolved, mapping)
        if replaced != resolved:
            operations.append({"kind": "symlink", "path": str(path), "before": os.readlink(path),
                               "after": os.path.relpath(replaced, path.parent)})
    generation = root / ".runtimes" / "generation-robocasa"
    if os.path.lexists(generation):
        safe_target(generation, root, leaf_link=True)
        if not generation.is_symlink():
            raise ValueError(f"Generation entry is not a symlink: {generation}")
        target = root / ".runtimes" / "conda" / "robocasa"
        expected = conda_root / "envs" / "robocasa"
        if generation.resolve() not in (expected.resolve(), target.resolve()):
            raise ValueError(f"Unrecognized generation environment: {generation}")
        relative = os.path.relpath(target, generation.parent)
        if os.readlink(generation) != relative:
            operations.append({"kind": "symlink", "path": str(generation),
                               "before": os.readlink(generation), "after": relative})
    return operations


def apply_rewire(root: Path, operations: list[dict]) -> None:
    # Preflight the whole set before changing any existing entry.
    for operation in operations:
        path = Path(operation["path"])
        safe_target(path, root, leaf_link=operation["kind"] == "symlink")
        if operation["kind"] == "text":
            if path.read_text() != operation["before"]:
                raise ValueError(f"Configuration changed: {path}")
        else:
            if not path.is_symlink() or os.readlink(path) != operation["before"]:
                raise ValueError(f"Link changed: {path}")
            if not (path.parent / operation["after"]).exists():
                raise ValueError(f"New link target is missing: {path}")
    for operation in operations:
        path = Path(operation["path"])
        safe_target(path, root, leaf_link=operation["kind"] == "symlink")
        if operation["kind"] == "text":
            atomic_write(path, operation["after"].encode(), expected=operation["before"].encode())
        else:
            descriptor, name = tempfile.mkstemp(dir=path.parent, prefix=".localize-link-")
            os.close(descriptor)
            temporary = Path(name)
            try:
                temporary.unlink()
                temporary.symlink_to(operation["after"])
                if not path.is_symlink() or os.readlink(path) != operation["before"]:
                    raise ValueError(f"Link changed after preflight: {path}")
                safe_target(path, root, leaf_link=True)
                temporary.replace(path)
            finally:
                temporary.unlink(missing_ok=True)


def rewire(root: Path, conda_root: Path, uv_root: Path) -> dict:
    bases = [root / ".runtimes" / "python" / name for name in UV_NAMES]
    bases += [root / ".runtimes" / "conda" / name for name in CONDA_NAMES]
    for base in bases:
        safe_target(base, root)
        python_probe(base)
    robocasa = root / ".runtimes" / "conda" / "robocasa"
    edits = {}
    for project, local in (("robocasa", "robocasa-source"), ("robosuite", "robocasa-robosuite-source")):
        destination = root / ".runtimes" / local
        if not (destination / project).is_dir():
            raise ValueError(f"Pinned editable source is missing: {destination}")
        edits[str(Path.home() / "Projects" / project)] = str(destination)
    text_changes = rewrite_tree_text(robocasa, edits)
    rpath_changes = patch_elf_rpaths(robocasa, conda_root / "envs" / "robocasa")
    operations = rewire_plan(root, conda_root, uv_root)
    apply_rewire(root, operations)
    return {"rewired_entries": operations, "editable_text_rewrites": text_changes,
            "relative_rpaths": rpath_changes}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, required=True, help="Physical project root containing runtime data")
    parser.add_argument("--apply", action="store_true", help="Apply the selected phase; default only prints the plan")
    parser.add_argument("--phase", choices=("prepare", "rewire", "all"), default="all")
    parser.add_argument("--reuse-prepared", action="store_true", help="Accept independently prepared destinations after startup checks")
    parser.add_argument("--conda-root", type=Path, default=Path.home() / "miniconda3")
    parser.add_argument("--uv-python-root", type=Path, default=Path.home() / ".local/share/uv/python")
    args = parser.parse_args()
    root = args.root.resolve()
    if not (root / ".sim-platform-root").is_file():
        raise ValueError("Project root marker is missing")
    report = {"schema": "local-python-migration.v1", "applied": args.apply, "phase": args.phase,
              "root": str(root), "prefix_mapping": prefix_mapping(root, args.conda_root, args.uv_python_root),
              "conda_strategy": {"alpha-seed-mujoco": "faithful copy; verify/rebuild prefix binaries from cached originals",
                                 "robocasa": "offline clone with copies; preserve pip files"},
              "editable_sources": {"robocasa": str(root / ".runtimes/robocasa-source"),
                                   "robosuite": str(root / ".runtimes/robocasa-robosuite-source")},
              "native_rpath_policy": "replace source RoboCasa prefix with shorter relative $ORIGIN paths; verify with readelf",
              "rewire_plan": rewire_plan(root, args.conda_root, args.uv_python_root)}
    if args.apply:
        if args.phase in ("prepare", "all"):
            report["preparation"] = prepare(root, args.conda_root, args.uv_python_root,
                                            reuse_prepared=args.reuse_prepared)
        if args.phase in ("rewire", "all"):
            report["rewire"] = rewire(root, args.conda_root, args.uv_python_root)
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
