"""Install the exact official GR00T CUDA wheels, with verified local reuse."""
from __future__ import annotations

import argparse
import hashlib
import importlib.metadata
import json
from pathlib import Path
import shutil
import subprocess
import time
import tomllib
from urllib.parse import unquote, urlsplit

PINNED = {"torch": "2.9.0+cu128", "torchvision": "0.24.0+cu128", "flash-attn": "2.8.3"}


def sha256(path):
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(8 * 1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--project-dir", type=Path, required=True)
    parser.add_argument("--uv", type=Path, required=True)
    parser.add_argument("--connections", type=int, default=8, choices=range(1, 17))
    args = parser.parse_args()
    project = args.project_dir.resolve()
    runtime = project / ".runtimes/envs/policy-groot17/bin/python"
    source = project / ".runtimes/sources/groot17-source"
    spec = json.loads((project / "config/runtime-specs/policy-groot17/source.json").read_text())
    revision = subprocess.check_output(["git", "-C", str(source), "rev-parse", "HEAD"], text=True).strip()
    if revision != spec["source_revision"]:
        raise ValueError("Official source differs from the pinned wheel lock")
    lock_bytes = (source / "uv.lock").read_bytes()
    committed_lock = subprocess.check_output(["git", "-C", str(source), "show", "HEAD:uv.lock"])
    if lock_bytes != committed_lock:
        raise ValueError("Official wheel lock has local modifications")
    lock = tomllib.loads(lock_bytes.decode("utf-8"))
    wheelhouse = project / ".cache/wheels/groot17"
    stage = project / ".cache/downloads/groot17-wheels"
    wheelhouse.mkdir(parents=True, exist_ok=True)
    stage.mkdir(parents=True, exist_ok=True)
    selected = []
    for name, version in PINNED.items():
        candidates = [wheel for package in lock["package"]
            if package["name"] == name and package["version"] == version
            for wheel in package.get("wheels", [])
            if "url" in wheel and "cp312" in wheel["url"] and "x86_64" in wheel["url"]
            and ("manylinux" in wheel["url"] or "linux_x86_64" in wheel["url"])]
        if len(candidates) != 1:
            raise ValueError(f"Expected exactly one official CPython 3.12 Linux wheel for {name}")
        wheel = candidates[0]
        filename = unquote(urlsplit(wheel["url"]).path.rsplit("/", 1)[-1])
        expected = wheel["hash"].removeprefix("sha256:")
        path = wheelhouse / filename
        if path.is_file() and sha256(path) != expected:
            raise ValueError(f"Existing local {name} wheel does not match the official SHA256")
        if not path.is_file():
            if not shutil.which("aria2c"):
                # uv enforces the same lock hash when the ranged downloader is absent.
                subprocess.run([str(args.uv), "pip", "install", "--python", str(runtime),
                    "--no-deps", wheel["url"] + "#sha256=" + expected], check=True)
                selected.append({"package": name, "version": version, "url": wheel["url"], "sha256": expected})
                continue
            partial = stage / filename
            command = ["aria2c", "--continue=true", f"--max-connection-per-server={args.connections}",
                f"--split={args.connections}", "--min-split-size=4M", "--max-concurrent-downloads=1",
                "--file-allocation=none", "--auto-file-renaming=false", "--allow-overwrite=false",
                "--check-integrity=true", f"--checksum=sha-256={expected}", "--timeout=120",
                "--connect-timeout=60", "--max-tries=6", "--retry-wait=5", "--summary-interval=0",
                "--quiet=true", "--dir", str(stage), "--out", filename, wheel["url"]]
            print(f"Fetching official {name} {version}, SHA256 {expected}", flush=True)
            with subprocess.Popen(command, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL) as process:
                last = 0.
                while process.poll() is None:
                    if partial.exists() and time.monotonic() - last >= 60:
                        print(f"{name}: {partial.stat().st_blocks * 512} bytes stored (unverified)", flush=True)
                        last = time.monotonic()
                    time.sleep(2)
                if process.returncode:
                    raise RuntimeError(f"Official {name} download failed with code {process.returncode}")
            if sha256(partial) != expected:
                raise ValueError(f"Official {name} wheel hash mismatch")
            partial.replace(path)
        subprocess.run([str(args.uv), "pip", "install", "--python", str(runtime), "--no-deps", str(path)], check=True)
        selected.append({"package": name, "version": version, "url": wheel["url"],
                         "sha256": expected, "size_bytes": path.stat().st_size})
    for name, version in PINNED.items():
        if importlib.metadata.version(name) != version:
            raise ValueError(f"Installed {name} differs from its exact official build")
    (project / "config/runtime-specs/policy-groot17/pinned-wheels.json").write_text(json.dumps(selected, indent=2) + "\n")
    print("Exact official CUDA wheels installed; no models loaded or GPU context allocated.", flush=True)


if __name__ == "__main__":
    main()
