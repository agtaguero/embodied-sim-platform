"""Bounded manifests and file identities; safe to import in the control plane."""
import hashlib
import json
from pathlib import Path, PurePosixPath
import subprocess
import re
from local_platform.native.environment import allowed_environment


class IncompleteInstallationError(ValueError):
    pass


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)


def digest(value):
    return hashlib.sha256(canonical(value).encode()).hexdigest()


def read_json(path, max_bytes=4 * 1024 * 1024):
    with Path(path).open("rb") as stream:
        data = stream.read(max_bytes + 1)
    if len(data) > max_bytes:
        raise ValueError("Manifest exceeds size limit")
    return json.loads(data)


def file_sha256(path):
    sha = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for block in iter(lambda: stream.read(4 * 1024 * 1024), b""):
            sha.update(block)
    return sha.hexdigest()


def expected_installation(key):
    """Freeze all files actually read by each supported native model loader."""
    specifications = Path(__file__).resolve().parents[2] / "config/runtime-specs"
    if key == "pi05-libero":
        checkpoint = read_json(specifications / "policy-pi05/checkpoint.json")
        source = read_json(specifications / "policy-pi05/source.json")
        return {"repository": checkpoint["official_checkpoint"], "revision": digest(checkpoint),
                "source_revision": source["revision"],
                "files": {entry["relative_path"] for entry in checkpoint["files"]}}
    if key == "groot17-libero10":
        source = read_json(specifications / "policy-groot17/source.json")
        cache = "dependencies/huggingface/models--" + source["gated_dependency"].replace("/", "--")
        snapshot = cache + "/snapshots/" + source["gated_dependency_revision"]
        dependency_files = {"config.json", "model.safetensors", "preprocessor_config.json", "tokenizer.json",
            "tokenizer_config.json", "chat_template.json", "video_preprocessor_config.json",
            "merges.txt", "vocab.json", "generation_config.json"}
        return {"repository": source["checkpoint_repo"], "revision": source["checkpoint_revision"],
                "source_revision": source["source_revision"],
                "files": set(source["checkpoint_files"]) | {snapshot + "/" + name for name in dependency_files} | {cache + "/refs/main"}}
    if key == "oft-libero10":
        upstream = read_json(specifications / "policy-oft/upstream-model-metadata.json")
        files = {"added_tokens.json", "config.json", "dataset_statistics.json", "generation_config.json",
            "model.safetensors.index.json", "preprocessor_config.json", "processor_config.json",
            "special_tokens_map.json", "tokenizer.json", "tokenizer.model", "tokenizer_config.json",
            "action_head.safetensors", "proprio_projector.safetensors", "safe_components.json"}
        files.update(f"model-{i:05d}-of-00004.safetensors" for i in range(1, 5))
        return {"repository": upstream["id"], "revision": upstream["sha"],
                "source_revision": "e4287e94541f459edc4feabc4e181f537cd569a8", "files": files}
    raise ValueError("Unknown fixed model installation")


def validate_release_contract(installation, key):
    expected = expected_installation(key)
    if any(installation.get(name) != expected[name] for name in ("repository", "revision", "source_revision")):
        raise ValueError("Installation does not match the fixed official release identity")
    actual = {entry["path"] for entry in installation["files"]}
    if actual != expected["files"]:
        missing = sorted(expected["files"] - actual)
        extra = sorted(actual - expected["files"])
        if missing and not extra:
            raise IncompleteInstallationError(f"Installation does not cover all inference assets: {len(missing)} required files are missing")
        raise ValueError(f"Installation does not cover all inference assets; missing={missing}; unexpected={extra}")


def validate_installation(directory, key, *, verify_bytes=False):
    directory = Path(directory)
    if directory.is_symlink() or (directory / "installation.json").is_symlink():
        raise ValueError("Installation must use owned regular paths")
    installation = read_json(directory / "installation.json")
    if (not isinstance(installation, dict) or installation.get("algorithm") != key
            or not installation.get("revision") or not re.fullmatch(r"[0-9a-f]{40}", installation.get("source_revision", ""))):
        raise ValueError("Installation is missing its fixed model/source identity")
    files = installation.get("files")
    if not isinstance(files, list) or not 1 <= len(files) <= 5000:
        raise ValueError("Installation has no bounded artifact list")
    seen = set()
    for entry in files:
        if not isinstance(entry, dict) or not isinstance(entry.get("path"), str):
            raise ValueError("Invalid checkpoint manifest entry")
        name = entry["path"]
        relative = PurePosixPath(name)
        if (not name or relative.is_absolute() or ".." in relative.parts
                or name in seen or name != relative.as_posix() or name == "installation.json"):
            raise ValueError("Invalid checkpoint file path")
        seen.add(name)
        path = directory / name
        if path.is_symlink() or not path.resolve().is_relative_to(directory.resolve()) or not path.is_file():
            raise ValueError(f"Checkpoint artifact missing or not a regular owned file: {name}")
        if (type(entry["size_bytes"]) is not int or not 0 < entry["size_bytes"] <= 30 * 1024**3
                or path.stat().st_size != entry["size_bytes"]
                or not isinstance(entry.get("sha256"), str) or not re.fullmatch(r"[0-9a-f]{64}", entry["sha256"])):
            raise ValueError(f"Checkpoint file size/hash declaration mismatch: {name}")
        if verify_bytes and file_sha256(path) != entry["sha256"]:
            raise ValueError(f"Checkpoint content changed: {name}")
    validate_release_contract(installation, key)
    return installation, digest(sorted(files, key=lambda entry: entry["path"]))


def verify_source(source, revision):
    actual = subprocess.check_output(["git", "-C", str(source), "rev-parse", "HEAD"], text=True, timeout=15, env=allowed_environment()).strip()
    changes = subprocess.check_output(["git", "-C", str(source), "status", "--porcelain", "--untracked-files=no"], text=True, timeout=15, env=allowed_environment()).strip()
    if actual != revision or changes:
        raise ValueError("Pinned model source changed; rebuild and revalidate this release")
