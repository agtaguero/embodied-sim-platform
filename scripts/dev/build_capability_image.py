"""Build a local OCI capability image from a Git commit and hash-locked materials."""

from __future__ import annotations

import argparse
import base64
from contextlib import ExitStack
from hashlib import sha256, sha512
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import subprocess
import sys
import tempfile
from time import monotonic
from urllib.parse import unquote, urlparse

if __package__:
    from .wheel_inputs import copy_digest as copy_digest, locked_wheel_requirements, stage_local_wheel, verify_existing_wheel
else:
    from wheel_inputs import copy_digest as copy_digest, locked_wheel_requirements, stage_local_wheel, verify_existing_wheel

ROOT = Path(__file__).resolve().parents[2]
DIGEST = re.compile(r"[^\s@]+@sha256:[a-f0-9]{64}\Z")
NAME = re.compile(r"[a-z0-9][a-z0-9-]{0,62}\Z")
COMMON = ["local_platform", "config", "contracts", "scripts", "docs/validation"]
# Dockerfile wheel preparation, in-image tests, and helpers imported by the
# packaged setup and validation scripts. Other development tools stay on the
# build host, where offline_staging independently checks the builder's commit.
IMAGE_TOOLS = frozenset("scripts/dev/" + name + ".py" for name in (
    "prepare_worker_wheels", "wheel_inputs", "pilot_image_checks", "check_export_image",
    "compact_uv_cache", "isolate_runtime_environments", "create_vla_fixture",
))
HOST_VALIDATORS = (
    "scripts/validation/validate_benchmark_http.py",
    "scripts/validation/validate_media_http.py",
    "scripts/validation/validate_robocasa_replay_groups.py",
    "scripts/validation/README.md",
)
# Candidate inventories are read by the host before selecting a recipe.
REPLAY_WHEELS = "config/runtime-specs/robocasa/image-inputs/replay-linux-amd64-cp311.wheels.lock.txt"
# Only the compiled locks are used in these images. The Octo source also selects a host review.
# Keep policy-groot17/requirements.in, which setup_groot17.sh can install directly.
OCTO_REQUIREMENTS = "config/runtime-specs/policy-octo/requirements.in"
HOST_LOCK_SOURCES = (
    "config/requirements/artifacts.in",
    "config/requirements/local.in",
    "config/requirements/postgres.in",
    "config/runtime-specs/libero/requirements.in",
    "config/runtime-specs/simpler/evaluation-requirements.in",
    OCTO_REQUIREMENTS,
)
# Inputs to manual setup or draft generation only. Keep the list exact.
SITE_TEMPLATES = (
    "config/kubernetes/cluster.example.json",
    "config/kubernetes/workstation-cpu.example.json",
    "config/kubernetes/workstation-storage.example.json",
)
STANDARD_ROLES = {
    "web": "web",
    "control": "control",
    "cpu-resource": "worker-resource",
    "cpu-data": "worker-data",
    "cpu-export": "worker-lerobot-export",
}


def local_git_env():
    # Build inputs must be local. Partial clones must not fetch unselected benchmark data.
    return {
        **{key: os.environ[key] for key in ("PATH", "GIT_TRACE2_EVENT") if key in os.environ},
        "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_ALLOW_PROTOCOL": "", "GIT_NO_LAZY_FETCH": "1", "GIT_LFS_SKIP_SMUDGE": "1",
        "GIT_NO_REPLACE_OBJECTS": "1", "GIT_TERMINAL_PROMPT": "0",
    }


def git(root, *args):
    return subprocess.check_output(["git", "-C", str(root), *args], text=True, env=local_git_env()).strip()


def archive(root, commit, paths, target):
    target.mkdir(parents=True, exist_ok=True)
    omitted = [*SITE_TEMPLATES, *HOST_LOCK_SOURCES, REPLAY_WHEELS] if "config" in paths else []
    if "scripts" in paths:
        # Use the requested tree, including paths no longer in the checkout.
        tools = git(root, "ls-tree", "-rz", "--name-only", commit, "--", "scripts/dev")
        omitted.extend(name for name in tools.split("\0") if name and name not in IMAGE_TOOLS)
        omitted.extend(HOST_VALIDATORS)
    exclude = [":(top,exclude,literal)" + name for name in omitted]
    if "docs/validation" in paths:
        # The generation gates refer to historical JSON, including nested paths.
        exclude.append(":(top,exclude,glob)docs/validation/**/*.md")
    with tempfile.NamedTemporaryFile(dir=target.parent, suffix=".tar") as tar:
        subprocess.run(
            ["git", "-C", str(root), "-c", "tar.umask=0022", "archive", commit,
             "--format=tar", "--output", tar.name, "--", *paths, *exclude], check=True, env=local_git_env()
        )
        # The staging parent is private. Preserve the image worker's read and execute modes.
        subprocess.run(["tar", "--no-same-owner", "--same-permissions", "-xf", tar.name, "-C", str(target)], check=True)


def pinned(image):
    if not isinstance(image, str) or not DIGEST.fullmatch(image):
        raise ValueError("Each base image must be repository@sha256:digest")
    return image


def result_identity(details, local_id):
    """Classic image stores can report the config ID as the only BuildKit digest."""
    digest = details["containerimage.digest"]
    config_id = details.get("containerimage.config.digest")
    for value in (digest, local_id, *([config_id] if config_id is not None else [])):
        if not isinstance(value, str) or not re.fullmatch(r"sha256:[0-9a-f]{64}", value):
            raise ValueError("Invalid image identity in Docker build result")
    if config_id and local_id not in {digest, config_id}:
        raise ValueError("The Docker image differs from its build metadata")
    if digest == local_id and config_id in {None, local_id}:
        return {"schema": "sim-platform-local-image.v1", "local_id": local_id}
    return {"schema": "sim-platform-image-receipt.v1", "local_id": local_id, "manifest_digest": digest}


def source_path(name):
    if (
        not isinstance(name, str)
        or not re.fullmatch(r"[A-Za-z0-9_ /.+-]+", name)
        or name.startswith("-")
        or PurePosixPath(name).is_absolute()
        or any(p in {"", ".", ".."} or p.startswith(".") for p in name.split("/"))
    ):
        raise ValueError("Expected a canonical source path")
    return name


def registered_source(catalog, component):
    if component is None:
        return catalog["revision"], catalog.get("repository") or catalog.get("url")
    if component == "source" and "source_revision" in catalog:
        origin = urlparse(catalog.get("source_url", ""))
        if (origin.scheme != "https" or not origin.hostname or origin.username or origin.password
                or origin.query or origin.fragment):
            raise ValueError("Expected a registered HTTPS source URL")
        return catalog["source_revision"], catalog["source_url"]
    record = catalog.get("submodules", {}).get(component)
    if record is None and component == "curobo":
        record = catalog.get(component)
    if isinstance(record, dict) and "revision" in record:
        return record["revision"], record.get("repository")
    revision = catalog.get("source_revisions", {}).get(component) or catalog.get(component + "_revision")
    if not isinstance(revision, str) or component in {"asset", "assets", "runtime_assets", "checkpoint"}:
        raise ValueError("Unregistered native source component")
    return revision, None


def _check_source_space(checkout, objects, selected, target, reserve):
    """Inspect only Git object headers before writing a pack, index and worktree."""
    ids = sorted(objects)
    raw = subprocess.check_output(
        ["git", "-C", str(checkout), "cat-file", "--batch-check=%(objectname) %(objectsize)"],
        input=("\n".join(ids) + "\n").encode(), env=local_git_env(),
    )
    sizes = {}
    for line, oid in zip(raw.decode().splitlines(), ids, strict=True):
        key, size = line.split()
        if key != oid or not size.isdecimal():
            raise ValueError("Selected native source object is missing")
        sizes[key] = int(size)
    # Allow for two pack files plus checkout expansion, including repeated blob references.
    budget = 3 * sum(sizes.values()) + sum(sizes[oid] + 4096 for oid in selected) + 1024**2
    if shutil.disk_usage(target).free < reserve + budget:
        raise ValueError("Insufficient capacity for the selected Git source")


def sparse_source(checkout, commit, paths, target, *, min_free_bytes=None):
    """Keep the upstream commit and tracked index for normal native Git identity checks."""
    env = local_git_env()
    entries = subprocess.check_output(["git", "-C", str(checkout), "ls-tree", "-r", "-t", "-z", commit], env=env)
    objects = {commit}
    selected = {}
    index, omitted = bytearray(), bytearray()
    for entry in filter(None, entries.split(b"\0")):
        header, raw_path = entry.split(b"\t", 1)
        mode, kind, oid = header.decode().split()
        path = raw_path.decode()
        if kind == "tree":
            objects.add(oid)
            continue
        index.extend(entry + b"\0")
        if not any(path == p or path.startswith(p + "/") for p in paths):
            omitted.extend(raw_path + b"\0")
            continue
        if (
            mode not in {"100644", "100755"}
            or any(
                part.startswith(".") and part not in {".gitmodules", ".gitignore", ".python-version"}
                for part in PurePosixPath(path).parts
            )
            or Path(path).suffix.lower()
            in {
                ".pt",
                ".pth",
                ".bin",
                ".ckpt",
                ".safetensors",
                ".sqlite",
                ".sqlite3",
                ".db",
                ".log",
                ".pem",
                ".key",
                ".zip",
                ".tar",
                ".tarball",
                ".gz",
                ".tgz",
                ".xz",
                ".zst",
                ".bz2",
                ".7z",
                ".whl",
                ".onnx",
                ".gguf",
                ".mp4",
                ".parquet",
                ".h5",
                ".hdf5",
                ".npz",
                ".npy",
                ".pkl",
            }
        ):
            raise ValueError("Select ordinary native code files and materialize datasets and weights separately")
        objects.add(oid)
        selected[path] = oid
    if not selected or any(not any(p == s or s.startswith(p + "/") for s in selected) for p in paths):
        raise ValueError("A registered native source selection is empty")
    objects.add(git(checkout, "rev-parse", commit + "^{tree}"))
    target.mkdir(parents=True)
    if min_free_bytes is not None:
        _check_source_space(checkout, objects, selected.values(), target, min_free_bytes)
    subprocess.run(["git", "init", "--quiet", "--template=", str(target)], env=env, check=True)
    with tempfile.TemporaryFile(dir=target.parent) as pack:
        subprocess.run(
            ["git", "-C", str(checkout), "pack-objects", "--stdout"],
            input=("\n".join(sorted(objects)) + "\n").encode(),
            stdout=pack,
            env=env,
            check=True,
        )
        pack.seek(0)
        subprocess.run(
            ["git", "-C", str(target), "index-pack", "--stdin", "--fix-thin"],
            stdin=pack,
            env=env,
            stdout=subprocess.DEVNULL,
            check=True,
        )
    repo = target / ".git"
    (repo / "shallow").write_text(commit + "\n")
    (repo / "HEAD").write_text(commit + "\n")
    (repo / "info").mkdir(exist_ok=True)
    (repo / "info/sparse-checkout").write_text("".join("/" + p + "\n" for p in paths))
    git(target, "config", "core.sparseCheckout", "true")
    git(target, "config", "core.sparseCheckoutCone", "false")
    # read-tree tries to load omitted blobs. Use the original tree's modes, names
    # and IDs for the complete index, then check out only the selected paths.
    prefix = ["git", "-C", str(target)]
    subprocess.run([*prefix, "update-index", "-z", "--index-info"], input=index, env=env, check=True)
    subprocess.run([*prefix, "update-index", "--skip-worktree", "-z", "--stdin"], input=omitted, env=env, check=True)
    names = b"".join(name.encode() + b"\0" for name in sorted(selected))
    subprocess.run([*prefix, "checkout-index", "-z", "--stdin"], input=names, env=env, check=True)
    for name in selected:
        with (target / name).open("rb") as source:
            if source.read(42).startswith(b"version https://git-lfs.github.com/spec/v1"):
                raise ValueError("A selected source is an unresolved Git LFS pointer")
    # Do not write checkout-specific file times and inodes into the image index.
    if git(target, "rev-parse", "HEAD") != commit or git(
        target, "--no-optional-locks", "status", "--porcelain", "--untracked-files=no"
    ):
        raise ValueError("Native source identity did not survive sparse materialization")


def recipe_lock(descriptor, filename):
    """Some evaluators share a sibling's Debian lock within config/runtime-specs."""
    path = descriptor.parent / filename
    absolute = Path(os.path.abspath(path))
    if (Path(filename).is_absolute() or not absolute.is_relative_to(descriptor.parent.parent.absolute())
            or absolute != path.resolve() or not path.is_file()):
        raise ValueError("Expected an ordinary lock inside the runtime specifications")
    return path.read_bytes()


def system_lock(descriptor, entry, materials):
    if set(entry) != {"lock", "lock_sha256"}:
        raise ValueError("System libraries require a digest-locked package inventory")
    raw = recipe_lock(descriptor, entry["lock"])
    if sha256(raw).hexdigest() != entry["lock_sha256"]:
        raise ValueError("System package inventory differs from its declared digest")
    system_requirements(raw)
    (materials / "system.json").write_bytes(raw)
    return entry["lock_sha256"]


def system_requirements(raw):
    doc = json.loads(raw)
    if doc.get("schema") != "sim-platform-debian-packages.v1" or not doc.get("packages"):
        raise ValueError("Expected a nonempty Debian package inventory")
    for package in doc["packages"]:
        uri = urlparse(package["url"])
        if (
            uri.scheme != "https"
            or uri.hostname not in {"deb.debian.org", "security.debian.org"}
            or uri.username
            or uri.password
            or uri.query
            or uri.fragment
            or not uri.path.endswith(".deb")
            or not re.fullmatch(r"[a-f0-9]{64}", package["sha256"])
            or type(package["size"]) is not int
            or package["size"] <= 0
        ):
            raise ValueError("Invalid signed Debian package identity")
    return doc["packages"]


def linux_wheel_candidate(filename, python_version):
    """Discard other architectures and interpreters before the target's real sys_tags check."""
    parts = filename.removesuffix(".whl").split("-")
    if len(parts) not in (5, 6):
        return False
    interpreters, abis, platforms = (field.split(".") for field in parts[-3:])
    if not any(p in {"any", "linux_x86_64"} or re.fullmatch(r"manylinux(?:1|2010|2014|_\d+_\d+)_x86_64", p)
               for p in platforms):
        return False
    major, minor = map(int, python_version.split("."))
    target = f"cp{major}{minor}"
    for tag in interpreters:
        if tag == target and target in abis:
            return True
        if "abi3" in abis and re.fullmatch(r"cp3[0-9]+", tag) and major == 3 and 2 <= int(tag[3:]) <= minor:
            return True
        if "none" in abis and (tag in {target, f"py{major}"} or
                               (re.fullmatch(f"py{major}[0-9]+", tag) and int(tag[3:]) <= minor)):
            return True
    return False


def wheel_files(wheelhouse, store):
    if wheelhouse is not None and not wheelhouse.is_dir():
        raise ValueError("Missing operator wheelhouse directory")
    local = {} if wheelhouse is None else {
        p.name: p for p in wheelhouse.glob("*.whl") if not p.is_symlink() and p.is_file()
    }
    return local, store.wheels if store is not None else {}


def wheel_matches(requirements, filenames, linux_python):
    wheels = {}
    for filename in sorted(filenames):
        if linux_python and not linux_wheel_candidate(filename, linux_python):
            continue
        fields = filename.split("-")
        if len(fields) >= 5:
            name = re.sub(r"[-_.]+", "-", fields[0]).lower()
            wheels.setdefault((name, fields[1]), []).append(filename)
    for line in requirements:
        spec, *hashes = line.split()
        name, version = spec.split("==", 1)
        key = (re.sub(r"[-_.]+", "-", name.partition("[")[0]).lower(), version)
        accepted = {item.removeprefix("--hash=sha256:") for item in hashes}
        yield spec, accepted, wheels.get(key, [])


def stage_wheels(wheelhouse, requirements, destination, *, require_all=True, linux_python=None, store=None):
    """Select from sealed releases and any additional operator-provided wheelhouse."""
    local, sealed = wheel_files(wheelhouse, store)
    selected = {}
    for spec, accepted, names in wheel_matches(requirements, local.keys() | sealed.keys(), linux_python):
        found = False
        for filename in names:
            checksum = sealed.get(filename)
            if checksum in accepted:
                path = store.blob(checksum)
                digest = stage_local_wheel(path, destination / filename, {checksum})
                if digest is None:
                    raise ValueError("Catalog wheel differs from its pinned bytes: " + filename)
            elif filename in local:
                digest = stage_local_wheel(local[filename], destination / filename, accepted)
            else:
                continue
            if digest is not None:
                selected[filename] = digest
                found = True
        if require_all and not found:
            suffix = f" (Linux amd64, CPython {linux_python})" if linux_python else ""
            raise ValueError("Missing hash-verified wheel for " + spec + suffix)
    return selected


def platform_requirements(locks, capability):
    """Derive install groups from the committed locks, without inspecting installed packages."""
    return platform_groups(lambda name: (locks / name).read_bytes(), capability)


def platform_groups(read, capability):
    """Apply the same grouping to Git blobs and to the archived build context."""
    def load(filename):
        return locked_wheel_requirements(read(filename))

    def keyed(lines):
        result = {}
        for line in lines:
            name = re.sub(r"[-_.]+", "-", line.split("==", 1)[0].partition("[")[0]).lower()
            if name in result:
                raise ValueError("Duplicate platform requirement: " + name)
            result[name] = " ".join(line.split())
        return result

    local = load("local.lock.txt")
    if capability not in {"control", "cpu-resource", "cpu-data", "cpu-export", "native"}:
        raise ValueError("Unknown Python platform capability")
    packages = keyed(local)
    roles = json.loads(read("platform-roles.json"))
    if (
        not isinstance(roles, dict) or set(roles) != {"runtime", "resource", "development"}
        or any(not isinstance(names, list) or not names or not all(isinstance(n, str) for n in names)
               for names in roles.values())
        or sorted(n for names in roles.values() for n in names) != sorted(packages)
    ):
        raise ValueError("Assign every local.lock.txt package to exactly one platform group")
    groups = {"runtime": [packages[name] for name in sorted(roles["runtime"])]}
    if capability == "control":
        extra = keyed(load("postgres.lock.txt") + load("artifacts.lock.txt"))
        for name in packages.keys() & extra.keys():
            if name not in roles["runtime"] or packages[name] != extra[name]:
                raise ValueError("Conflicting control requirement: " + name)
            del extra[name]
        groups["control"] = [extra[name] for name in sorted(extra)]
    elif capability in {"cpu-resource", "native"}:
        groups["resource"] = [packages[name] for name in sorted(roles["resource"])]
    elif capability == "cpu-export":
        # The reader has its own interpreter and may pin different versions.
        groups["export"] = load("lerobot-export.lock.txt")
    return groups


def group_lock(lines):
    return ("\n".join(lines) + "\n").encode()


def platform_wheels(context, capability, wheelhouse, *, offline=False, store=None):
    """Stage each role's locked wheels and the exact inputs to the standard image stages."""
    if offline and wheelhouse is None and store is None:
        raise ValueError("Offline Python builds require --wheelhouse")
    groups = platform_requirements(context / "config/requirements", capability)
    staged = {}
    for group, lines in groups.items():
        directory = context / "platform-materials" / group
        directory.mkdir(parents=True)
        (directory.parent / (group + ".lock.txt")).write_bytes(group_lock(lines))
        version = "3.11" if group == "export" else "3.10"
        staged[group] = {} if wheelhouse is None and store is None else stage_wheels(
            wheelhouse, lines, directory, require_all=offline, linux_python=version if offline else None, store=store
        )
    return staged


def stage_cached_package(source, destination, checksum, digest, size=None, *, object_sha256=None):
    """Copy an ordinary local release once, verifying the bytes actually staged."""
    if not source.is_file():
        return False
    if source.absolute() != source.resolve() or (size is not None and source.stat().st_size != size):
        raise ValueError("Invalid local release file: " + source.name)
    destination.parent.mkdir(parents=True, exist_ok=True)
    content = sha256() if object_sha256 else None
    with source.open("rb") as reader, destination.open("xb") as writer:
        for block in iter(lambda: reader.read(1024 * 1024), b""):
            digest.update(block)
            if content:
                content.update(block)
            writer.write(block)
    if (digest.hexdigest() != checksum or (size is not None and destination.stat().st_size != size)
            or (content and content.hexdigest() != object_sha256)):
        raise ValueError("Local release differs from its locked digest: " + source.name)
    return True


def npm_linux_amd64(row):
    """Account for npm's platform-specific optional packages in the Linux x64 lock."""
    for field, target in (("os", "linux"), ("cpu", "x64")):
        values = row.get(field, [])
        if not isinstance(values, list) or not all(isinstance(v, str) and v for v in values):
            raise ValueError("Unrecognized npm platform selector: " + field)
        allowed = {v for v in values if not v.startswith("!")}
        if "!" + target in values or (allowed and not {target, "any"} & allowed):
            return False
    return True


def npm_requirements(lock, *, offline):
    for key, row in lock["packages"].items():
        if not key or (offline and row.get("optional") is True and not npm_linux_amd64(row)):
            continue
        if not row.get("resolved"):
            if offline:
                raise ValueError("Missing pinned npm source: " + key)
            continue
        url = urlparse(row["resolved"])
        value = re.fullmatch(r"sha512-([A-Za-z0-9+/]{86}==)", row.get("integrity", ""))
        if url.scheme != "https" or url.netloc != "registry.npmjs.org" or value is None:
            raise ValueError("A staged npm release needs a public registry URL and pinned SHA-512")
        checksum = base64.b64decode(value[1], validate=True).hex()
        yield key, checksum


def web_packages(context, cache, *, offline=False, store=None):
    destination = context / "config/kubernetes/images/locked-npm"
    destination.mkdir(parents=True)
    if cache is None and store is None:
        if offline:
            raise ValueError("Offline Web builds require --npm-cache")
        return []
    if cache is not None and not cache.is_dir():
        raise ValueError("Missing operator npm cache directory")
    lock = json.loads((context / "apps/web/package-lock.json").read_bytes())
    kept = set()
    for key, checksum in npm_requirements(lock, offline=offline):
        relative = Path("sha512", checksum[:2], checksum[2:4], checksum[4:])
        if checksum in kept:
            continue
        obj = store.npm.get(checksum) if store else None
        source = store.blob(obj) if obj else (cache / "_cacache/content-v2" / relative if cache else None)
        if source and stage_cached_package(source, destination / relative, checksum, sha512(), object_sha256=obj):
            kept.add(checksum)
        if offline and checksum not in kept:
            raise ValueError("Missing hash-verified npm tarball for " + key)
    return sorted(kept)


def debian_packages(materials, cache, *, offline=False, store=None):
    """Keep simulator-only libraries out of the common Python and driver layers."""
    checksums = _debian_layer(materials, cache, offline=offline, store=store)
    renderer = materials / "renderer"
    if renderer.is_dir():
        checksums.extend(_debian_layer(renderer, cache, offline=True, store=store))
    if len(checksums) != len(set(checksums)):
        raise ValueError("Duplicate Debian package across image layers")
    return sorted(checksums)


def _debian_layer(materials, cache, *, offline, store):
    destination = materials / "debs"
    destination.mkdir()
    system = json.loads((materials / "system.json").read_bytes())
    if cache is None and store is None:
        if offline and system.get("packages"):
            raise ValueError("Offline system dependencies require --deb-cache")
        return []
    if cache is not None and not cache.is_dir():
        raise ValueError("Missing operator Debian archive directory")
    kept = []
    for row in system.get("packages", []):
        checksum = row["sha256"]
        name = unquote(PurePosixPath(urlparse(row["url"]).path).name)
        if not re.fullmatch(r"[A-Za-z0-9.+_~%-]+\.deb", name):
            raise ValueError("Invalid Debian archive basename")
        if store and checksum in store.debs:
            sources = [store.blob(checksum)]
        else:
            sources = [cache / (checksum + ".deb"), cache / name] if cache else []
        for source in sources:
            if stage_cached_package(source, destination / (checksum + ".deb"), checksum, sha256(), row["size"]):
                kept.append(checksum)
                break
        else:
            if offline:
                raise ValueError("Missing hash-verified Debian package: " + name)
    return kept


def mimicgen_contract(context, runtime, locked):
    return mimicgen_inputs(lambda name: (context / name).read_bytes(), runtime, locked)


def mimicgen_inputs(read, runtime, locked):
    directory = "config/runtime-specs/robocasa/"
    contract = json.loads(read(directory + "mimicgen-image-compatibility.json"))
    task = read("config/generation/robocasa-mimicgen-tasks/OpenFridgeDrawer.json")
    published = read(directory + "mimicgen-packages.lock")
    wheels = read(directory + "mimicgen-linux-amd64-cp311-cu126.lock.txt")
    if (runtime.get("compatibility") != contract["recipe_id"] or runtime["name"] != "generation-robocasa-mimicgen"
            or runtime.get("catalog_id") != runtime["name"] or runtime["version"] != "3.11"
            or sha256(task).hexdigest() != contract["task_definition_sha256"]
            or sha256(published).hexdigest() != contract["published_lock_sha256"]
            or sha256(wheels).hexdigest() != contract["wheel_lock_sha256"]):
        raise ValueError("MimicGen compatibility requires its enrolled recipe, interpreter and package lock")
    if not re.fullmatch("[0-9a-f]{64}", contract.get("source_inventory_sha256", "")):
        raise ValueError("Expected a committed MimicGen source inventory digest")
    binding = json.loads(task)["runtime"]
    if binding["recipe_id"] != contract["recipe_id"] or set(binding["sources"]) != set(contract["source_versions"]):
        raise ValueError("MimicGen task requires its four frozen source repositories")
    def versions(lines):
        pairs = [line.split()[0].split("==") for line in lines if line.strip() and not line.startswith("#")]
        values = {re.sub("[-_.]+", "-", name).lower(): version for name, version in pairs}
        if len(values) != len(pairs):
            raise ValueError("Duplicate distribution in the MimicGen package lock")
        return values
    packages = versions(published.decode().splitlines())
    if versions(locked) != packages or sorted(locked_wheel_requirements(wheels)) != sorted(locked):
        raise ValueError("Hashed MimicGen wheels differ from the complete registered package set")
    return {
        "recipe_id": binding["recipe_id"], "sources": binding["sources"],
        "source_inventory_sha256": contract["source_inventory_sha256"],
        "packages": {**packages, **contract["source_versions"]},
        "pip_check": sorted(
            f"robomimic {contract['source_versions']['robomimic']} has requirement {name}=={wanted}, "
            f"but you have {name} {packages[name]}." for name, wanted in contract["robomimic_requirements"].items()
        ),
    }


def source_repository(name, revision, directory, store):
    if store and (name, revision) in store.packs:
        return store.repository(name, revision)
    if directory is None:
        raise ValueError(f"Missing catalog source pack for {name}@{revision}")
    checkout = directory.resolve(strict=True) / name
    if checkout != checkout.resolve() or not checkout.is_dir():
        raise ValueError("Missing or indirect native repository: " + name)
    bare = git(checkout, "rev-parse", "--is-bare-repository") == "true"
    root = git(checkout, "rev-parse", "--absolute-git-dir" if bare else "--show-toplevel")
    if Path(root).resolve() != checkout:
        raise ValueError("Expected the exact native repository root: " + name)
    if store:
        store.external.add((name, revision))
    return checkout


def verify_mimicgen_sources(contract, rows):
    """Bind dynamic Git path selection to a reviewed, commit-local inventory."""
    raw = json.dumps(rows, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode()
    if not isinstance(rows, list) or sha256(raw).hexdigest() != contract["source_inventory_sha256"]:
        raise ValueError("MimicGen source revisions or selected files differ from the registered inventory")


def stage_mimicgen_sources(contract, directory, materials, *, store=None, min_free_bytes=None):
    if directory is None and store is None:
        raise ValueError("MimicGen needs the registered native source directory")
    rows = []
    for module, source in sorted(contract["sources"].items()):
        name = source_path(source["directory"])
        revision = source["revision"]
        checkout = source_repository(name, revision, directory, store)
        if git(checkout, "rev-parse", "--verify", revision + "^{commit}") != revision:
            raise ValueError("MimicGen source commit differs")
        names = git(checkout, "ls-tree", "-r", "--name-only", revision).splitlines()
        packaging = {"setup.py", "pyproject.toml", "README.md", "LICENSE", "MANIFEST.in", "requirements.txt"}
        paths = [p for p in names if p in packaging or (
            p.startswith(module + "/") and "assets" not in PurePosixPath(p).parts and
            (p.endswith(".py") or (p.endswith((".json", ".yaml", ".yml")) and
             any(part in {"config", "configs", "templates"} for part in PurePosixPath(p).parts))))]
        if "setup.py" not in paths or module + "/__init__.py" not in paths:
            raise ValueError("MimicGen source lacks its registered package entry points")
        sparse_source(checkout, revision, paths, materials / "sources" / name, min_free_bytes=min_free_bytes)
        rows.append({"name": name, "destination": name, "catalog": "robocasa",
                     "component": module, "commit": revision, "paths": paths})
    verify_mimicgen_sources(contract, rows)
    return rows


def vendor_inventory(content, lines, python_version):
    """Bind exact upstream filenames to the installer's distribution versions."""
    requirements = {}
    for line in lines:
        spec, *hashes = line.split()
        package, version = spec.split("==")
        requirements[package] = (version, hashes)
    items = json.loads(content)
    if not isinstance(items, list) or not items:
        raise ValueError("Expected a nonempty list of vendor wheels")
    result = {}
    for item in items:
        if not isinstance(item, dict) or set(item) != {"package", "version", "url", "sha256", "size_bytes"}:
            raise ValueError("Invalid vendor wheel registration")
        package, version, checksum = item["package"], item["version"], item["sha256"]
        url = urlparse(item["url"])
        filename = unquote(url.path.rsplit("/", 1)[-1])
        parts = filename.removesuffix(".whl").split("-")
        if (package in result or requirements.get(package) != (version, ["--hash=sha256:" + checksum])
                or type(item["size_bytes"]) is not int or item["size_bytes"] <= 0
                or url.scheme != "https" or not url.hostname or url.username or url.password
                or url.query or url.fragment or url.params
                or not re.fullmatch(r"[a-zA-Z0-9_.+-]+\.whl", filename) or len(parts) != 5
                or parts[0].replace("_", "-").lower() != package
                or not linux_wheel_candidate(filename, python_version)):
            raise ValueError("Vendor filename, ABI or digest differs from the runtime lock")
        # FlashAttention encodes the CUDA/Torch build in the release filename.
        # pip resolves by the version in dist-info. Retain the upstream bytes and name in the receipt.
        if parts[1] != version:
            if "+" in version or not re.fullmatch(re.escape(version) + r"\+[a-zA-Z0-9_.]+", parts[1]):
                raise ValueError("Vendor wheel differs from the locked version")
            parts[1] = version
        result[package] = {**item, "filename": filename, "install_as": "-".join(parts) + ".whl"}
    return result


def verify_vendor_metadata(path, entry):
    from email.parser import BytesParser
    from zipfile import BadZipFile, ZipFile

    name, version, interpreter, abi, platform = entry["install_as"].removesuffix(".whl").split("-")
    directory = name + "-" + version + ".dist-info/"
    try:
        with ZipFile(path) as archive:
            def header(field):
                rows = [r for r in archive.infolist() if r.filename.endswith(".dist-info/" + field)]
                if len(rows) != 1 or rows[0].filename != directory + field or rows[0].file_size > 1024**2:
                    raise ValueError("Vendor wheel requires a unique matching dist-info/" + field)
                return BytesParser().parsebytes(archive.read(rows[0]), headersonly=True)

            metadata, wheel = header("METADATA"), header("WHEEL")
    except BadZipFile as exc:
        raise ValueError("Expected an intact vendor wheel") from exc
    if (len(metadata.get_all("Name", [])) != 1 or metadata["Name"].lower().replace("_", "-") != entry["package"]
            or metadata.get_all("Version") != [entry["version"]]
            or "-".join((interpreter, abi, platform)) not in wheel.get_all("Tag", [])):
        raise ValueError("Vendor wheel metadata differs from its registered name, version or ABI")


def stage_vendor_wheels(descriptor, runtime, lines, wheelhouse, destination, *, store=None):
    entry = runtime["vendor_wheels"]
    content = recipe_lock(descriptor, entry["lock"])
    if set(entry) != {"lock", "lock_sha256"} or sha256(content).hexdigest() != entry["lock_sha256"]:
        raise ValueError("Vendor wheel inventory differs from its declared digest")
    registered = vendor_inventory(content, lines, runtime["version"])
    if wheelhouse is None and store is None:
        raise ValueError("Vendor binaries require the original pinned files in --wheelhouse")
    # Install names exist only in a private staging area. No new archive is built.
    local, sealed = wheel_files(wheelhouse, store)
    with tempfile.TemporaryDirectory(dir=destination) as directory:
        for pin in registered.values():
            name, digest = pin["filename"], pin["sha256"]
            path = store.blob(digest) if sealed.get(name) == digest else local.get(name)
            staged = Path(directory) / pin["install_as"]
            if (not path or path.stat().st_size != pin["size_bytes"]
                    or not stage_local_wheel(path, staged, {digest})):
                raise ValueError("Missing or altered pinned vendor wheel: " + name)
            verify_vendor_metadata(staged, pin)
        for pin in registered.values():
            name = pin["install_as"]
            try:
                os.link(Path(directory) / name, destination / name)
            except FileExistsError:
                verify_existing_wheel(destination / name, pin["sha256"])
    return registered


def native_source_record(source, read):
    """Resolve the source identity from one archived commit for staging and promotion."""
    if (
        not {"family", "checkout", "name", "paths"}
        <= set(source)
        <= {"family", "checkout", "name", "paths", "component", "destination", "protocol"}
        # Keep build-only catalogs separate from runtime source.json files that bind native qualifications.
        or not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,62}(?:/image-inputs)?", source["family"])
        or not NAME.fullmatch(source["name"])
        or not isinstance(source["paths"], list)
    ):
        raise ValueError("Invalid native source description")
    family = source["family"]
    files = {}
    if "protocol" in source:
        protocol = source_path(source["protocol"])
        if "/" in protocol or "/" in family or "component" in source:
            raise ValueError("Select one registered root source from the evaluation protocol")
        definition = json.loads(read("config/evaluation-protocols/" + protocol + ".json"))
        registered = [r for r in definition["sources"] if r["id"] == family]
        if len(registered) != 1 or not registered[0]["repository"].startswith("https://"):
            raise ValueError("Native source is absent from the frozen upstream protocol")
        trusted = registered[0]
        files = {item["path"]: item["sha256"] for item in trusted["files"]}
        if set(source["paths"]) - files.keys():
            raise ValueError("Choose only native source files frozen by the evaluation protocol")
    else:
        trusted = json.loads(read("config/runtime-specs/" + family + "/source.json"))
    commit, origin = registered_source(trusted, source.get("component"))
    # Retain the upstream ignore rules and submodule metadata for editable checkouts.
    paths = [p if p in (".gitignore", ".gitmodules") else source_path(p) for p in source["paths"]]
    if not paths or not re.fullmatch(r"[a-f0-9]{40}", commit):
        raise ValueError("Native sources require a registered commit and explicit checkout paths")
    return {
        "name": source["name"],
        "destination": source_path(source.get("destination", source["name"])),
        "catalog": family,
        "component": source.get("component"),
        "repository": origin,
        "commit": commit,
        "paths": paths,
    }, files


def stage_registered_sources(sources, read, directory, materials, *, store=None, min_free_bytes=None):
    records = []
    for source in sources:
        record, expected_files = native_source_record(source, read)
        commit, paths = record["commit"], record["paths"]
        name = source_path(source["checkout"])
        checkout = source_repository(name, commit, directory, store)
        if git(checkout, "rev-parse", "--verify", commit + "^{commit}") != commit:
            raise ValueError("Native source commit is absent")
        destination = record["destination"]
        target = materials / "sources" / destination
        parent = next((p for p in target.parents
                       if p.is_relative_to(materials / "sources") and (p / ".git").is_dir()), None)
        if parent is not None:
            nested = git(parent, "ls-tree", "HEAD", "--", target.relative_to(parent).as_posix()).split("\t", 1)[0]
            if nested != "160000 commit " + commit:
                raise ValueError("Native submodule differs from its parent's registered gitlink")
        elif "/" in destination and "component" in source:
            raise ValueError("Build the registered parent repository before its submodule")
        if target.exists():
            raise ValueError("Duplicate native source destination")
        sparse_source(checkout, commit, paths, target, min_free_bytes=min_free_bytes)
        if "protocol" in source and any(sha256((target / path).read_bytes()).hexdigest() != expected_files[path]
                                        for path in paths):
            raise ValueError("Native source content differs from the registered evaluation protocol")
        records.append(record)
    return records


def editable_checkout(package):
    """A checkout identifies a Git tree. A workspace member installs a directory within that tree."""
    required = {"directory", "distribution", "version"}
    if (not isinstance(package, dict) or not required <= package.keys() <= required | {"checkout", "layout"}
            or "layout" in package and (package["layout"] != "flat" or "checkout" not in package)
            or not all(isinstance(value, str) for value in package.values())):
        raise ValueError("Expected an editable project declaration")
    checkout = package.get("checkout", package["directory"])
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,62}(?:/[A-Za-z0-9][A-Za-z0-9_-]*)*", checkout):
        raise ValueError("Expected a registered editable checkout")
    if "checkout" in package and not re.fullmatch(re.escape(checkout) + r"(?:/[A-Za-z0-9][A-Za-z0-9_-]*)+",
                                                  package["directory"]):
        raise ValueError("Expected an editable member below the registered checkout")
    return checkout


def editable_packages(runtime):
    """Preserve ordering across repositories, registered submodules and in-tree projects."""
    if "editable_source" in runtime and "editable_sources" in runtime:
        raise ValueError("Specify one editable source list")
    if "editable_source" in runtime:
        sources = [runtime["editable_source"]]
    elif "editable_sources" in runtime:
        sources = runtime["editable_sources"]
    else:
        return []
    if not isinstance(sources, list) or not sources or "compatibility" in runtime:
        raise ValueError("Expected registered editable packages outside of compatibility mode")
    seen_paths, seen_names = set(), set()
    for package in sources:
        editable_checkout(package)
        if (not NAME.fullmatch(package["distribution"])
                or not re.fullmatch(r"[0-9]+(?:\.[0-9]+)+(?:\.post[0-9]+\.dev[0-9]+)?", package["version"])
                or package["directory"] in seen_paths or package["distribution"] in seen_names):
            raise ValueError("An editable runtime package needs a unique source and exact distribution version")
        seen_paths.add(package["directory"])
        seen_names.add(package["distribution"])
    return sources


def editable_settings(runtime):
    if not editable_packages(runtime):
        return {}
    key = "editable_sources" if "editable_sources" in runtime else "editable_source"
    return {key: runtime[key]}


def editable_owner(records, package):
    directory = editable_checkout(package)
    owners = [row for row in records if row["destination"] == directory]
    if len(owners) != 1:
        raise ValueError("Editable package needs exactly one registered source checkout")
    record, = owners
    if "/" in directory:
        editable_parent(records, directory)
    if "checkout" in package:
        member = package["directory"]
        if any(row["destination"].startswith(directory + "/") and
               (member == row["destination"] or member.startswith(row["destination"] + "/")) for row in records):
            raise ValueError("Editable member crosses another checkout")
        prefix = member[len(directory) + 1:] + "/"
        module = package["distribution"].replace("-", "_")
        files = [prefix + "pyproject.toml"]
        if package.get("layout") == "flat":
            files.extend([prefix + "setup.py", prefix + module + "/__init__.py"])
        else:
            files.append(prefix + "src/" + module + "/__init__.py")
        if not all(any(name == p or name.startswith(p + "/") for p in record["paths"]) for name in files):
            raise ValueError("Select the workspace member's pyproject.toml and source module")
        return record, files
    installers = sorted({"setup.py", "pyproject.toml"}.intersection(record["paths"]))
    if not installers:
        raise ValueError("Editable package needs a selected installer from the pinned source checkout")
    return record, installers


def editable_parent(records, directory):
    """Use the nearest registered checkout, retaining the full gitlink path within it."""
    for parent in PurePosixPath(directory).parents:
        owners = [row for row in records if row["destination"] == parent.as_posix()]
        if owners:
            if len(owners) != 1 or ".gitmodules" not in owners[0]["paths"]:
                break
            return owners[0], directory[len(parent.as_posix()) + 1:]
    raise ValueError("Editable submodule needs a unique registered parent with .gitmodules")


def verify_editable_files(checkout, commit, files):
    if (checkout.absolute() != checkout.resolve() or not (checkout / ".git").is_dir()
            or (checkout / ".git").is_symlink() or git(checkout, "rev-parse", "HEAD") != commit):
        raise ValueError("Expected an editable checkout at the selected commit")
    for name in files:
        file = checkout / name
        if file.absolute() != file.resolve() or not file.is_file():
            raise ValueError("Missing regular editable project file: " + name)
        obj = git(checkout, "hash-object", "--no-filters", "--", name)
        expected = git(checkout, "ls-tree", commit, "--", name).split("\t", 1)[0]
        if expected not in {"100644 blob " + obj, "100755 blob " + obj}:
            raise ValueError("Editable file differs from the registered tree: " + name)


def bind_editable(sources, records, package):
    record, member_files = editable_owner(records, package)
    directory = record["destination"]
    checkout = sources / directory
    verify_editable_files(checkout, record["commit"], member_files)
    project = sources / package["directory"]
    if (project.absolute() != project.resolve() or not project.is_dir()
            or Path(git(project, "rev-parse", "--show-toplevel")) != checkout.resolve()):
        raise ValueError("Workspace member is not inside the registered checkout")
    repository = record["repository"]
    if "/" in directory:
        parent, module = editable_parent(records, directory)
        root = sources / parent["destination"]
        verify_editable_files(root, parent["commit"], [".gitmodules"])
        if (Path(git(checkout.parent, "rev-parse", "--show-toplevel")) != root.resolve()
                or git(root, "ls-tree", parent["commit"], "--", module).split("\t", 1)[0]
                != "160000 commit " + record["commit"]):
            raise ValueError("Editable submodule must match its selected parent gitlink")
        options = ("config", "--no-includes", "--blob", parent["commit"] + ":.gitmodules", "--get-all")
        name = "submodule." + module
        registered = git(root, *options, name + ".url")
        if (git(root, *options, name + ".path") != module or "\n" in registered
                or (repository and registered != repository)):
            raise ValueError("Editable submodule differs from its parent's recorded path or origin")
        repository = registered
    origin = urlparse(repository or "")
    if (origin.scheme != "https" or not origin.hostname or origin.username or origin.password
            or origin.query or origin.fragment):
        raise ValueError("An editable package requires a registered credential-free HTTPS origin")
    git(checkout, "config", "remote.origin.url", repository)


def runtime_environment(runtime):
    """Fields shared by the installed runtime layer and its build receipt."""
    if "resolve_after_editables" in runtime and (
        runtime["resolve_after_editables"] is not True or not editable_packages(runtime)
    ):
        raise ValueError("Late dependency resolution requires a pinned editable provider")
    keys = ("name", "version", "python", "lock_sha256", "imports", "pytorch_channel", "install_ffmpeg_tool",
            "resolve_after_editables")
    return {key: runtime[key] for key in keys if key in runtime}


def stage_backend(descriptor, spec, context, wheelhouse, store):
    """Keep the editable build tools separate from the permanent interpreter wheel inventory."""
    if __package__:
        from . import openpi_recipe
    else:
        import openpi_recipe
    raw = recipe_lock(descriptor, spec["backend_wheels"]["lock"])
    expected = openpi_recipe.backend(spec, lambda path: (context / path).read_bytes(), raw)
    destination = context / "native-materials/backend"
    destination.mkdir()
    staged = stage_wheels(wheelhouse, locked_wheel_requirements(raw), destination,
                          linux_python=spec["runtimes"][0]["version"], store=store)
    if staged != expected["wheels"]:
        raise ValueError("Editable backend wheel filenames or content differ from the tool lock")
    (destination / "requirements.txt").write_bytes(raw)
    return expected


def locked_build_inputs(spec):
    """Read role-specific auxiliary inputs without inferring anything from a workstation."""
    if "build_inputs" not in spec:
        return []
    if __package__:
        from .image_materials import build_input_name
    else:
        from image_materials import build_input_name
    items = spec["build_inputs"]
    if not isinstance(items, list) or not items:
        raise ValueError("Expected nonempty build input list")
    names, digests = set(), set()
    for row in items:
        if (not isinstance(row, dict) or set(row) != {"filename", "sha256", "bytes"}
                or not build_input_name(row["filename"]) or row["filename"] in names
                or not isinstance(row["sha256"], str) or not re.fullmatch("[0-9a-f]{64}", row["sha256"])
                or row["sha256"] in digests or type(row["bytes"]) is not int or row["bytes"] <= 0):
            raise ValueError("Invalid or duplicate build input")
        names.add(row["filename"])
        digests.add(row["sha256"])
    return items


def verify_build_inputs(spec, store):
    items = locked_build_inputs(spec)
    for row in items:
        if store is None or not store.indexes_build_input(row):
            raise ValueError("Missing registered build input: " + row["filename"])
        with store.blob(row["sha256"]).open("rb") as stream:
            if copy_digest(stream) != row["sha256"]:
                raise ValueError("Build input digest mismatch: " + row["filename"])
    return items


def native_materials(descriptor, context, *, source_directory=None, wheelhouse=None, offline=False, store=None,
                     min_free_bytes=None):
    spec = json.loads(descriptor.read_text())
    if (
        not {"schema", "base_image", "runtimes", "sources"}
        <= set(spec)
        <= {"schema", "base_image", "runtimes", "sources", "system_packages", "runtime_python_image",
            "build_inputs", "backend_wheels", "openpi_fork", "robocasa_simulation", "renderer_packages"}
        or spec["schema"] != "sim-platform-runtime-build.v1"
        or not isinstance(spec["runtimes"], list)
        or not spec["runtimes"]
    ):
        raise ValueError("Unsupported native runtime build")
    materials = context / "native-materials"
    materials.mkdir()
    inventory = {"runtimes": [], "sources": [], "catalog_bindings": {}}
    if "build_inputs" in spec:
        inventory["build_inputs"] = verify_build_inputs(spec, store)
    if __package__:
        from . import maniskill_physics
    else:
        import maniskill_physics
    if descriptor in {context / maniskill_physics.GENERATION, context / maniskill_physics.EVALUATION}:
        inventory["physx_library"] = maniskill_physics.stage(
            store, materials, inventory.get("build_inputs", []), lambda name: (context / name).read_bytes()
        )
    environments = []
    (materials / "wheels").mkdir()
    if "runtime_python_image" in spec:
        inventory["runtime_python_image"] = pinned(spec["runtime_python_image"])
    if "system_packages" in spec:
        inventory["system_sha256"] = system_lock(descriptor, spec["system_packages"], materials)
    else:
        (materials / "system.json").write_text("{}\n")
    if "renderer_packages" in spec:
        if descriptor != context / "config/runtime-specs/robodojo/evaluation-image-build.json":
            raise ValueError("Only the RoboDojo simulator builds a renderer layer")
        renderer = materials / "renderer"
        renderer.mkdir()
        inventory["renderer_sha256"] = system_lock(descriptor, spec["renderer_packages"], renderer)
    if "backend_wheels" in spec:
        inventory["backend_wheels"] = stage_backend(descriptor, spec, context, wheelhouse, store)
    for runtime in spec["runtimes"]:
        required = {"name", "python", "version", "lock", "lock_sha256", "imports"}
        if (
            not required <= set(runtime) <= required | {
                "catalog_id", "pytorch_channel", "install_ffmpeg_tool", "compatibility", "editable_source",
                "editable_sources", "vendor_wheels", "resolve_after_editables",
            }
            or not NAME.fullmatch(runtime["name"])
        ):
            raise ValueError("Invalid native environment description")
        if "catalog_id" in runtime:
            key = runtime["catalog_id"]
            if not NAME.fullmatch(key) or key in inventory["catalog_bindings"]:
                raise ValueError("Duplicate or invalid image runtime binding")
            inventory["catalog_bindings"][key] = runtime["name"]
        if (
            not PurePosixPath(runtime["python"]).is_absolute()
            or ".." in PurePosixPath(runtime["python"]).parts
            or not re.fullmatch(r"3\.\d+", runtime["version"])
            or not runtime["imports"]
            or any(
                not isinstance(m, str) or any(not p.isidentifier() for p in m.split(".")) for m in runtime["imports"]
            )
        ):
            raise ValueError("Invalid image interpreter or runtime import check")
        content = recipe_lock(descriptor, runtime["lock"])
        if sha256(content).hexdigest() != runtime["lock_sha256"]:
            raise ValueError("Native environment lock differs from its declared digest")
        # Only ordinary exact pins and their approved hashes enter the dependency layer.
        # Source packages and CUDA runtimes can also be built upstream into a pinned base.
        lines = locked_wheel_requirements(content)
        entry = runtime_environment(runtime)
        if entry.get("resolve_after_editables"):
            names = {re.sub("[-_.]+", "-", line.split("==")[0].partition("[")[0].lower()) for line in lines}
            providers = {re.sub("[-_.]+", "-", pkg["distribution"].lower()) for pkg in editable_packages(runtime)}
            if names & providers:
                raise ValueError("An editable dependency cannot also be selected as a wheel")
        if offline and wheelhouse is None and store is None:
            raise ValueError("Offline native builds require --wheelhouse")
        vendor = {}
        if "vendor_wheels" in runtime:
            vendor = stage_vendor_wheels(descriptor, runtime, lines, wheelhouse, materials / "wheels", store=store)
        staged = {} if wheelhouse is None and store is None else stage_wheels(
            wheelhouse, [line for line in lines if line.partition("==")[0] not in vendor],
            materials / "wheels", linux_python=runtime["version"] if offline else None, store=store
        )
        staged.update({row["install_as"]: row["sha256"] for row in vendor.values()})
        if "pytorch_channel" in runtime and not re.fullmatch(r"cu[0-9]{3}|cpu", runtime["pytorch_channel"]):
            raise ValueError("Expected an official PyTorch wheel channel")
        if "install_ffmpeg_tool" in runtime and (
            runtime["install_ffmpeg_tool"] is not True or "imageio_ffmpeg" not in runtime["imports"]
            or any(item.get("install_ffmpeg_tool") for item in inventory["runtimes"])
        ):
            raise ValueError("One locked imageio-ffmpeg runtime can supply the image media tool")
        dest = materials / "locks" / (runtime["name"] + ".txt")
        dest.parent.mkdir(exist_ok=True)
        with dest.open("xb") as stream:
            stream.write(content)
        # Source revisions and staged package filenames must not invalidate the installed runtime layer.
        environments.append(entry.copy())
        entry["staged_wheels"] = staged
        if vendor:
            entry["vendor_wheels"] = vendor
        entry.update(editable_settings(runtime))
        if "compatibility" in runtime:
            if len(spec["runtimes"]) != 1 or spec["sources"]:
                raise ValueError("MimicGen compatibility applies only to its isolated four-source image")
            contract = mimicgen_contract(context, runtime, lines)
            inventory["sources"].extend(stage_mimicgen_sources(contract, source_directory, materials, store=store))
            entry["compatibility"] = contract
        inventory["runtimes"].append(entry)
    directory = source_directory if store else source_directory or descriptor.parent
    inventory["sources"].extend(stage_registered_sources(
        spec["sources"], lambda name: (context / name).read_bytes(), directory, materials, store=store,
        min_free_bytes=min_free_bytes,
    ))
    (materials / "sources").mkdir(exist_ok=True)
    for runtime in inventory["runtimes"]:
        for package in editable_packages(runtime):
            bind_editable(materials / "sources", inventory["sources"], package)
    if "openpi_fork" in spec or "robocasa_simulation" in spec:
        if __package__:
            from . import robocasa_image
        else:
            import robocasa_image
        robocasa_image.stage(store, lambda name: (context / name).read_bytes(), materials, spec, inventory)
    if "backend_wheels" in spec and spec["runtimes"][0]["name"] in {"policy-pi05", "policy-pi05-robocasa"}:
        if __package__:
            from . import openpi_recipe
        else:
            import openpi_recipe
        inventory["openpi_declaration_conflicts"] = openpi_recipe.policy_inputs(
            spec, inventory, lambda path: (context / path).read_bytes(), sources=materials / "sources")
    # The separate candidate audit discovers the editable list after staging the raw wheels.
    # Enrolled recipes already declare those sources and must match the audited selection.
    if any(r["name"] in {"robodojo", "policy-robodojo-pi05"} and "editable_sources" in r for r in spec["runtimes"]):
        if __package__:
            from . import robodojo_recipe
        else:
            import robodojo_recipe
        runtime, = spec["runtimes"]
        role = robodojo_recipe.BENCH if runtime["name"] == "robodojo" else robodojo_recipe.POLICY
        inventory["robodojo"] = robodojo_recipe.proof(role, spec, inventory, lambda path: (context / path).read_bytes())
        if role == robodojo_recipe.BENCH:
            (materials / "backend").mkdir()
            (materials / "backend/requirements.txt").write_bytes(b"")
    if descriptor == context / "config/runtime-specs/robotwin/evaluation-image-build.json":
        if not offline or store is None or wheelhouse is not None or source_directory is not None:
            raise ValueError("RoboTwin requires sealed offline materials")
        if __package__:
            from . import stage_robotwin
        else:
            import stage_robotwin
        stage_robotwin.stage(context, spec, inventory, store, reserve=min_free_bytes or 0)
    dependencies = {"runtimes": environments, "catalog_bindings": inventory["catalog_bindings"]}
    (materials / "dependencies.json").write_text(json.dumps(dependencies, sort_keys=True) + "\n")
    (materials / "inventory.json").write_text(json.dumps(inventory, sort_keys=True) + "\n")
    return pinned(spec["base_image"]), inventory


def release_role(args, materials):
    if args.capability in STANDARD_ROLES:
        default = STANDARD_ROLES[args.capability]
        if args.role is not None and args.role != default:
            raise ValueError(f"{args.role} does not use the {args.capability} target")
        return default
    known = {"simpler": "bench-simpler", "policy-groot17": "policy-groot", "generation-maniskill": "gen-maniskill", "maniskill": "bench-maniskill",
             "generation-libero": "replay-libero-cpu", "libero": "bench-libero", "capture-mujoco": "worker-mujoco",
             "policy-oft": "policy-openvla-oft", "robocasa": "bench-robocasa", "policy-octo": "policy-octo",
             "policy-pi05": "policy-openpi", "policy-pi05-robocasa": "policy-openpi-robocasa",
             "robodojo": "bench-robodojo", "policy-robodojo-pi05": "policy-pi05-robodojo", "robotwin": "bench-robotwin",
             "generation-robocasa-mimicgen": "gen-robocasa-mimicgen"}
    names = sorted(row["name"] for row in materials["runtimes"])
    if args.role:
        if args.role in STANDARD_ROLES.values():
            raise ValueError("Choose an applicable native image role from the catalog")
        if names == ["maniskill"] and args.role == "policy-maniskill-torch":
            return args.role
        if len(names) == 1 and names[0] in known and args.role != known[names[0]]:
            raise ValueError(f"{names[0]} belongs to the {known[names[0]]} role")
        return args.role
    if len(names) == 1:
        return known.get(names[0], names[0])
    return "bundle-" + "-".join(names)


def native_recipe(args, context):
    """Use only the recipe and role registration from the archived source commit."""
    selected = args.native_build
    if selected.is_absolute():
        if not selected.is_relative_to(ROOT):
            raise ValueError("Select a native build recipe inside the repository")
        selected = selected.relative_to(ROOT)
    if (len(selected.parts) != 4 or selected.parts[:2] != ("config", "runtime-specs")
            or ".." in selected.parts or selected.suffix != ".json"):
        raise ValueError("Select a committed recipe under config/runtime-specs/<family>/")
    descriptor = context / selected
    if descriptor.resolve() != descriptor.absolute() or not descriptor.is_file():
        raise ValueError("Missing ordinary native build recipe in the selected commit")
    spec = json.loads(descriptor.read_bytes())
    if not isinstance(spec, dict) or spec.get("schema") != "sim-platform-runtime-build.v1" or not spec.get("runtimes"):
        raise ValueError("Unsupported native runtime build")
    role = release_role(args, spec)
    if role in {"bench-robodojo", "policy-pi05-robodojo"}:
        runtime, = spec["runtimes"]
        if (runtime["name"] not in {"robodojo", "policy-robodojo-pi05"} or not runtime.get("editable_sources")
                or ("backend_wheels" in spec) != (role == "policy-pi05-robodojo")):
            raise ValueError("RoboDojo requires its registered editable sources and role-specific backend")
    if role in {"policy-openpi", "policy-openpi-robocasa"} and "backend_wheels" not in spec:
        raise ValueError("The registered OpenPI policy requires its editable build tools")
    if role in {"bench-robocasa", "policy-openpi-robocasa"} or {"openpi_fork", "robocasa_simulation"} & spec.keys():
        if __package__:
            from . import robocasa_image
        else:
            import robocasa_image
        robocasa_image.check_role(role, spec)
    catalog = json.loads((context / "config/kubernetes/images/catalog.json").read_bytes())
    entry = catalog.get(role)
    if entry is None and not args.role and not any(
        row.get("materials") == selected.as_posix() for row in catalog.values()
    ):
        # Local bundles can be built before registration but cannot be promoted.
        return descriptor, role, "native"
    if (not entry or entry.get("dockerfile") != "config/kubernetes/images/Dockerfile.native"
            or entry.get("materials") != selected.as_posix() or not NAME.fullmatch(entry.get("target", ""))):
        raise ValueError("Native image role and build recipe do not match the selected commit")
    if __package__:
        from . import maniskill_physics
    else:
        import maniskill_physics
    for key, (path, target) in maniskill_physics.TARGETS.items():
        if (role == key) != (entry["target"] == target) or (role == key and selected.as_posix() != path):
            raise ValueError("ManiSkill requires its registered PhysX recipe and image target")
    return descriptor, role, entry["target"]


def offline_builder(images, *, builder=None):
    """Check the active Docker store. A disconnected builder is required for full network isolation."""
    description = subprocess.check_output(["docker", "buildx", "inspect", *([builder] if builder else [])], text=True)
    drivers = [line.partition(":")[2].strip() for line in description.splitlines() if line.startswith("Driver:")]
    if drivers != ["docker"]:
        raise ValueError("Offline builds require the Docker driver sharing the local image store")
    for image in sorted(set(images)):
        platform = subprocess.check_output(
            ["docker", "image", "inspect", "--format", "{{.Os}}/{{.Architecture}}", "--", pinned(image)], text=True
        ).strip()
        if platform != "linux/amd64":
            raise ValueError("Expected a locally provisioned linux/amd64 base: " + image)


def _cache_build(command, metadata, builder, engine_fd):
    """Check a solve without publishing an image. Only the budgeted, locked caller uses this mode."""
    started = monotonic()
    subprocess.run(command, check=True, stdout=sys.stderr, pass_fds=(engine_fd,))
    details = json.loads(metadata.read_bytes())
    ref = details["buildx.build.ref"]
    parameters = details["buildx.build.provenance"]["invocation"]["parameters"]
    if (set(details) != {"buildx.build.ref", "buildx.build.provenance"}
            or not re.fullmatch(re.escape(builder) + r"/[^/\s]+/[^/\s]+", ref)
            or parameters.get("frontend") != "dockerfile.v0"
            or parameters["args"].get("force-network-mode") != "none"):
        raise ValueError("Unexpected cache-only exporter result or build network")
    return dict(builder=builder, build_ref=ref, seconds=round(monotonic() - started, 3))


def result_label(commit, date, key, check=None, cold=False):
    if (cold and not check) or (check is not None and not NAME.fullmatch(check)):
        raise ValueError("A cold build needs a named check")
    purpose = "build" if not check else f"check-{check}-{'cold' if cold else 'warm'}"
    return f"{purpose}-{date}-g{commit[:12]}-{key[:12]}"


def main(argv=None, *, cache_stage=None, engine_fd=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("capability", choices=[*STANDARD_ROLES, "native"])
    parser.add_argument("--commit", default="HEAD")
    parser.add_argument("--role", help="Choose a registered role for the selected build target")
    parser.add_argument("--python-image")
    parser.add_argument("--export-python-image")
    parser.add_argument("--node-image")
    parser.add_argument("--web-image")
    parser.add_argument("--native-build", type=Path, help="Recipe path in the selected Git commit")
    parser.add_argument("--material-catalog", type=Path, help="Read sealed releases and source packs offline")
    parser.add_argument("--catalog-sha256", help="Independent digest of the offline catalog")
    parser.add_argument("--local-bases", nargs=2, metavar=("INPUTS", "SHA256"),
                        help="Use verified local Docker tags from a sealed base inventory with --material-catalog")
    parser.add_argument("--scratch-directory", type=Path,
                        help="Existing absolute directory for checked-out sources and staged packages")
    parser.add_argument("--source-directory", type=Path, help="Directory containing the recipe's registered native source checkouts")
    parser.add_argument("--wheelhouse", type=Path, help="Local locked wheels (complete for native runtimes, partial for standard Python roles)")
    parser.add_argument("--npm-cache", type=Path, help="Optional npm cache for packages in the committed Web lock")
    parser.add_argument("--deb-cache", type=Path, help="Optional directory of signed, hash-locked Debian release archives")
    parser.add_argument("--npm-mirror", default="https://registry.npmmirror.com", help="Build-time npm registry before the official source")
    parser.add_argument("--debian-mirror", default="https://mirrors.tuna.tsinghua.edu.cn", help="Build-time Debian mirror root")
    parser.add_argument("--offline", action="store_true",
                        help="Require local Linux amd64 materials and bases. Disable network for RUN instructions.")
    parser.add_argument("--check-materials", action="store_true",
                        help="Stage offline inputs and write an inventory only, without contacting Docker")
    parser.add_argument("--cache-check", metavar="NAME", help="Use a separate local verification tag and BuildKit cache-mount namespace")
    parser.add_argument("--expected-stage-sha256", help="Require the complete approved offline stage before loading")
    parser.add_argument("--engine-lock-fd", type=int, help=argparse.SUPPRESS)
    parser.add_argument("--cold", action="store_true", help="Rebuild all layers in the selected verification namespace")
    parser.add_argument("--receipt", type=Path, required=cache_stage is None)
    args = parser.parse_args(argv)
    if args.engine_lock_fd is not None and not args.expected_stage_sha256:
        parser.error("An inherited engine reservation requires a pinned build stage")
    if args.expected_stage_sha256 is not None and (
            not re.fullmatch("[0-9a-f]{64}", args.expected_stage_sha256)
            or not args.local_bases or args.check_materials or cache_stage is not None):
        parser.error("A pinned build stage requires an offline load with verified local bases")
    if cache_stage is not None and (
            not args.offline or not args.local_bases or not args.scratch_directory or engine_fd is None
            or args.check_materials or args.cold or args.cache_check or args.receipt):
        parser.error("A cache-only solve requires a locked offline stage without an image receipt")
    if args.check_materials:
        if args.cache_check or args.cold:
            parser.error("--check-materials does not run a build or a cache check")
        args.offline = True
    if (args.material_catalog is None) != (args.catalog_sha256 is None):
        parser.error("--material-catalog and --catalog-sha256 must be supplied together")
    if args.material_catalog:
        args.offline = True
    elif args.local_bases:
        parser.error("--local-bases requires --material-catalog")
    if args.offline and args.capability != "web" and args.wheelhouse is None and not args.material_catalog:
        parser.error("Offline Python builds require --wheelhouse")
    if args.capability != "native" and (args.native_build or args.source_directory):
        parser.error("--native-build and --source-directory require a native target")
    if args.capability == "cpu-export" and not args.export_python_image:
        parser.error("cpu-export requires --export-python-image")
    if args.export_python_image is not None and args.capability != "cpu-export":
        parser.error("--export-python-image requires the cpu-export capability")
    if args.npm_cache is not None and args.capability != "web":
        parser.error("--npm-cache requires the web capability")
    if args.deb_cache is not None and args.capability not in {"cpu-resource", "native"}:
        parser.error("--deb-cache requires a cpu-resource or native capability")
    if args.cold and not args.cache_check:
        parser.error("--cold requires --cache-check NAME")
    if args.cache_check is not None and not NAME.fullmatch(args.cache_check):
        parser.error("Use a lowercase alphanumeric cache name with optional hyphens")
    commit = git(ROOT, "rev-parse", "--verify", "--end-of-options", args.commit + "^{commit}")
    scratch = args.scratch_directory
    if scratch is not None and (not scratch.is_dir() or scratch != scratch.resolve()):
        parser.error("Select an existing absolute scratch directory without symlinks")
    if args.receipt:
        if args.receipt.exists():
            parser.error("Choose a new local receipt path")
        args.receipt.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="sim-image-", dir=scratch) as directory, ExitStack() as locks:
        tmp = Path(directory)
        store = None
        if args.material_catalog:
            # The build host alone needs the catalog reader. Do not inject it into the interpreter layer.
            if __package__:
                from .image_materials import MaterialCatalog
            else:
                from image_materials import MaterialCatalog
            store = MaterialCatalog(args.material_catalog, args.catalog_sha256, tmp)
        context = tmp / "context"
        web = args.capability == "web"
        archive(
            ROOT, commit, ["apps/web", "config/version.json", "config/kubernetes/images"] if web else COMMON, context
        )
        materials = {}
        staged_wheels = None
        build_sources = {}
        release_hashes = {}
        if web:
            if args.wheelhouse is not None:
                parser.error("--wheelhouse applies to Python capabilities")
            filename = "Dockerfile.web"
            arguments = {"NODE_IMAGE": pinned(args.node_image), "WEB_IMAGE": pinned(args.web_image)}
            build_sources["NPM_MIRROR"] = args.npm_mirror
            release_hashes["npm_sha512"] = web_packages(context, args.npm_cache, offline=args.offline, store=store)
            target = []
        elif args.capability == "native":
            if not args.native_build:
                parser.error("--native-build selects the locked native/provider environments")
            filename = "Dockerfile.native"
            descriptor, role, native_target = native_recipe(args, context)
            base, materials = native_materials(descriptor, context, source_directory=args.source_directory,
                                               wheelhouse=args.wheelhouse, offline=args.offline, store=store)
            if "openpi_declaration_conflicts" in materials:
                archive(ROOT, commit, [".sim-platform-root"], context)
            staged_wheels = platform_wheels(context, args.capability, args.wheelhouse, offline=args.offline, store=store)
            build_sources["DEBIAN_MIRROR"] = args.debian_mirror
            release_hashes["debian_sha256"] = debian_packages(context / "native-materials", args.deb_cache, offline=args.offline, store=store)
            arguments = {"PYTHON_IMAGE": base}
            if "runtime_python_image" in materials:
                arguments["NATIVE_PYTHON_IMAGE"] = materials["runtime_python_image"]
            target = ["--target", native_target]
        else:
            filename = "Dockerfile.platform"
            arguments = {"PYTHON_IMAGE": pinned(args.python_image)}
            if args.capability == "cpu-export":
                arguments["EXPORT_PYTHON_IMAGE"] = pinned(args.export_python_image)
            if args.capability == "cpu-resource":
                descriptor = context / "config/runtime-specs/capture-mujoco/image-build.json"
                system = json.loads(descriptor.read_bytes())["system_packages"]
                directory = context / "platform-materials"
                directory.mkdir()
                system_lock(descriptor, system, directory)
                build_sources["DEBIAN_MIRROR"] = args.debian_mirror
                release_hashes["debian_sha256"] = debian_packages(directory, args.deb_cache, offline=args.offline, store=store)
            staged_wheels = platform_wheels(context, args.capability, args.wheelhouse, offline=args.offline, store=store)
            target = ["--target", args.capability]
        definition = context / "config/kubernetes/images" / filename
        inputs = {
            "source_commit": commit,
            "capability": args.capability,
            "base_images": arguments,
            "native": materials,
            "dockerfile_sha256": sha256(definition.read_bytes()).hexdigest(),
        }
        if store:
            inputs["material_catalog"] = store.receipt()
        if args.local_bases or not args.check_materials:
            # This script is also used inside a small wheel staging layer without the host OCI tools.
            if __package__:
                from . import offline_docker
            else:
                import offline_docker
        if args.local_bases:
            path, checksum = args.local_bases
            inputs["local_bases"] = offline_docker.resolve_bindings(Path(path), checksum, arguments, store.root)
        if args.capability == "native":
            inputs["native_recipe"] = {"path": descriptor.relative_to(context).as_posix(),
                                       "sha256": sha256(descriptor.read_bytes()).hexdigest()}
        else:
            role = release_role(args, materials)
        if staged_wheels is not None:
            inputs["local_wheels"] = staged_wheels
            inputs["platform_lock_sha256"] = {
                group: sha256((context / "platform-materials" / (group + ".lock.txt")).read_bytes()).hexdigest()
                for group in staged_wheels
            }
        if args.offline:
            if "ARG SIM_BUILD_OFFLINE=0" not in definition.read_text().splitlines():
                parser.error("Selected commit predates offline dependency handling")
            build_sources = {}
            inputs["offline_materials"] = {"platform": "linux/amd64", "run_network": "none"}
        if build_sources:
            for mirror in build_sources.values():
                uri = urlparse(mirror)
                if uri.scheme != "https" or not uri.hostname or uri.username or uri.password or uri.query or uri.fragment:
                    parser.error("A package mirror requires a credential-free HTTPS origin")
            inputs["build_mirrors"] = build_sources
        if release_hashes:
            inputs["local_releases"] = release_hashes
        inputs.update(role=role, dockerfile=definition.relative_to(context).as_posix(), target=target[-1] if target else None)
        key = sha256(json.dumps(inputs, sort_keys=True).encode()).hexdigest()[:12]
        if args.check_materials or cache_stage is not None or args.expected_stage_sha256 is not None:
            report = {"schema": "sim-platform-staged-materials.v1", **inputs, "base_images_checked": False,
                      "target_interpreter_checked": False}
            if args.expected_stage_sha256 is not None:
                encoded = json.dumps(report, sort_keys=True, allow_nan=False).encode()
                if sha256(encoded).hexdigest() != args.expected_stage_sha256:
                    raise ValueError("Reconstructed inputs differ from the approved local build stage")
            if cache_stage is not None and json.dumps(cache_stage, sort_keys=True) != json.dumps(report, sort_keys=True):
                raise ValueError("Reconstructed inputs differ from the approved cache-only stage")
        if args.check_materials:
            with args.receipt.open("x") as stream:
                json.dump(report, stream, indent=2, sort_keys=True)
                stream.write("\n")
            print("Staged local packages only", role, commit)
            return
        # The batch parent already owns the reservation. Direct Linux loads acquire it here.
        descriptors = ()
        if cache_stage is None and (sys.platform == "linux" or args.engine_lock_fd is not None):
            descriptors = (locks.enter_context(offline_docker.engine_lock(args.engine_lock_fd)),)
        source_date = git(ROOT, "show", "-s", "--format=%cs", commit).replace("-", "")
        repository = f"sim-platform-build/{role}"
        tag = repository + ":" + result_label(commit, source_date, key, args.cache_check, args.cold)
        metadata = tmp / "build.json"
        cmd = [
            "docker",
            "buildx",
            "build",
            "--provenance=false",
            *(["--output=type=cacheonly"] if cache_stage is not None else ["--load", "--tag", tag]),
            "--metadata-file",
            str(metadata),
            "-f",
            str(definition),
            *target,
        ]
        build_arguments = arguments
        if args.local_bases:
            builder = offline_docker.current_builder()
            offline_builder((), builder=builder)
            options, build_arguments = offline_docker.build_contexts(inputs["local_bases"], arguments)
            for item in inputs["local_bases"]["bindings"].values():
                offline_docker.matches(item)
            cmd.extend(["--builder", builder, *options])
        elif args.offline:
            offline_builder(arguments.values())
        if args.offline:
            cmd.extend(["--platform=linux/amd64", "--pull=false", "--network=none", "--build-arg", "SIM_BUILD_OFFLINE=1"])
        if "NATIVE_PYTHON_IMAGE" in arguments:
            cmd.extend(["--build-arg", "NATIVE_RUNTIME_STAGE=native-with-python"])
        if args.cache_check:
            epoch = git(ROOT, "show", "-s", "--format=%ct", commit)
            cmd.extend(["--build-arg", "BUILDKIT_CACHE_MOUNT_NS=sim-check-" + args.cache_check,
                        "--build-arg", "SOURCE_DATE_EPOCH=" + epoch])
            if args.cold:
                cmd.append("--no-cache")
        for name, value in {**build_arguments, **build_sources, "SOURCE_COMMIT": commit}.items():
            cmd.extend(["--build-arg", name + "=" + value])
        if cache_stage is not None:
            result = _cache_build([*cmd, str(context)], metadata, builder, engine_fd)
            for item in inputs["local_bases"]["bindings"].values():
                offline_docker.matches(item)
            return result
        if offline_docker.inspect_local(tag) is not None:
            raise ValueError("Local result tag already exists: " + tag)
        started = monotonic()
        subprocess.run([*cmd, str(context)], check=True, pass_fds=descriptors)
        elapsed = round(monotonic() - started, 3)
        details = json.loads(metadata.read_text())
        local_id = subprocess.check_output(["docker", "image", "inspect", "--format", "{{.Id}}", tag], text=True).strip()
        identity = result_identity(details, local_id)
        if args.local_bases:
            if details.get("containerimage.config.digest", details["containerimage.digest"]) != local_id:
                raise ValueError("Local tag differs from build metadata")
            offline_docker.check_build(inputs["local_bases"], arguments, tag, local_id)
            if args.expected_stage_sha256 is not None and "manifest_digest" in identity:
                # Staged loads bind the inspected config. Sealing computes the manifest
                # from the exported bytes, which can differ from BuildKit's descriptor.
                print(tag, "buildkit-manifest=" + identity["manifest_digest"], file=sys.stderr)
                identity = {"schema": "sim-platform-local-image.v1", "local_id": local_id}
        result = {**identity, **inputs, "local_tag": tag}
        if args.cache_check:
            result["build_check"] = {"namespace": args.cache_check, "layers_disabled": args.cold,
                                     "source_date_epoch": int(epoch), "build_seconds": elapsed}
        with args.receipt.open("x") as stream:
            json.dump(result, stream, indent=2, sort_keys=True)
            stream.write("\n")
        print(tag, identity.get("manifest_digest", "config-only=" + local_id), commit)


if __name__ == "__main__":
    main()
