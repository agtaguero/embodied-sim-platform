#!/usr/bin/env python3
"""Prepare a separate LIBERO client matching the pinned OpenPI Docker inputs.

Does not import a simulator, load a model, or modify an existing runtime.
The official dependency pins are preserved; resolved transitives are hashed.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys

OPENPI_REVISION = "215abfb217dbac7d5f1273282331b9b1866c0479"
LIBERO_REVISION = "f78abd68ee283de9f9be3c8f7e2a9ad60246e95c"
# These are immutable source-manifest names, not executable legacy paths.
# Only these three dependency inputs may be located in the current source tree.
DEPENDENCY_INPUT_LOCATIONS = {
    ".runtimes/openpi-source/examples/libero/requirements.txt":
        ".runtimes/sources/openpi-source/examples/libero/requirements.txt",
    ".runtimes/libero-pi05-official-source/requirements.txt":
        ".runtimes/sources/libero-pi05-official-source/requirements.txt",
    ".runtimes/openpi-source/packages/openpi-client/pyproject.toml":
        ".runtimes/sources/openpi-source/packages/openpi-client/pyproject.toml",
}


def sha(path):
    value = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            value.update(block)
    return value.hexdigest()


def verify_dependency_inputs(root: Path, expected: dict[str, str]) -> dict[str, str]:
    """Check unchanged source bytes and report their current physical locations."""
    if not isinstance(expected, dict) or set(expected) != set(DEPENDENCY_INPUT_LOCATIONS):
        raise RuntimeError("Frozen official dependency input names changed")
    current = {}
    for logical_name, location in DEPENDENCY_INPUT_LOCATIONS.items():
        digest = sha(root / location)
        if digest != expected[logical_name]:
            raise RuntimeError("Frozen official dependency input changed: " + logical_name)
        current[location] = digest
    return current


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project-root", type=Path, required=True)
    args = parser.parse_args()
    root = args.project_root.resolve()
    output = root / ".local-data/validation/libero-full-regression-20261105/environment"
    output.mkdir(parents=True, exist_ok=True)
    source = root / ".runtimes/sources/libero-pi05-official-source"
    prior = root / ".runtimes/sources/libero-source"
    openpi = root / ".runtimes/sources/openpi-source"
    runtime = root / ".runtimes/envs/libero-pi05-official"
    uv = root / ".runtimes/tools/bin/uv"
    env = dict(os.environ, UV_CACHE_DIR=str(root / ".cache/uv"),
               UV_PYTHON_INSTALL_DIR=str(root / ".runtimes/python"),
               UV_PYTHON_DOWNLOADS="automatic", UV_LINK_MODE="copy",
               PYTHONNOUSERSITE="1", PIP_CACHE_DIR=str(root / ".cache/pip"),
               UV_HTTP_RETRIES="8", UV_HTTP_TIMEOUT="180")
    for name in ("PYTHONPATH", "PYTHONHOME", "VIRTUAL_ENV", "CONDA_PREFIX"):
        env.pop(name, None)

    def run(name, command):
        print(name, flush=True)
        logfile = output / (name + ".log")
        attempt = 1
        while logfile.exists():
            attempt += 1
            logfile = output / f"{name}-{attempt}.log"
        with logfile.open("x") as log:
            subprocess.run([str(x) for x in command], env=env, stdout=log,
                           stderr=subprocess.STDOUT, check=True)

    def git(where, *words):
        return subprocess.check_output(["git", "-C", str(where), *words], text=True).strip()

    if git(openpi, "rev-parse", "HEAD") != OPENPI_REVISION:
        raise RuntimeError("OpenPI source revision changed")
    if git(openpi, "status", "--porcelain", "--untracked-files=no"):
        raise RuntimeError("OpenPI tracked source is dirty")
    if git(openpi, "ls-tree", "HEAD", "third_party/libero").split()[2] != LIBERO_REVISION:
        raise RuntimeError("Pinned OpenPI LIBERO submodule identity changed")
    if not source.exists():
        run("clone-source", ["git", "clone", "--no-hardlinks", "--no-checkout", prior, source])
        run("checkout-source", ["git", "-C", source, "checkout", "--detach", LIBERO_REVISION])
    if git(source, "rev-parse", "HEAD") != LIBERO_REVISION or git(source, "status", "--porcelain", "--untracked-files=no"):
        raise RuntimeError("Dedicated LIBERO source has an unexpected identity or tracked changes")
    trees = {}
    for folder in ("assets", "init_files", "bddl_files"):
        rel = "libero/libero/" + folder
        expected_tree = git(source, "rev-parse", "HEAD:" + rel)
        retained_tree = git(prior, "rev-parse", "HEAD:" + rel)
        files = []
        for path in sorted((source / rel).rglob("*")):
            if not path.is_file():
                continue
            relative = path.relative_to(source).as_posix()
            digest = sha(path)
            if digest != sha(prior / relative):
                raise RuntimeError("Existing and official input bytes differ: " + relative)
            files.append({"path": relative, "sha256": digest, "bytes": path.stat().st_size})
        trees[folder] = {"official_git_tree": expected_tree, "retained_git_tree": retained_tree,
                         "identical_git_trees": expected_tree == retained_tree, "files": files}
    (output / "source-inputs.json").write_text(json.dumps(trees, indent=2) + "\n")
    run("python-install", [uv, "python", "install", "3.8"])
    if not runtime.exists():
        run("venv", [uv, "venv", "--python", "3.8", runtime])
    python = runtime / "bin/python"
    lock = output / "requirements.lock"
    profile = Path(__file__).resolve().parents[2] / "config/runtime-specs/libero-pi05-official"
    frozen = json.loads((profile / "source.json").read_text())
    bundled_lock = profile / "requirements.lock.txt"
    if sha(bundled_lock) != frozen["requirements_sha256"]:
        raise RuntimeError("Frozen official dependency inputs or hash lock changed")
    verified_inputs = verify_dependency_inputs(root, frozen["inputs"])
    if lock.exists() and sha(lock) != frozen["requirements_sha256"]:
        raise RuntimeError("Existing environment lock differs; use a separately reviewed environment")
    if not lock.exists():
        lock.write_bytes(bundled_lock.read_bytes())
    run("install", [uv, "pip", "sync", "--python", python, "--require-hashes", lock,
                     "--extra-index-url", "https://download.pytorch.org/whl/cu113",
                     "--index-strategy", "unsafe-best-match"])
    run("check", [uv, "pip", "check", "--python", python])
    run("freeze", [uv, "pip", "freeze", "--python", python])
    probe = "import importlib.metadata as m,json,sys; print(json.dumps({'python':sys.version,'packages':{d.metadata['Name']:d.version for d in m.distributions()}},sort_keys=True))"
    versions = json.loads(subprocess.check_output([str(python), "-c", probe], env=env, text=True))
    expected = {"robosuite": "1.4.1", "mujoco": "3.2.3", "numpy": "1.22.4", "torch": "1.11.0+cu113"}
    if sys.version_info < (3, 8) or not versions["python"].startswith("3.8."):
        raise RuntimeError("Dedicated environment is not Python 3.8")
    for name, version in expected.items():
        if versions["packages"].get(name) != version:
            raise RuntimeError("Official dependency pin changed: " + name)
    config = output / "libero-config"
    config.mkdir(exist_ok=True)
    native_root = source / "libero/libero"
    paths = {"benchmark_root": native_root, "bddl_files": native_root / "bddl_files",
             "init_states": native_root / "init_files", "assets": native_root / "assets",
             "datasets": source / "libero/datasets"}
    (config / "config.yaml").write_text("".join(f"{key}: {value}\n" for key, value in paths.items()))
    report = {"status": "dependencies_prepared", "simulator_or_model_started": False,
              "python": str(python), "runtime": str(runtime), "source": str(source),
              "openpi_revision": OPENPI_REVISION, "libero_revision": LIBERO_REVISION,
              "requirements_sha256": sha(lock), "versions": versions,
              "inputs": verified_inputs,
              "dockerfile_sha256": sha(openpi / "examples/libero/Dockerfile"),
              "launch_environment": {"LIBERO_CONFIG_PATH": str(config), "MUJOCO_GL": "egl",
                 "PYTHONPATH": str(source) + ":" + str(openpi / "packages/openpi-client/src")},
              "scope": "Official Python dependency inputs and source; host OS/CUDA image not reproduced."}
    (output / "environment.json").write_text(json.dumps(report, indent=2) + "\n")
    print(json.dumps({key: report[key] for key in ("status", "python", "source")}))


if __name__ == "__main__":
    main()
