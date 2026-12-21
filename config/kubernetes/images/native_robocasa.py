"""Check the isolated RoboCasa simulator inside its native image before any asset mounts."""

from hashlib import sha256
import json
import os
from pathlib import Path
import subprocess
import sys


PROJECT = Path("/app")
SOURCES = PROJECT / ".runtimes/sources"
EDITABLES = {
    "robocasa": ("robocasa-source", "1.0.1"),
    "robosuite": ("robocasa-robosuite-source", "1.5.2"),
}
MISSING = {"lerobot==0.3.3", "tianshou==0.4.10"}


def check_diagnostics(status, output, profile):
    """Keep the complete pip diagnostics and check the precise simulator exceptions separately."""
    expected = sorted(f"robocasa 1.0.1 requires {req.split('==')[0]}, which is not installed." for req in MISSING)
    if status != 1 or sorted(output.splitlines()) != expected:
        raise ValueError("Unexpected RoboCasa pip check result")
    absent = profile["upstream_compatibility_exceptions"]
    if (profile["passed"] is not True or profile["failures"] or len(absent) != len(MISSING)
            or {row["requirement"] for row in absent} != MISSING
            or any(row["package"] != "robocasa" or row["installed"] is not None for row in absent)):
        raise ValueError("Installed upstream declarations differ from the simulation profile")


def required_versions(root):
    from packaging.utils import canonicalize_name
    from scripts.dev.wheel_inputs import locked_wheel_requirements

    family = root / "config/runtime-specs/robocasa"
    runtime = json.loads((family / "image-inputs/evaluation.json").read_bytes())["runtime"]
    content = (family / runtime["lock"]).read_bytes()
    if sha256(content).hexdigest() != runtime["lock_sha256"]:
        raise ValueError("RoboCasa wheel lock changed")
    pins = {name: version for name, (_, version) in EDITABLES.items()}
    for row in locked_wheel_requirements(content):
        name, version = row.split()[0].split("==")
        key = canonicalize_name(name.partition("[")[0])
        if key in pins:
            raise ValueError("Duplicate RoboCasa distribution")
        pins[key] = version
    return pins


def check_identity(expected, identity):
    files = {"robocasa": identity["source"]["files_sha256"], "robosuite": identity["robosuite_source"]["files_sha256"]}
    if (files != expected["files_sha256"] or identity["controller_config_sha256"] != expected["controller_sha256"]
            or identity["requirements_drift"]):
        raise ValueError("Installed simulator or controller differs from staged sources")


def check_registry(gym, evaluator, protocol):
    rows = protocol["configurations"]
    if (evaluator.gym is not gym or not callable(evaluator.eval_env)
            or len(rows) != 50 or len({row["task_id"] for row in rows}) != len(rows)):
        raise ValueError("Expected the registered 50-task RoboCasa evaluator")
    for row in rows:
        name = row["task_id"]
        if gym.spec("robocasa/" + name).id != "robocasa/" + name or evaluator.get_task_horizon(name) != row["max_steps"]:
            raise ValueError("RoboCasa Gym entry or native horizon changed: " + name)


def check_solver(suite, solver, version):
    """pip check ignores extras. The installed controller requires the quadprog backend."""
    from packaging.requirements import Requirement
    from packaging.utils import canonicalize_name

    selected, = (r for r in map(Requirement, suite.requires) if canonicalize_name(r.name) == "qpsolvers")
    active = [r for r in map(Requirement, solver.requires)
              if r.marker and r.marker.evaluate({"extra": "quadprog"}) and not r.marker.evaluate({"extra": ""})]
    if (selected.extras != {"quadprog"} or selected.marker or selected.url
            or not selected.specifier.contains(solver.version, prereleases=True)
            or "quadprog" not in solver.metadata.get_all("Provides-Extra", [])
            or len(active) != 1 or canonicalize_name(active[0].name) != "quadprog" or active[0].url or active[0].extras
            or not active[0].specifier.contains(version, prereleases=True)):
        raise ValueError("RoboCasa requires the registered qpsolvers quadprog backend")


def worker(proof):
    from importlib.metadata import distribution, version

    from config.kubernetes.images.install_native import verify_editables
    from local_platform.evaluation_protocols import get_protocol
    from local_platform.robocasa_execution import native, reference
    from local_platform.rpc import policy_pb2_grpc
    import imageio_ffmpeg

    if Path(sys.prefix) != PROJECT / ".runtimes/envs/robocasa" or not policy_pb2_grpc.__file__:
        raise ValueError("Expected the simulation worker and RPC bindings")
    verify_editables([{"directory": directory, "distribution": name, "version": version}
                      for name, (directory, version) in EDITABLES.items()])
    check_solver(distribution("robosuite"), distribution("qpsolvers"), version("quadprog"))
    native.NativeRoboCasa._exclusive()
    os.environ.setdefault("MUJOCO_GL", "egl")
    source, _, identity = native.inspect_runtime(SOURCES / "robocasa-source", "OpenFridgeDrawer", "pretrain")
    check_identity(proof, identity)
    # Import in the dedicated worker only. No Gym construction, asset access or policy calls.
    gym = native._load(source, identity)
    evaluator = reference.load_evaluator(SOURCES / "openpi-robocasa-source")
    check_registry(gym, evaluator, get_protocol("robocasa-pretrain-default.v4"))
    if {"tianshou", "lerobot"} & sys.modules.keys():
        raise ValueError("Unexpected training or conversion module in the simulator")
    print("RoboCasa evaluator loaded, verified 50 Gym registrations and horizons")
    media = PROJECT / ".runtimes/tools/bin/ffmpeg"
    if media.is_symlink() or not media.samefile(imageio_ffmpeg.get_ffmpeg_exe()):
        raise ValueError("Expected the simulator's locked recorder")
    subprocess.run([media, "-nostdin", "-version"], check=True, stdout=subprocess.DEVNULL, timeout=15)


def platform(proof):
    from local_platform.native.runtime_identity import inspect_environment
    from local_platform.robocasa_execution import policy
    from local_platform.runtime_paths import runtime_python
    from scripts.setup.check_runtime_dependencies import inspect

    if Path(sys.prefix) != PROJECT / ".venv":
        raise ValueError("Expected the image platform interpreter")
    modules = {name: SOURCES / directory / name for name, (directory, _) in EDITABLES.items()}
    inspect_environment(PROJECT, "robocasa", allowed_sources=tuple(p.parent for p in modules.values()),
                        modules=modules, pins=required_versions(PROJECT), python_version="3.11.16")
    source = SOURCES / "openpi-robocasa-source"
    policy._inventory(source, policy._specifications()[0]["files"], source=True)
    raw = (PROJECT / "config/runtime-specs/dependency-profiles.json").read_bytes()
    if (sha256(raw).hexdigest() != proof["profile_sha256"]
            or sha256((source / "installation.json").read_bytes()).hexdigest() != proof["receipt_sha256"]):
        raise ValueError("Changed simulation profile or fork receipt")
    python = runtime_python(PROJECT, "robocasa")
    result = subprocess.run([python, "-I", "-B", "-m", "pip", "check"], stdout=subprocess.PIPE, text=True, timeout=60)
    print(result.stdout, end="")
    check_diagnostics(result.returncode, result.stdout, inspect(PROJECT, "robocasa", json.loads(raw)["profiles"]))
    subprocess.run([python, "-B", __file__, "--worker"], check=True, timeout=90)


if __name__ == "__main__":
    if (os.getuid(), os.getgid()) != (1000, 1000) or sys.argv[1:] not in ([], ["--worker"]):
        raise ValueError("RoboCasa image checks must use the unprivileged image account")
    evidence = json.loads(Path("/opt/native-build/inventory.json").read_bytes())["robocasa_simulation"]
    (worker if sys.argv[1:] else platform)(evidence)
