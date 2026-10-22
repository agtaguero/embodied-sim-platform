"""Fetch only fixed inference artifacts; never accept gated-model agreements."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        while chunk := stream.read(8 * 1024 * 1024):
            digest.update(chunk)
    return digest.hexdigest()


def write_json(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix(path.suffix + ".tmp")
    temp.write_text(json.dumps(data, indent=2) + "\n")
    temp.replace(path)


def download_public_tensor(project: Path, root: Path, repository: str, revision: str, entry,
                           *, connections: int = 16, staging_name: str = "groot17-downloads") -> None:
    """Official HTTPS ranges, at most 16 connections, then upstream SHA256 verify."""
    destination = root / entry.rfilename
    expected = entry.lfs.sha256
    if destination.is_file() and destination.stat().st_size == entry.size and sha256(destination) == expected:
        return
    if type(connections) is not int or not 1 <= connections <= 16:
        raise ValueError("Public download connections must be 1..16")
    if staging_name not in ("groot17-downloads", "groot17-downloads-parallel"):
        raise ValueError("Unknown task-owned staging directory")
    staging = project / ".runtimes" / staging_name
    staging.mkdir(parents=True, exist_ok=True)
    partial = staging / Path(entry.rfilename).name
    if not partial.exists():
        # Resume our former sequential Hub download without throwing away bytes.
        old = list((root / ".cache/huggingface/download" / Path(entry.rfilename).parent).glob(f"*.{expected}.incomplete"))
        if len(old) == 1:
            old[0].replace(partial)
    command = ["aria2c", "--continue=true", f"--max-connection-per-server={connections}", f"--split={connections}",
        "--min-split-size=4M", "--max-concurrent-downloads=1", "--file-allocation=none",
        "--auto-file-renaming=false", "--allow-overwrite=false", "--check-integrity=true",
        f"--checksum=sha-256={expected}", "--timeout=120", "--connect-timeout=60",
        "--max-tries=0", "--retry-wait=5", "--summary-interval=0", "--quiet=true",
        "--dir", str(staging), "--out", partial.name,
        f"https://huggingface.co/{repository}/resolve/{revision}/{entry.rfilename}"]
    print(f"Downloading {entry.rfilename}: {entry.size} bytes, official SHA256 {expected}", flush=True)
    # Never print redirect/signed URLs. Tokens are not used for this public repo.
    with subprocess.Popen(command, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL) as process:
        last_update = 0.
        while process.poll() is None:
            if time.monotonic() - last_update >= 60 and partial.exists():
                print(f"{partial.name}: {partial.stat().st_blocks * 512} bytes stored (unverified)", flush=True)
                last_update = time.monotonic()
            time.sleep(2)
        if process.returncode:
            raise RuntimeError(f"Official ranged download failed with exit code {process.returncode}")
    if partial.stat().st_size != entry.size or sha256(partial) != expected:
        raise ValueError("Public checkpoint does not match official size/SHA256")
    destination.parent.mkdir(parents=True, exist_ok=True)
    partial.replace(destination)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--project-dir", type=Path, default=Path(__file__).resolve().parents[2])
    parser.add_argument("--cosmos", action="store_true", help="Use existing user authorization to fetch Cosmos")
    args = parser.parse_args()
    project = args.project_dir.resolve()
    spec = json.loads((project / "runtime-specs/policy-groot17/source.json").read_text())
    cache = project / ".cache/hf-groot17"
    os.environ["HUGGINGFACE_HUB_CACHE"] = str(cache)
    os.environ.setdefault("HF_HUB_DISABLE_XET", "1")
    os.environ.setdefault("HF_XET_CACHE", str(project / ".cache/hf-groot17-xet"))
    os.environ.setdefault("HF_HUB_ETAG_TIMEOUT", "60")
    os.environ.setdefault("HF_HUB_DOWNLOAD_TIMEOUT", "120")
    # Deliberately leave HF_HOME unchanged: the user's credential stays in place.
    from huggingface_hub import HfApi, hf_hub_download, snapshot_download
    from huggingface_hub.errors import GatedRepoError, HfHubHTTPError

    root = project / ".models/groot17-libero10"
    checkpoint = root / spec["checkpoint_subfolder"]
    print(f"Fetching {spec['checkpoint_repo']} @ {spec['checkpoint_revision']} (inference files only)", flush=True)
    info = HfApi().model_info(spec["checkpoint_repo"], revision=spec["checkpoint_revision"],
                             files_metadata=True, token=False)
    upstream = {entry.rfilename: entry for entry in info.siblings}
    # Small configs first, then tensors; staging bytes never masquerade as installed files.
    names = sorted(spec["checkpoint_files"], key=lambda name: name.endswith(".safetensors"))
    for name in names:
        relative = f'{spec["checkpoint_subfolder"]}/{name}'
        entry = upstream[relative]
        if entry.lfs is not None and shutil.which("aria2c"):
            download_public_tensor(project, root, spec["checkpoint_repo"], spec["checkpoint_revision"], entry)
        else:
            hf_hub_download(spec["checkpoint_repo"], relative, revision=spec["checkpoint_revision"],
                            local_dir=root, cache_dir=cache, token=False)
    records = []
    for name in spec["checkpoint_files"]:
        path = checkpoint / name
        entry = upstream[f'{spec["checkpoint_subfolder"]}/{name}']
        actual_hash = sha256(path)
        if entry.size is not None and path.stat().st_size != entry.size:
            raise ValueError(f"Downloaded size mismatch: {name}")
        if entry.lfs is not None and actual_hash != entry.lfs.sha256:
            raise ValueError(f"Downloaded LFS SHA256 mismatch: {name}")
        records.append({"path": name, "sha256": actual_hash, "size_bytes": path.stat().st_size})
    manifest_path = checkpoint / "installation.json"
    existing = json.loads(manifest_path.read_text()) if manifest_path.is_file() else {}
    installation = {
        "algorithm": "groot17-libero10", "repository": spec["checkpoint_repo"],
        "revision": spec["checkpoint_revision"], "source_revision": spec["source_revision"],
        "source_path": str(project / ".runtimes/groot17-source"),
        "files": records + [entry for entry in existing.get("files", []) if entry["path"].startswith("dependencies/")],
        "dependencies": existing.get("dependencies", []),
    }
    write_json(manifest_path, installation)
    if not args.cosmos:
        print("Public inference assets verified. Cosmos access/download is pending; no READY status assigned.", flush=True)
        return 0

    repository = spec["gated_dependency"]
    dependency_cache = checkpoint / "dependencies/huggingface"
    try:
        dependency = HfApi().model_info(repository, revision=spec["gated_dependency_revision"], files_metadata=True)
        snapshot = dependency_cache / ("models--" + repository.replace("/", "--")) / "snapshots" / dependency.sha
        # A metadata response alone does not establish gated access. This small
        # authenticated file request succeeds only after the user has access.
        hf_hub_download(repository, "config.json", revision=dependency.sha, local_dir=snapshot)
    except (GatedRepoError, HfHubHTTPError) as exc:
        status = getattr(getattr(exc, "response", None), "status_code", None)
        if isinstance(exc, GatedRepoError) or status in (401, 403):
            print("Cosmos authorization is not available. User must obtain access and log in locally; no agreement was accepted.", flush=True)
            return 2
        raise
    snapshot_download(
        repository, revision=dependency.sha, local_dir=snapshot,
        allow_patterns=["*.json", "*.safetensors", "*.txt", "*.jinja", "*.model"], max_workers=2,
    )
    dependency_upstream = {entry.rfilename: entry for entry in dependency.siblings}
    dependency_records = []
    for path in sorted(snapshot.rglob("*")):
        relative = path.relative_to(snapshot)
        if path.is_file() and not any(part.startswith(".") for part in relative.parts):
            entry = dependency_upstream[relative.as_posix()]
            actual_hash = sha256(path)
            if path.is_symlink() or (entry.size is not None and path.stat().st_size != entry.size):
                raise ValueError("Cosmos artifact is not a regular file of the declared size")
            if entry.lfs is not None and actual_hash != entry.lfs.sha256:
                raise ValueError("Cosmos artifact content does not match upstream SHA256")
            dependency_records.append({
                "path": str(path.relative_to(checkpoint)), "sha256": actual_hash,
                "size_bytes": path.stat().st_size,
            })
    # Official GR00T requests the backbone by its model ID without a revision.
    # Pin the offline Hub name to the exact revision we downloaded and record it.
    ref = snapshot.parent.parent / "refs/main"
    ref.parent.mkdir(parents=True, exist_ok=True)
    ref.write_text(dependency.sha)
    dependency_records.append({"path": str(ref.relative_to(checkpoint)), "sha256": sha256(ref),
                               "size_bytes": ref.stat().st_size})
    installation["files"] = records + dependency_records
    installation["dependencies"] = [{"repository": repository, "revision": dependency.sha,
                                      "snapshot_path": str(snapshot.relative_to(checkpoint))}]
    write_json(manifest_path, installation)
    print(f"Verified Cosmos dependency at {dependency.sha}. Offline inference assets are complete.", flush=True)
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as exc:
        # Avoid echoing request objects, tokens, or signed download URLs.
        print(f"Asset preparation failed ({type(exc).__name__}); rerun to resume.", file=sys.stderr)
        raise SystemExit(1)
