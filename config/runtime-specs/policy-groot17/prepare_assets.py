"""Fetch only fixed inference artifacts; never accept gated-model agreements."""
from __future__ import annotations

import argparse
from contextlib import contextmanager
import fcntl
import hashlib
import json
import os
from pathlib import Path
import shutil
import re
import signal
import subprocess
import sys
import time
from urllib.parse import urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))
from local_platform.vla.artifacts import digest, validate_installation, validate_release_contract

HUB_ENDPOINT = "https://huggingface.co"
COSMOS_REPOSITORY = "nvidia/Cosmos-Reason2-2B"
# The 18 inference files at the two revisions in source.json, including the offline Hub ref.
RELEASE_FILES_SHA256 = "926ad768b96be59bd133d6625fb627df8539fee22a26a4e8f2e248a8ea78345e"


def verify_existing(checkpoint):
    if not (checkpoint / "installation.json").is_file():
        return False
    try:
        _, inventory = validate_installation(checkpoint, "groot17-libero10")
    except (OSError, ValueError):
        return False  # A partial installation resumes through the upstream installer.
    if inventory != RELEASE_FILES_SHA256:
        return False
    validate_installation(checkpoint, "groot17-libero10", verify_bytes=True)
    return True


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
    staging_directories = {"groot17-downloads": "groot17",
                           "groot17-downloads-parallel": "groot17-parallel"}
    if staging_name not in staging_directories:
        raise ValueError("Unknown task-owned staging directory")
    staging = project / ".cache/downloads" / staging_directories[staging_name]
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
        "--max-tries=6", "--retry-wait=5", "--summary-interval=0", "--quiet=true",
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


def owned_path(project: Path, path: Path, *, directory: bool = False) -> Path:
    """Reject symlinks, hardlinked partials and paths outside this installation."""
    project, path = project.resolve(), Path(path)
    try:
        relative = path.relative_to(project)
    except ValueError:
        raise ValueError("Download path is outside the project") from None
    if ".." in relative.parts:
        raise ValueError("Download path traverses a parent directory")
    current = project
    for index, part in enumerate(relative.parts):
        current = current / part
        if current.is_symlink():
            raise ValueError("Download paths must not contain symlinks")
        if current.exists():
            is_directory = directory or index < len(relative.parts) - 1
            if is_directory and not current.is_dir():
                raise ValueError("Download parent is not a directory")
            if not is_directory and (not current.is_file() or current.stat().st_nlink != 1):
                raise ValueError("Download file must be a regular owned file")
    return path


@contextmanager
def download_lock(project: Path, path: Path):
    """Use the same POSIX lock as Hub/FileLock, without deleting its lock file."""
    owned_path(project, path)
    owned_path(project, path.parent, directory=True).mkdir(parents=True, exist_ok=True)
    with path.open("a+b") as stream:
        try:
            fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise RuntimeError("A downloader still owns this file; stop it before switching download methods") from None
        try:
            yield
        finally:
            fcntl.flock(stream, fcntl.LOCK_UN)


def authorized_cosmos_url(repository: str, revision: str, entry) -> str:
    """Authenticate only the fixed Hub HEAD; never give its Bearer token to aria2."""
    # HF_DEBUG can otherwise log a cURL command containing Authorization headers.
    os.environ["HF_DEBUG"] = "0"
    from huggingface_hub import constants, get_hf_file_metadata, hf_hub_url
    from huggingface_hub.utils import logging as hub_logging
    constants.HF_DEBUG = False
    hub_logging.set_verbosity_error()
    url = hf_hub_url(repository, entry.rfilename, revision=revision, endpoint=HUB_ENDPOINT)
    # This public API follows only relative redirects; cross-host Location is
    # returned without forwarding the authenticated request to that destination.
    try:
        metadata = get_hf_file_metadata(url, token=True, timeout=60, endpoint=HUB_ENDPOINT)
    except Exception:
        # Hub errors may include the request URL or headers in their text.
        raise RuntimeError("Authorized Cosmos metadata request failed; check local Hub access") from None
    if (metadata.commit_hash != revision or metadata.size != entry.size
            or metadata.etag != entry.lfs.sha256):
        raise ValueError("Authorized metadata does not match the fixed Cosmos revision/size/SHA256")
    location = metadata.location
    if (not isinstance(location, str) or len(location) > 16384
            or any(ord(char) <= 32 or ord(char) == 127 for char in location)):
        raise ValueError("Invalid authorized download location")
    parsed = urlsplit(location)
    host = parsed.hostname or ""
    if (parsed.scheme != "https" or parsed.username or parsed.password or parsed.fragment
            or parsed.port not in (None, 443)
            or not (host == "huggingface.co" or host.endswith(".huggingface.co")
                    or host == "hf.co" or host.endswith(".hf.co")) or location == url):
        raise ValueError("Hub did not return an approved HTTPS asset redirect")
    return location


def download_cosmos_tensor(project: Path, snapshot: Path, repository: str, revision: str, entry,
                           *, connections: int = 16, migrate_partial: bool = False) -> None:
    """Resume authorized HTTPS ranges without persisting credentials or signed URLs."""
    project = project.resolve()
    if type(connections) is not int or not 1 <= connections <= 16:
        raise ValueError("Cosmos download connections must be 1..16")
    if (repository != COSMOS_REPOSITORY or not re.fullmatch(r"[0-9a-f]{40}", revision)
            or entry.rfilename != "model.safetensors" or entry.lfs is None
            or not re.fullmatch(r"[0-9a-f]{64}", entry.lfs.sha256)
            or type(entry.size) is not int or not 0 < entry.size <= 30 * 1024**3):
        raise ValueError("Unsupported Cosmos tensor identity")
    expected = entry.lfs.sha256
    fixed_snapshot = (project / ".models/groot17-libero10/libero_10/dependencies/huggingface"
                      / "models--nvidia--Cosmos-Reason2-2B/snapshots" / revision)
    if snapshot != fixed_snapshot:
        raise ValueError("Cosmos snapshot must use the fixed task-owned location")
    owned_path(project, snapshot, directory=True)
    destination = owned_path(project, snapshot / entry.rfilename)
    if destination.is_file() and destination.stat().st_size == entry.size and sha256(destination) == expected:
        return
    staging = project / ".cache/downloads/groot17-cosmos" / revision
    owned_path(project, staging, directory=True).mkdir(parents=True, exist_ok=True)
    partial = owned_path(project, staging / entry.rfilename)
    sidecar = owned_path(project, staging / (entry.rfilename + ".aria2"))
    hub_folder = snapshot / ".cache/huggingface/download"
    # Hold both locks through promotion. The Hub's existing sequential downloader
    # owns this same *.lock; a live download is never interrupted or migrated.
    with download_lock(project, staging / "download.lock"), download_lock(project, hub_folder / (entry.rfilename + ".lock")):
        if sidecar.exists() and not partial.exists():
            raise ValueError("Cosmos resume control file has no matching partial")
        if migrate_partial and not partial.exists():
            candidates = list(hub_folder.glob(f"*.{expected}.incomplete"))
            if len(candidates) > 1:
                raise ValueError("Multiple Hub partials match this tensor; refusing ambiguous migration")
            if candidates:
                previous = owned_path(project, candidates[0])
                if not 0 <= previous.stat().st_size <= entry.size:
                    raise ValueError("Hub partial has an invalid size")
                previous.replace(partial)
                print("Moved the stopped Hub partial into the task-owned Cosmos staging directory.", flush=True)
        if partial.exists() and not 0 <= partial.stat().st_size <= entry.size:
            raise ValueError("Cosmos partial has an invalid size; retained for inspection")
        location = authorized_cosmos_url(repository, revision, entry)
        command = ["aria2c", "--no-conf=true", "--no-netrc=true", "--enable-rpc=false", "--input-file=-",
            "--continue=true", f"--max-connection-per-server={connections}", f"--split={connections}",
            "--min-split-size=4M", "--max-concurrent-downloads=1", "--file-allocation=none",
            "--auto-file-renaming=false", "--allow-overwrite=false", "--check-integrity=true",
            f"--checksum=sha-256={expected}", "--timeout=120", "--connect-timeout=60",
            "--max-tries=5", "--retry-wait=5", "--auto-save-interval=10", "--summary-interval=0",
            "--quiet=true", "--download-result=hide", "--log=/dev/null", "--dir", str(staging), "--out", partial.name]
        # No HF credential environment, HOME/netrc, session export or URL argv.
        # aria2's binary *.aria2 control file contains piece progress, not URLs.
        child_env = {key: value for key, value in os.environ.items() if key in
                     {"PATH", "LANG", "LC_ALL", "LC_CTYPE", "TZ", "SSL_CERT_FILE", "SSL_CERT_DIR",
                      "HTTP_PROXY", "HTTPS_PROXY", "NO_PROXY", "http_proxy", "https_proxy", "no_proxy"}}
        print(f"Downloading Cosmos {entry.rfilename}: {entry.size} bytes, {connections} connections, fixed SHA256 {expected}", flush=True)
        with subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                              env=child_env) as process:
            try:
                process.stdin.write(location.encode("utf-8") + b"\n")
                process.stdin.close()
                last_update = time.monotonic()
                while process.poll() is None:
                    if time.monotonic() - last_update >= 60 and partial.exists():
                        print(f"Cosmos: {partial.stat().st_blocks * 512} bytes stored (unverified)", flush=True)
                        last_update = time.monotonic()
                    time.sleep(2)
                if process.returncode:
                    raise RuntimeError(f"Authorized ranged download failed with exit code {process.returncode}; partial retained")
            except BaseException:
                if process.poll() is None:
                    process.send_signal(signal.SIGINT)  # Let aria2 flush its resume bitmap.
                    try:
                        process.wait(timeout=20)
                    except subprocess.TimeoutExpired:
                        process.kill()
                        process.wait(timeout=10)
                raise
        owned_path(project, partial)
        if not partial.is_file() or partial.stat().st_size != entry.size or sha256(partial) != expected:
            raise ValueError("Cosmos tensor does not match official size/SHA256; partial retained")
        destination.parent.mkdir(parents=True, exist_ok=True)
        partial.replace(destination)
        # A completed aria2 download normally removes its bitmap. Only remove a
        # remaining owned bitmap after the full tensor has passed both checks.
        if sidecar.exists():
            owned_path(project, sidecar).unlink()


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--project-dir", type=Path, default=next(parent for parent in Path(__file__).resolve().parents if (parent / ".sim-platform-root").is_file()))
    parser.add_argument("--cosmos", action="store_true", help="Use existing user authorization to fetch Cosmos")
    parser.add_argument("--cosmos-aria2", action="store_true", help="Use credential-free aria2 ranges for the Cosmos tensor")
    parser.add_argument("--cosmos-connections", type=int, choices=range(1, 17), default=16)
    parser.add_argument("--migrate-cosmos-partial", action="store_true", help="After stopping the Hub downloader, move its partial to aria2 staging")
    args = parser.parse_args()
    if args.cosmos_aria2 and not args.cosmos:
        parser.error("--cosmos-aria2 requires --cosmos")
    if args.migrate_cosmos_partial and not args.cosmos_aria2:
        parser.error("--migrate-cosmos-partial requires --cosmos-aria2")
    if args.cosmos_aria2 and not shutil.which("aria2c"):
        parser.error("--cosmos-aria2 requires aria2c")
    project = args.project_dir.resolve()
    spec = json.loads((project / "config/runtime-specs/policy-groot17/source.json").read_text())
    root = project / ".models/groot17-libero10"
    checkpoint = root / spec["checkpoint_subfolder"]
    if verify_existing(checkpoint):
        print("Verified the installed GR00T and Cosmos release files offline.", flush=True)
        return 0
    cache = project / ".cache/hf-groot17"
    os.environ["HUGGINGFACE_HUB_CACHE"] = str(cache)
    os.environ.setdefault("HF_HUB_DISABLE_XET", "1")
    os.environ.setdefault("HF_XET_CACHE", str(project / ".cache/hf-groot17-xet"))
    os.environ.setdefault("HF_HUB_ETAG_TIMEOUT", "60")
    os.environ.setdefault("HF_HUB_DOWNLOAD_TIMEOUT", "120")
    os.environ["HF_DEBUG"] = "0"
    os.environ["HF_HUB_VERBOSITY"] = "error"
    # Deliberately leave HF_HOME unchanged: the user's credential stays in place.
    from huggingface_hub import HfApi, hf_hub_download, snapshot_download
    from huggingface_hub.errors import GatedRepoError, HfHubHTTPError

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
        "source_path": str(project / ".runtimes/sources/groot17-source"),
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
        dependency = HfApi(endpoint=HUB_ENDPOINT).model_info(repository, revision=spec["gated_dependency_revision"], files_metadata=True)
        if dependency.sha != spec["gated_dependency_revision"]:
            raise ValueError("Cosmos metadata returned a different revision")
        snapshot = dependency_cache / ("models--" + repository.replace("/", "--")) / "snapshots" / dependency.sha
        # A metadata response alone does not establish gated access. This small
        # authenticated file request succeeds only after the user has access.
        hf_hub_download(repository, "config.json", revision=dependency.sha, local_dir=snapshot, endpoint=HUB_ENDPOINT)
    except (GatedRepoError, HfHubHTTPError) as exc:
        status = getattr(getattr(exc, "response", None), "status_code", None)
        if isinstance(exc, GatedRepoError) or status in (401, 403):
            print("Cosmos authorization is not available. User must obtain access and log in locally; no agreement was accepted.", flush=True)
            return 2
        raise
    dependency_upstream = {entry.rfilename: entry for entry in dependency.siblings}
    if args.cosmos_aria2:
        download_cosmos_tensor(project, snapshot, repository, dependency.sha, dependency_upstream["model.safetensors"],
                               connections=args.cosmos_connections, migrate_partial=args.migrate_cosmos_partial)
    snapshot_download(
        repository, revision=dependency.sha, local_dir=snapshot,
        allow_patterns=["*.json", "*.safetensors", "*.txt", "*.jinja", "*.model"],
        ignore_patterns=["*.safetensors"] if args.cosmos_aria2 else None, max_workers=2, endpoint=HUB_ENDPOINT,
    )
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
    validate_release_contract(installation, "groot17-libero10")
    if digest(sorted(installation["files"], key=lambda entry: entry["path"])) != RELEASE_FILES_SHA256:
        raise ValueError("GR00T and Cosmos inference files differ from the fixed releases")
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
