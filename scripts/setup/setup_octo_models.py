"""Acquire fixed Octo 1.0 checkpoints/tokenizer; no model code is executed."""
import argparse
import fcntl
import hashlib
import json
import os
from pathlib import Path
import shutil
import sys
import time

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from local_platform.robodojo.artifacts import canonical
from local_platform.native.artifacts import safe_target, verify_file


def cached_download(**kwargs):
    from huggingface_hub import hf_hub_download
    from huggingface_hub.utils import LocalEntryNotFoundError
    from requests.exceptions import ChunkedEncodingError
    try:
        return hf_hub_download(**kwargs, local_files_only=True)
    except LocalEntryNotFoundError:
        pass
    # Hub retains its .incomplete file, but this response-body error is not
    # retried by the pinned downloader. Re-enter the same download so it resumes
    # that file; acquisition still verifies the complete fixed object afterward.
    for attempt in range(1, 6):
        try:
            return hf_hub_download(**kwargs, local_files_only=False)
        except ChunkedEncodingError:
            if attempt == 5:
                raise
            print(json.dumps({"event": "resume_interrupted_response", "file": kwargs.get("filename"),
                              "attempt": attempt, "maximum_attempts": 5}), file=sys.stderr, flush=True)
            time.sleep(attempt)


def acquire(project, component):
    project = Path(project).resolve(strict=True)
    root = safe_target(project, f".models/octo/{component['id']}/{component['revision']}")
    root.mkdir(parents=True, exist_ok=True)
    lock_path = safe_target(root, ".install.lock")
    with lock_path.open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        verified = []
        for record in component["files"]:
            path = safe_target(root, record["path"])
            if not path.exists():
                downloaded = cached_download(repo_id=component["repository"], filename=record["path"],
                    revision=component["revision"], local_dir=str(root),
                    cache_dir=str(project / ".cache/huggingface/hub"), token=False)
                if Path(downloaded).resolve(strict=True) != path:
                    raise ValueError("Hub download did not publish the requested canonical file")
            expected = {**record}
            if "sha256" in expected:
                expected["lfs_sha256"] = expected.pop("sha256")
            verified.append(verify_file(path, expected))
        value = {"schema_version": "octo-native-model-installation.v1", "id": component["id"],
                 "repository": component["repository"], "revision": component["revision"],
                 "files": verified, "validation_status": "INSTALLATION_ONLY"}
        value["sha256"] = hashlib.sha256(canonical(value)).hexdigest()
        temporary, manifest = safe_target(root, "installation.json.tmp"), safe_target(root, "installation.json")
        with temporary.open("w") as stream:
            json.dump(value, stream, indent=2)
            stream.flush()
            os.fsync(stream.fileno())
        temporary.replace(manifest)
        return value


def prepare_tokenizer_runtime(project, component):
    """Resolve upstream 't5-base' offline without editing its checkpoint config."""
    project = Path(project).resolve(strict=True)
    source = safe_target(project, f".models/octo/{component['id']}/{component['revision']}")
    cache = safe_target(project, ".models/octo/tokenizer-runtime")
    cache.mkdir(parents=True, exist_ok=True)
    with safe_target(cache, ".install.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        snapshot = safe_target(cache, f"models--t5-base/snapshots/{component['revision']}")
        snapshot.mkdir(parents=True, exist_ok=True)
        for item in component["files"]:
            original = safe_target(source, item["path"])
            verify_file(original, item)
            target = safe_target(snapshot, item["path"])
            if not target.exists():
                with target.open("xb") as stream, original.open("rb") as input_stream:
                    shutil.copyfileobj(input_stream, stream)
            verify_file(target, item)
        reference = safe_target(cache, "models--t5-base/refs/main")
        reference.parent.mkdir(parents=True, exist_ok=True)
        if reference.exists():
            if reference.read_text() != component["revision"]:
                raise ValueError("Refusing to replace an existing tokenizer cache revision")
        else:
            with reference.open("x") as stream:
                stream.write(component["revision"])
    return cache


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("components", nargs="+", choices=("octo-small", "octo-base", "t5-base"))
    args = parser.parse_args()
    specification = json.loads((ROOT / "config/runtime-specs/policy-octo/source.json").read_text())
    components = {row["id"]: row for row in [*specification["checkpoints"], specification["tokenizer"]]}
    for name in dict.fromkeys(args.components):
        value = acquire(ROOT, components[name])
        if name == "t5-base":
            prepare_tokenizer_runtime(ROOT, components[name])
        print(json.dumps({"id": name, "revision": value["revision"], "files": len(value["files"]),
                          "sha256": value["sha256"], "validation_status": value["validation_status"]}), flush=True)


if __name__ == "__main__":
    main()
