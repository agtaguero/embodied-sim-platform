"""Install the exact official GR00T CUDA wheels, with verified local reuse."""
from __future__ import annotations

import argparse
import importlib.metadata
import json
from pathlib import Path
import shutil
import subprocess
import sys
import time
import tomllib
from urllib.parse import unquote, urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))
from scripts.setup.bootstrap_tools import download, sha256


def official_wheels(project, lock):
    wheels = json.loads((project / "config/runtime-specs/policy-groot17/pinned-wheels.json").read_text())
    if [entry["package"] for entry in wheels] != ["torch", "torchvision", "flash-attn"]:
        raise ValueError("Incomplete GR00T wheel specification")
    for entry in wheels:
        name = entry["package"]
        matches = [wheel for package in lock["package"]
                   if package["name"] == name and package["version"] == entry["version"]
                   for wheel in package.get("wheels", []) if wheel.get("url") == entry["url"]]
        if (len(matches) != 1 or matches[0]["hash"] != "sha256:" + entry["sha256"]
                or matches[0].get("size", entry["size_bytes"]) != entry["size_bytes"]):
            raise ValueError(f"Released {name} wheel differs from the official source lock")
    return wheels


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
    wheels = official_wheels(project, lock)
    for wheel in wheels:
        name, version, expected = wheel["package"], wheel["version"], wheel["sha256"]
        filename = unquote(urlsplit(wheel["url"]).path.rsplit("/", 1)[-1])
        path = wheelhouse / filename
        if path.is_file():
            if sha256(path) != expected:
                raise ValueError(f"Existing local {name} wheel does not match the official SHA256")
        elif not shutil.which("aria2c"):
            download(wheel["url"], path, expected)
        else:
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
        if path.stat().st_size != wheel["size_bytes"]:
            raise ValueError(f"Official {name} wheel size mismatch")
        subprocess.run([str(args.uv), "pip", "install", "--python", str(runtime), "--no-deps", str(path)], check=True)
    for wheel in wheels:
        if importlib.metadata.version(wheel["package"]) != wheel["version"]:
            raise ValueError(f"Installed {wheel['package']} differs from its exact official build")
    print("Exact official CUDA wheels installed; no models loaded or GPU context allocated.", flush=True)


if __name__ == "__main__":
    main()
