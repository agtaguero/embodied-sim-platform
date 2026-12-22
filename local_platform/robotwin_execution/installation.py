"""Freeze an already installed official RoboTwin Pi05 checkpoint, without loading it.

This is a local, offline binding preparation step, never model qualification. The
installation manifest is the completion record published by verified archive
extraction; this module neither downloads nor repairs missing installation files.
"""
from __future__ import annotations

import argparse
import json
import math
import os
from pathlib import Path
from local_platform.installation_paths import NATIVE_BINDING_PATHS, installation_fields, installation_path, runtime_settings_paths
import subprocess
import sys

from . import io, policy
from local_platform.native.environment import allowed_environment

ROOT = Path(__file__).resolve().parents[2]
ARCHIVE_REVISION = "a967b852afa21a9cbf19a198f7e653109042e87c"
ARCHIVE_SIZE = 12443100901
ARCHIVE_URL = ("https://huggingface.co/datasets/TianxingChen/RoboTwin2.0/resolve/"
               f"{ARCHIVE_REVISION}/cotrain_ckpt/Pi_05/"
               "RoboTwin-lerobot_v30-aloha_agilex-joint-0.tar.gz")
# Independently observed official archive members, before the first large shard.
OFFICIAL_METADATA = {
    "_CHECKPOINT_METADATA": "6062cd9eaf172821abc0205a1e563b6c7e7ccbc5368a6e77988a7e83ed371340",
    "params/_METADATA": "f7b1dbf26ce9466c9d444c3a7f60dfe21767b3abc3380a455e841972eae4f274",
    "params/manifest.ocdbt": "d9e7611ef3534111baec11d558e0536992c906c18e00c5d80f2ae6f3abf72b58",
}
TOKENIZER_SIZE = 4264023
TOKENIZER_SHA256 = "8986bb4f423f07f8c7f70d0dbe3526fb2316056c17bae71b1ea975e77a168fc6"
MAX_FILES = 10000


def _json(path, maximum=4 * 1024**2):
    with Path(path).open("rb") as stream:
        data = stream.read(maximum + 1)
    if len(data) > maximum:
        raise ValueError(f"JSON exceeds its byte budget: {path}")
    def pairs(items):
        result = {}
        for key, value in items:
            if key in result:
                raise ValueError(f"Duplicate JSON key: {key}")
            result[key] = value
        return result
    return json.loads(data, object_pairs_hook=pairs,
                      parse_constant=lambda value: (_ for _ in ()).throw(ValueError(value)))


def _path(value, label, *, directory=False, executable=False):
    path = Path(value)
    # Resolve only the parent of an interpreter: resolving bin/python itself
    # would bypass its venv and select the shared base Python installation.
    canonical = path.parent.resolve() / path.name if executable else path.resolve()
    if not path.is_absolute() or path != canonical or ".." in path.parts:
        raise ValueError(f"Explicit canonical absolute {label} required")
    if directory:
        if not path.is_dir():
            raise ValueError(f"Required {label} directory is missing: {path}")
    elif not path.is_file() or (executable and not os.access(path, os.X_OK)):
        raise ValueError(f"Required {label} file is missing or not executable: {path}")
    return path


def _installation(model_root):
    root = Path(model_root)
    # An absent installation is a useful blocked result, not permission to
    # infer identities from a partial cache or create a completion manifest.
    if not root.is_absolute() or root.resolve() != root or ".." in root.parts:
        raise ValueError("Explicit canonical absolute model root required")
    manifest_path = root / "installation.json"
    if not root.is_dir() or not manifest_path.is_file():
        raise ValueError("Official archive installation incomplete: installation.json is missing")
    manifest_path = policy._safe_file(root, "installation.json")
    manifest = _json(manifest_path)
    if (not isinstance(manifest, dict)
            or manifest.get("schema") != "robotwin-pi05-installation.v1"
            or manifest.get("revision") != ARCHIVE_REVISION
            or manifest.get("source_url") != ARCHIVE_URL
            or manifest.get("archive_sha256") != policy.ARCHIVE_SHA256
            or type(manifest.get("archive_size")) is not int
            or manifest["archive_size"] != ARCHIVE_SIZE
            or manifest.get("model_ready") is not False
            or manifest.get("validation") != "not_run"):
        raise ValueError("Installation identity is not the completed official RoboTwin archive")
    inventory = manifest.get("files")
    if not isinstance(inventory, list) or not 1 <= len(inventory) <= MAX_FILES:
        raise ValueError("Complete bounded checkpoint inventory required")
    entries = {}
    top = policy.CHECKPOINT_PREFIX.split("/")[0]
    for item in inventory:
        if not isinstance(item, dict) or not isinstance(item.get("path"), str):
            raise ValueError("Malformed checkpoint inventory entry")
        relative = item["path"]
        parts = Path(relative).parts
        if (not parts or parts[0] != top or str(Path(relative)) != relative
                or relative in entries or type(item.get("size")) is not int
                or item["size"] < 0 or not policy._sha(item.get("sha256"))):
            raise ValueError("Invalid or duplicate checkpoint inventory entry")
        path = policy._safe_file(root, relative)
        if path.resolve() != path or path.stat().st_size != item["size"]:
            raise ValueError(f"Checkpoint file missing, partial or aliased: {relative}")
        entries[relative] = item
    actual = set()
    for path in root.rglob("*"):
        if path.is_symlink() or (not path.is_file() and not path.is_dir()):
            raise ValueError("Installation must contain only ordinary files and directories")
        if path.is_file() and path != manifest_path:
            actual.add(str(path.relative_to(root)))
        if len(actual) > MAX_FILES:
            raise ValueError("Installation exceeds its file budget")
    if actual != set(entries):
        raise ValueError("Complete inventory must match every installed checkpoint file")
    for relative, expected in OFFICIAL_METADATA.items():
        name = f"{policy.CHECKPOINT_PREFIX}/{relative}"
        if name not in entries or entries[name]["sha256"] != expected:
            raise ValueError(f"Official Orbax model metadata missing or changed: {relative}")
    params = f"{policy.CHECKPOINT_PREFIX}/params/"
    if not any(name.startswith(params) and "/d/" in name and item["size"] > 0
               for name, item in entries.items()):
        raise ValueError("Complete Orbax parameter data is required")
    return root, manifest_path, entries


def _asset_id(value):
    if (not isinstance(value, str) or not value or Path(value).parts != (value,)
            or value in (".", "..")):
        raise ValueError("Explicit single-component norm asset_id required; never inferred")
    return value


def _norm(root, entries, asset_id):
    relative = f"{policy.CHECKPOINT_PREFIX}/assets/{_asset_id(asset_id)}/norm_stats.json"
    if relative not in entries:
        raise ValueError("Explicit norm asset is absent from the official inventory")
    path = policy._safe_file(root, relative)
    if policy._file_sha(path) != entries[relative]["sha256"]:
        raise ValueError("Selected checkpoint normalization changed")
    data = _json(path, maximum=1024**2)
    stats = data.get("norm_stats", {}) if isinstance(data, dict) else {}
    if not isinstance(stats, dict):
        raise ValueError("Checkpoint normalization must contain native state/action statistics")
    for key in ("state", "actions"):
        for field in ("mean", "std", "q01", "q99"):
            values = stats.get(key, {}).get(field) if isinstance(stats.get(key), dict) else None
            if (not isinstance(values, list) or len(values) != 14
                    or any(not _finite_number(x) for x in values)):
                raise ValueError("Checkpoint normalization requires exactly 14 finite native dimensions")
    return path


def _finite_number(value):
    try:
        return type(value) in (float, int) and math.isfinite(value)
    except OverflowError:
        return False


def list_asset_ids(model_root):
    """Read installed inventory candidates; does not qualify or hash model weights."""
    root, _, entries = _installation(model_root)
    prefix = f"{policy.CHECKPOINT_PREFIX}/assets/"
    result = []
    for relative in sorted(entries):
        if relative.startswith(prefix):
            suffix = Path(relative[len(prefix):]).parts
            if len(suffix) == 2 and suffix[1] == "norm_stats.json":
                _norm(root, entries, suffix[0])
                result.append(suffix[0])
    return result


def _runtime_environment():
    return {**allowed_environment(), "JAX_PLATFORMS": "cpu", "CUDA_VISIBLE_DEVICES": "",
            "HF_HUB_OFFLINE": "1", "TRANSFORMERS_OFFLINE": "1", "PYTHONDONTWRITEBYTECODE": "1"}


def _runtime_metadata(python):
    code = ("import importlib.metadata as m,json,sys; "
            f"print(json.dumps({{'python':sys.executable,'python_version':sys.version.split()[0],"
            f"'runtime_packages':{{name:m.version(name) for name in {policy.RUNTIME_PACKAGES!r}}}}}))")
    result = subprocess.run([str(python), "-I", "-B", "-c", code], capture_output=True,
                            text=True, check=True, timeout=30, env=_runtime_environment())
    if len(result.stdout) > 64 * 1024:
        raise ValueError("Runtime metadata exceeds its byte budget")
    value = json.loads(result.stdout)
    if _path(value["python"], "reported model Python", executable=True) != python:
        raise ValueError("Actual model Python differs from the requested venv entry")
    expected = _json(ROOT / "config/runtime-specs/policy-pi05/installed-packages.json")
    packages = {item["name"].lower().replace("_", "-"): item["version"] for item in expected["packages"]}
    if (value["python_version"] != expected["python_version"]
            or value["runtime_packages"] != {name: packages[name] for name in policy.RUNTIME_PACKAGES}):
        raise ValueError("Model Python/dependency versions differ from the frozen runtime specification")
    return value


def _source_files(source):
    specification = _json(ROOT / "config/runtime-specs/policy-pi05/source.json")
    if specification["revision"] != policy.SOURCE_REVISION:
        raise ValueError("OpenPI source specification differs from the binding protocol")
    files = specification["files_sha256"]
    for relative, expected in files.items():
        if policy._file_sha(policy._safe_file(source, relative)) != expected:
            raise ValueError(f"OpenPI differs from the fixed source specification: {relative}")
    return dict(files)


def _validate_model_binding(python, binding):
    # The existing authoritative policy validator must run in the actual venv,
    # because its executable and binary identity checks are process-specific.
    code = ("import json,sys; sys.path.insert(0,sys.argv[1]); "
            "from local_platform.robotwin_execution.policy import validate_pi05_binding; "
            "validate_pi05_binding(json.load(sys.stdin)); print('binding_inputs_verified')")
    result = subprocess.run([str(python), "-I", "-B", "-c", code, str(ROOT)],
                            input=json.dumps(binding, allow_nan=False), capture_output=True,
                            text=True, check=False, timeout=1800, env=_runtime_environment())
    if result.returncode or result.stdout.strip() != "binding_inputs_verified":
        raise ValueError("Model binding verification failed: " + result.stderr[-4000:].strip())


def build_binding(*, model_root, source_root, model_python, tokenizer_path, asset_id):
    """Return fully checked inputs; real model inference remains a separate step."""
    root, manifest, entries = _installation(model_root)
    norm = _norm(root, entries, asset_id)
    source = _path(source_root, "OpenPI source root", directory=True)
    python = _path(model_python, "model Python", executable=True)
    tokenizer = _path(tokenizer_path, "tokenizer")
    if tokenizer.stat().st_size != TOKENIZER_SIZE or policy._file_sha(tokenizer) != TOKENIZER_SHA256:
        raise ValueError("Local tokenizer differs from the frozen official tokenizer")
    runtime = _runtime_metadata(python)
    binding = {
        "schema": "robotwin-pi05-binding.v1",
        "python": str(python), "python_executable_sha256": policy._file_sha(python.resolve()),
        "python_version": runtime["python_version"], "runtime_packages": runtime["runtime_packages"],
        "source_root": str(source), "source_revision": policy.SOURCE_REVISION,
        "source_files_sha256": _source_files(source),
        "bridge_sha256": policy._file_sha(policy.__file__), "io_sha256": policy._file_sha(io.__file__),
        "model_root": str(root), "checkpoint_root": str(root / policy.CHECKPOINT_PREFIX),
        "checkpoint_manifest_sha256": policy._file_sha(manifest),
        "norm_stats_sha256": policy._file_sha(norm),
        "tokenizer_path": str(tokenizer), "tokenizer_sha256": TOKENIZER_SHA256,
        "config": {"base": "pi05_aloha", "adapt_to_pi": False,
                   "use_delta_joint_actions": True, "asset_id": asset_id},
    }
    _validate_model_binding(python, binding)
    return binding


def _output(value):
    path = Path(value)
    if not path.is_absolute() or path != path.resolve() or ".." in path.parts or not path.parent.is_dir():
        raise ValueError("Output must have an existing canonical absolute parent directory")
    if path.exists() or path.is_symlink():
        raise ValueError(f"Refusing to overwrite an existing output: {path}")
    return path


def create_binding(*, binding_path, settings_fragment_path, native_python, native_source, **inputs):
    """Publish two exclusive private files; never edit a service's settings or DB."""
    paths = [_output(binding_path), _output(settings_fragment_path)]
    if paths[0] == paths[1]:
        raise ValueError("Binding and settings fragment outputs must be distinct")
    native_python = _path(native_python, "native Python", executable=True)
    native_source = _path(native_source, "native source root", directory=True)
    return _publish_binding(inputs, paths, native_python=native_python, native_source=native_source)


def _publish_binding(inputs, paths, *, native_python=None, native_source=None):
    roots = [inputs["model_root"], inputs["source_root"]]
    if native_source is not None:
        roots.append(native_source)
    for output in paths:
        if any(output.is_relative_to(Path(root)) for root in roots):
            raise ValueError("Binding outputs must be outside frozen model and source roots")
    binding = build_binding(**inputs)
    documents = [installation_fields(binding, NATIVE_BINDING_PATHS, ROOT, portable=True)]
    result = {"status": "binding_prepared", "binding_path": str(paths[0]),
              "identity_sha256": policy.binding_identity(binding),
              "model_ready": False, "real_model_forward": False, "native_control_verified": False}
    if native_source is not None:
        fragment = {"robotwin_execution": {"binding_path": str(paths[0]),
                    "model_python": binding["python"], "native_python": str(native_python),
                    "native_source": str(native_source)}}
        documents.append(runtime_settings_paths(fragment, ROOT, portable=True))
        result["settings_fragment_path"] = str(paths[1])
    created = []
    try:
        for path, value in zip(paths, documents, strict=True):
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
            info = os.fstat(fd)
            created.append((path, info.st_dev, info.st_ino))
            with os.fdopen(fd, "w") as stream:
                json.dump(value, stream, indent=2, sort_keys=True, allow_nan=False)
                stream.write("\n")
                stream.flush()
                os.fsync(stream.fileno())
    except BaseException:
        for path, device, inode in created:
            if path.exists() and (path.lstat().st_dev, path.lstat().st_ino) == (device, inode):
                path.unlink()
        raise
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model-root", required=True, type=Path)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--list-assets", action="store_true",
                      help="List installed 14D norm candidates without hashing/loading model weights")
    mode.add_argument("--policy-only", action="store_true",
                      help="Write only the binding in a policy container without local simulator settings")
    for name in ("source-root", "model-python", "tokenizer-path", "native-python", "native-source",
                 "binding-path", "settings-fragment-path"):
        parser.add_argument("--" + name, type=Path)
    parser.add_argument("--asset-id", help="Exact asset ID from the completed official checkpoint; no default")
    args = vars(parser.parse_args(argv))
    listing = args.pop("list_assets")
    policy_only = args.pop("policy_only")
    if policy_only:
        for key in ("native_python", "native_source", "settings_fragment_path"):
            if args.pop(key) is not None:
                parser.error("--" + key.replace("_", "-") + " cannot be used with --policy-only")
    if not listing:
        for key, value in args.items():
            if value is None:
                parser.error("--" + key.replace("_", "-") + " is required for binding creation")
    try:
        for key, value in args.items():
            if isinstance(value, Path):
                args[key] = Path(installation_path(value, ROOT))
        if listing:
            result = {"status": "inventory_candidates", "asset_ids": list_asset_ids(args["model_root"]),
                      "model_ready": False, "weights_verified": False}
        elif policy_only:
            path = _output(args.pop("binding_path"))
            result = _publish_binding(args, [path])
        else:
            result = create_binding(**args)
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as exc:
        print(json.dumps({"status": "blocked", "reason": str(exc), "model_ready": False}), file=sys.stderr)
        return 2
    print(json.dumps(result, sort_keys=True))
    return 0
