"""Install one held RoboDojo worker and probe it on CPU without initializing Kit, CUDA or a model."""

from hashlib import sha256
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile


ROOT = Path("/app")
BUILD = Path("/opt/native-build")
BASE = ROOT / ".runtimes/python/worker/bin/python3.11"
SOURCES = ROOT / ".runtimes/sources"
BENCH = "robodojo"
POLICY = "policy-robodojo-pi05"
ROLES = {BENCH: "bench-robodojo", POLICY: "policy-pi05-robodojo"}


def pip(python):
    # The policy lock deliberately has no pip. The locked CPython base supplies the installer.
    return [BASE, "-I", "-B", "-m", "pip", "--disable-pip-version-check", "--no-cache-dir", "--python", python]


def install_wheels(runtime):
    name = runtime["name"]
    python = ROOT / ".runtimes/envs" / name / "bin/python"
    lock = BUILD / "locks" / (name + ".txt")
    if (name not in ROLES or runtime["python"] != str(BASE) or runtime["version"] != "3.11"
            or sha256(lock.read_bytes()).hexdigest() != runtime["lock_sha256"]):
        raise ValueError("Unregistered RoboDojo dependency layer")
    subprocess.run([BASE, "-I", "-m", "venv", "--without-pip", python.parent.parent], check=True)
    # Both roles have exactly one recorded upstream conflict. The complete diagnostic,
    # versions and the original profile are checked again after editable installation.
    subprocess.run([*pip(python), "install", "--no-index", "--no-deps", "--no-compile", "--require-hashes",
                    "--only-binary=:all:", "--find-links=/opt/native-wheels", "-r", lock], check=True)
    for path in (python.parent, python.parent.parent / "lib/python3.11/site-packages"):
        os.chown(path, 1000, 1000)


def install_sources(python, runtime, proof):
    backend = Path("/opt/dojo-backend")
    packages = runtime["editable_sources"]
    if (bool(proof["backend"]) != (runtime["name"] == POLICY)
            or {p.name for p in backend.glob("*.whl")} != proof["backend"].keys()):
        raise ValueError("Unexpected RoboDojo editable backend")
    with tempfile.TemporaryDirectory() as tmp:
        env = dict(os.environ, PYTHONPATH="", CUROBO_USE_PYBIND="0")
        if proof["backend"]:
            subprocess.run([BASE, "-I", "-B", "-m", "pip", "install", "--no-index", "--no-cache-dir",
                            "--no-deps", "--no-compile", "--only-binary=:all:", "--require-hashes",
                            "--find-links", backend, "-r", backend / "requirements.txt", "--target", tmp], check=True)
            env["PYTHONPATH"] = tmp
        for package in packages:
            subprocess.run([*pip(python), "install", "--no-deps", "--no-index", "--no-compile", "--no-build-isolation",
                            "--use-pep517", "--editable", SOURCES / package["directory"]], env=env, check=True)
    subprocess.run([python, "-I", "-B", BUILD / "install_native.py", "--verify-editables", json.dumps(packages)],
                   check=True)


def check_diagnostics(status, output, reviewed, observed):
    row, = reviewed["exceptions"]
    owner, requirement = row["package"], row["requirement"]
    key = "fastapi" if owner == "isaacsim-kernel" else "rerun-sdk"
    expected = f"{owner} {row['version']} has requirement {requirement}, but you have {key} {row['selected']}."
    exclusion = {"package": owner, "requirement": requirement, "installed": row["selected"]}
    if (row["status"] != "recorded-conflict" or status != 1 or output.splitlines() != [expected]
            or observed["environment"] != reviewed["profile"] or observed["passed"] is not True
            or observed["failures"] or observed["upstream_compatibility_exceptions"] != [exclusion]):
        raise ValueError("Unexpected RoboDojo dependency diagnostic or profile change")


def check_worker(name):
    import torch

    if torch.ones(2, device="cpu").sum().item() != 2 or torch.cuda.is_initialized():
        raise ValueError("Expected CPU-only tensor checks")
    if name == BENCH:
        from fastapi import FastAPI
        from fastapi.testclient import TestClient

        app = FastAPI()

        @app.get("/probe/{value}")
        def probe(value: int):
            return {"value": value}

        with TestClient(app) as client:
            result = client.get("/probe/7")
            if result.status_code != 200 or result.json() != {"value": 7} or client.get("/probe/x").status_code != 422:
                raise ValueError("FastAPI and Starlette did not pass the in-process request check")
    else:
        # Import the policy's actual model configuration. Torch initializes its
        # cache path here, before the first request or checkpoint restore.
        import pwd

        import openpi
        import openpi_client
        from openpi.policies import policy_config

        if (os.getuid(), os.getgid()) != (1000, 1000) or not pwd.getpwuid(os.getuid()).pw_name:
            raise ValueError("Expected a named unprivileged RoboDojo policy user")
        for module in (openpi, openpi_client, policy_config):
            if not Path(module.__file__).resolve(strict=True).is_relative_to(SOURCES / "robodojo-source/XPolicyLab"):
                raise ValueError("Unexpected XPolicyLab provider")
    if any(name in sys.modules for name in ("isaacsim", "omni", "omni.kit")) or torch.cuda.is_initialized():
        raise ValueError("Unexpected simulator or CUDA initialization")


def bind_assets(root):
    """Reserve the native source's relative link. The assets arrive on a separate read-only mount."""
    from local_platform.robodojo.contracts import ASSET_REVISION

    spec = json.loads((root / "config/runtime-specs/robodojo/asset-source.json").read_bytes())
    if spec["revision"] != ASSET_REVISION:
        raise ValueError("RoboDojo asset revision differs from the native contract")
    source = root / ".runtimes/sources/robodojo-source"
    if source.resolve(strict=True) != source:
        raise ValueError("Expected the staged RoboDojo source directory")
    assets = root / ".runtimes/assets/robodojo" / ASSET_REVISION / "Assets"
    (source / "Assets").symlink_to(os.path.relpath(assets, source), target_is_directory=True)


def verify(python, runtime, proof):
    from packaging.utils import canonicalize_name
    from local_platform.robodojo.preflight import inspect_runtimes
    from local_platform.robodojo.sources import verify_sources
    from scripts.setup.check_runtime_dependencies import inspect

    name = runtime["name"]
    raw = (ROOT / "config/runtime-specs/dependency-profiles.json").read_bytes()
    if sha256(raw).hexdigest() != proof["profile"]["sha256"]:
        raise ValueError("Changed RoboDojo dependency profile")
    observed = inspect(ROOT, name, json.loads(raw)["profiles"])
    result = subprocess.run([*pip(python), "check"], stdout=subprocess.PIPE, text=True, timeout=90)
    print(result.stdout, end="")
    check_diagnostics(result.returncode, result.stdout, proof["profile"], observed)
    identity = inspect_runtimes(ROOT, only=name)[name]
    versions = {canonicalize_name(k): v for k, v in identity["versions"].items()}
    expected = {**proof["packages"], **{p["distribution"]: p["version"] for p in runtime["editable_sources"]}}
    if identity["python_version"] != "3.11.16" or versions != expected:
        raise ValueError("RoboDojo interpreter or installed inventory differs from its registered pins")
    source = SOURCES / "robodojo-source"
    files = json.loads((ROOT / "config/runtime-specs/policy-robodojo-pi05/source.json").read_bytes())["files_sha256"]
    if len(files) != proof["policy_files"] or any(
            (source / path).resolve(strict=True) != source / path
            or sha256((source / path).read_bytes()).hexdigest() != digest for path, digest in files.items()):
        raise ValueError("Changed RoboDojo policy sources")
    if name == BENCH:
        bind_assets(ROOT)
        verify_sources(source)
        subprocess.run([python.parent / "ffmpeg", "-nostdin", "-version"], stdout=subprocess.DEVNULL,
                       check=True, timeout=15)
    subprocess.run([python, "-I", "-B", __file__, "--worker", name], check=True, timeout=120)
    print(name, len(versions), "installed distributions verified. No simulation or inference was run.")


def main():
    if sys.argv[1:] == ["--wheels"] and os.getuid() == 0:
        runtime, = json.loads((BUILD / "dependencies.json").read_bytes())["runtimes"]
        install_wheels(runtime)
        return
    if (os.getuid(), os.getgid()) != (1000, 1000):
        raise ValueError("Run RoboDojo editable builds and checks as the image worker")
    inventory = json.loads((BUILD / "inventory.json").read_bytes())
    runtime, = inventory["runtimes"]
    name, proof = runtime["name"], inventory["robodojo"]
    python = ROOT / ".runtimes/envs" / name / "bin/python"
    if proof["role"] != ROLES[name] or proof["profile"]["profile"] != name:
        raise ValueError("Mismatched RoboDojo role and environment")
    if sys.argv[1:] == ["--sources"]:
        install_sources(python, runtime, proof)
    elif sys.argv[1:] == ["--verify", name] and Path(sys.prefix) == ROOT / ".venv":
        verify(python, runtime, proof)
    elif sys.argv[1:] == ["--worker", name] and sys.executable == str(python):
        check_worker(name)
    else:
        raise ValueError("Unexpected RoboDojo build step or interpreter")


if __name__ == "__main__":
    main()
