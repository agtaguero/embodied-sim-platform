"""Acquire only pinned RoboDojo assets or the seed-zero inference checkpoint.

Uses the Python standard library, separately from the simulation and policy
environments. No training state is downloaded. Interrupted HTTPS transfers resume
from their saved prefix and are verified before atomic publication.
"""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
import fcntl
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import subprocess
import time
import urllib.error
import urllib.parse
import urllib.request

SPEC_PATH = Path(__file__).resolve().parents[2] / "config/runtime-specs/robodojo/asset-source.json"


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()


def atomic_json(path, value):
    temporary = path.with_name(path.name + ".tmp")
    if temporary.is_symlink() or path.is_symlink():
        raise ValueError("Manifest may not be a symlink")
    with temporary.open("w") as stream:
        json.dump(value, stream, sort_keys=True, indent=2, ensure_ascii=False)
        stream.write("\n")
        stream.flush()
        os.fsync(stream.fileno())
    temporary.replace(path)


def normalize_tree(entries, component):
    prefix = component["prefix"] + "/"
    selected = []
    seen = set()
    for entry in entries:
        if entry.get("type") != "file":
            continue
        name = entry["path"]
        if not name.startswith(prefix):
            raise ValueError("File is outside the frozen source prefix")
        relative = name[len(prefix):]
        if component.get("include") and not any(
            relative == pattern or (pattern.endswith("/") and relative.startswith(pattern))
            for pattern in component["include"]
        ):
            continue
        if (name in seen or "\\" in name or PurePosixPath(name).as_posix() != name
                or any(part in ("", ".", "..") for part in name.split("/"))):
            raise ValueError("Duplicate or unsafe path")
        seen.add(name)
        size = entry["size"]
        oid = entry["oid"]
        if type(size) is not int or size < 0 or not re.fullmatch(r"[0-9a-f]{40}", oid):
            raise ValueError("Invalid Git object metadata")
        record = {"path": name, "size_bytes": size, "git_blob_sha1": oid}
        if entry.get("lfs"):
            lfs = entry["lfs"]
            if lfs["size"] != size or not re.fullmatch(r"[0-9a-f]{64}", lfs["oid"]):
                raise ValueError("Invalid LFS object metadata")
            record["lfs_sha256"] = lfs["oid"]
        selected.append(record)
    return sorted(selected, key=lambda item: item["path"])


def validate_inventory(files, component):
    sha = hashlib.sha256(canonical(files)).hexdigest()
    if (len(files) != component["file_count"]
            or sum(item["size_bytes"] for item in files) != component["total_bytes"]
            or sha != component["inventory_sha256"]):
        raise ValueError("Remote inventory differs from the reviewed pinned inventory")
    return sha


def fetch_inventory(spec, component):
    prefix = (f"https://huggingface.co/api/datasets/{spec['repository']}/tree/"
              f"{spec['revision']}/{component['prefix']}?")
    url = prefix + "recursive=true&limit=1000"
    entries = []
    for _ in range(100):
        with urllib.request.urlopen(url, timeout=90) as response:
            payload = response.read(16 * 1024**2 + 1)
            if len(payload) > 16 * 1024**2:
                raise ValueError("Metadata response exceeds limit")
            page = json.loads(payload)
            if not isinstance(page, list) or len(page) > 1000:
                raise ValueError("Unexpected metadata page")
            entries.extend(page)
            links = response.headers.get("Link", "")
        next_urls = [part.split("<", 1)[1].split(">", 1)[0]
                     for part in links.split(",") if 'rel="next"' in part]
        if not next_urls:
            return normalize_tree(entries, component)
        if len(next_urls) != 1 or not next_urls[0].startswith(prefix):
            raise ValueError("Unexpected metadata pagination origin")
        url = next_urls[0]
    raise ValueError("Metadata page limit exceeded")


def safe_target(root, relative):
    target = root / relative
    for part in (target, *target.parents):
        if part == root.parent:
            break
        if part.is_symlink():
            raise ValueError(f"Refusing symlink in download target: {part}")
    if not target.resolve().is_relative_to(root):
        raise ValueError("Download target escapes destination")
    return target


def verify_file(path, item):
    if not path.is_file() or path.is_symlink() or path.stat().st_size != item["size_bytes"]:
        raise ValueError(f"Missing file or size mismatch: {item['path']}")
    sha = hashlib.sha256()
    git_sha = hashlib.sha1(f"blob {item['size_bytes']}\0".encode())
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(8 * 1024**2), b""):
            sha.update(block)
            if "lfs_sha256" not in item:
                git_sha.update(block)
    actual = sha.hexdigest()
    if (actual != item["lfs_sha256"] if "lfs_sha256" in item else git_sha.hexdigest() != item["git_blob_sha1"]):
        raise ValueError(f"Remote object digest mismatch: {item['path']}")
    return {**item, "sha256": actual}


def acquire(root, item, spec, offline, transport="https", connections=1):
    target = safe_target(root, item["path"])
    if not target.exists() and not offline:
        target.parent.mkdir(parents=True, exist_ok=True)
        partial = safe_target(root, item["path"] + ".download-part")
        url = (f"https://huggingface.co/datasets/{spec['repository']}/resolve/{spec['revision']}/"
               + urllib.parse.quote(item["path"], safe="/"))
        if transport == "aria2" and item["size_bytes"] >= 8 * 1024**2:
            partial = safe_target(root, item["path"] + ".aria2-part")
            safe_target(root, item["path"] + ".aria2-part.aria2")
            command = ["aria2c", "--no-conf=true", "--enable-rpc=false", "--check-certificate=true",
                       "--continue=true", "--allow-overwrite=false", "--auto-file-renaming=false",
                       "--file-allocation=none", "--max-concurrent-downloads=1", "--min-split-size=1M",
                       f"--split={connections}", f"--max-connection-per-server={connections}",
                       "--max-tries=5", "--retry-wait=3", "--connect-timeout=20", "--timeout=60",
                       "--summary-interval=0", "--console-log-level=error", "--download-result=hide",
                       "--dir=" + str(target.parent), "--out=" + partial.name]
            if "lfs_sha256" in item:
                command.append("--checksum=sha-256=" + item["lfs_sha256"])
            subprocess.run([*command, url], check=True)
            verified = verify_file(partial, item)
            partial.replace(target)
            return verified
        for attempt in range(6):
            offset = partial.stat().st_size if partial.exists() else 0
            if offset > item["size_bytes"]:
                raise ValueError("Interrupted file exceeds the frozen size")
            try:
                if offset < item["size_bytes"] or not partial.exists():
                    headers = {"Range": f"bytes={offset}-"} if offset else {}
                    with urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=60) as response:
                        if offset and response.status == 206:
                            expected = f"bytes {offset}-{item['size_bytes'] - 1}/{item['size_bytes']}"
                            if response.headers.get("Content-Range") != expected:
                                raise ValueError("Unexpected partial response range")
                            mode = "ab"
                        elif response.status == 200:
                            mode, offset = "wb", 0
                        else:
                            raise ValueError("Unexpected download response status")
                        with partial.open(mode) as stream:
                            while block := response.read(1024**2):
                                offset += len(block)
                                if offset > item["size_bytes"]:
                                    raise ValueError("Download exceeds the frozen size")
                                stream.write(block)
                    if offset != item["size_bytes"]:
                        raise OSError("Incomplete HTTPS response")
                verified = verify_file(partial, item)
                partial.replace(target)
                return verified
            except (OSError, urllib.error.URLError):
                if attempt == 5:
                    raise
                time.sleep(min(8, 2 ** attempt))
    return verify_file(safe_target(root, item["path"]), item)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("component", choices=("assets", "assets-stack-bowls-seed0", "pi05-seed0"))
    parser.add_argument("--destination", required=True, type=Path)
    parser.add_argument("--inventory", type=Path, help="Previously saved normalized inventory; always digest checked")
    parser.add_argument("--workers", type=int, default=8)
    parser.add_argument("--transport", choices=("https", "aria2"), default="https",
                        help="Optional segmented large-file transfer; total connections are bounded at 16")
    parser.add_argument("--verify-only", action="store_true")
    args = parser.parse_args()
    if not 1 <= args.workers <= 16:
        parser.error("workers must be in [1,16]")
    if args.transport == "aria2" and not shutil.which("aria2c"):
        parser.error("aria2 transport requires aria2c")
    spec = json.loads(SPEC_PATH.read_text())
    component = spec["components"][args.component]
    destination = args.destination.absolute()
    if any(path.is_symlink() for path in (destination, *destination.parents)):
        raise ValueError("Destination must use canonical directories")
    destination.mkdir(parents=True, exist_ok=True)
    root = destination.resolve()
    lock_path = safe_target(root, ".robodojo-download.lock")
    with lock_path.open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        inventory_path = safe_target(root, args.component + ".inventory.json")
        saved = args.inventory or (inventory_path if inventory_path.is_file() else None)
        if args.verify_only and saved is None:
            raise ValueError("Offline verification needs a saved inventory")
        files = json.loads(saved.read_text()) if saved else fetch_inventory(spec, component)
        inventory_sha = validate_inventory(files, component)
        missing_bytes = sum(item["size_bytes"] for item in files if not safe_target(root, item["path"]).exists())
        if not args.verify_only and shutil.disk_usage(root).free < missing_bytes + 5 * 1024**3:
            raise ValueError("Insufficient free disk space for the bounded download plus 5 GiB reserve")
        atomic_json(inventory_path, files)
        os.environ["HF_HUB_DISABLE_IMPLICIT_TOKEN"] = "1"
        os.environ["HF_HUB_DISABLE_TELEMETRY"] = "1"
        os.environ["HF_HUB_DISABLE_PROGRESS_BARS"] = "1"
        print(json.dumps({"event": "inventory_verified", "files": len(files),
                          "bytes": component["total_bytes"], "missing_bytes": missing_bytes}), flush=True)
        verified = []
        with ThreadPoolExecutor(max_workers=args.workers) as pool:
            futures = [pool.submit(acquire, root, item, spec, args.verify_only, args.transport,
                                   min(8, 16 // args.workers)) for item in files]
            try:
                for future in as_completed(futures):
                    verified.append(future.result())
                    if len(verified) % 500 == 0 or len(verified) == len(files):
                        print(json.dumps({"event": "verified", "files": len(verified),
                                          "bytes": sum(item["size_bytes"] for item in verified)}), flush=True)
            except BaseException:
                for future in futures:
                    future.cancel()
                raise
        installation = {"schema": "robodojo-asset-installation.v1", "component": args.component,
                        "repository": spec["repository"], "revision": spec["revision"],
                        "inventory_sha256": inventory_sha, "total_bytes": component["total_bytes"],
                        "files": sorted(verified, key=lambda item: item["path"]),
                        "native_execution_validated": False, "model_inference_validated": False}
        atomic_json(safe_target(root, args.component + ".installation.json"), installation)
        print(json.dumps({"event": "installation_verified", "component": args.component,
                          "sha256": hashlib.sha256(canonical(installation)).hexdigest()}), flush=True)


if __name__ == "__main__":
    main()
