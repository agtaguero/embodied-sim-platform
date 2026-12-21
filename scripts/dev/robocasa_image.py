"""Stage the registered simulation-only RoboCasa image using the standard-library builder."""

from hashlib import sha256
import json
import re

if __package__:
    from . import build_capability_image as build, openpi_sources as fork
else:
    import build_capability_image as build
    import openpi_sources as fork


ROLES = {"bench-robocasa": "robocasa", "policy-openpi-robocasa": "policy-pi05-robocasa"}
PROJECTS = {
    "robocasa-source": ("robocasa", "1.0.1"),
    "robocasa-robosuite-source": ("robosuite", "1.5.2"),
}
MISSING = ["lerobot==0.3.3", "tianshou==0.4.10"]
SPECS = "config/runtime-specs/"


def simulation_inputs(read, recipe, source):
    """The existing worker installs both editables and checks the two exact upstream diagnostics."""
    selected = json.loads(read(SPECS + "robocasa/image-inputs/evaluation.json"))
    trees = json.loads(read(SPECS + "robocasa/image-inputs/sources.lock.json"))
    runtime, = recipe["runtimes"]
    if (selected["schema"] != "sim-platform-robocasa-image-inputs.v1"
            or trees["schema"] != "sim-platform-evaluation-git.v1"
            or not trees["role"] == selected["role"] == "bench-robocasa"
            or selected["entrypoint"] != ["python", "-m", "local_platform.cluster_pod"]
            or any(recipe[k] != selected[k] for k in ("base_image", "runtime_python_image", "system_packages"))
            or runtime != selected["runtime"] or runtime["version"] != "3.11" or runtime["name"] != "robocasa"
            or not runtime["install_ffmpeg_tool"] or build.editable_packages(runtime) or "compatibility" in runtime
            or recipe["sources"] != trees["sources"] or [s["destination"] for s in trees["sources"]] != list(PROJECTS)):
        raise ValueError("RoboCasa simulator differs from its reviewed source and environment selection")

    raw = read(SPECS + "dependency-profiles.json")
    profiles = json.loads(raw)
    profile = profiles["profiles"]["robocasa"]
    evidence = recipe["robocasa_simulation"]
    if (set(evidence) != {"files_sha256", "controller_sha256", "profile_sha256"}
            or set(evidence["files_sha256"]) != {"robocasa", "robosuite"}
            or any(not re.fullmatch("[0-9a-f]{64}", digest)
                   for digest in (*evidence["files_sha256"].values(), evidence["controller_sha256"]))
            or evidence["profile_sha256"] != sha256(raw).hexdigest()
            or profiles["schema_version"] != "runtime-dependency-profiles.v1"
            or profile["install"] or set(profile["upstream_compatibility_exceptions"]) != {"robocasa"}
            or sorted(profile["upstream_compatibility_exceptions"]["robocasa"]) != MISSING):
        raise ValueError("Unexpected RoboCasa simulator profile or identity")
    lock = read(SPECS + "robocasa/" + runtime["lock"])
    lines = build.locked_wheel_requirements(lock)
    pins = {line.split()[0] for line in lines}
    names = {pin.partition("==")[0] for pin in pins}
    required = {name + "==" + version for name, version in PROJECTS.values()}
    required.update(pin for pin in pins if pin.partition("==")[0] in {"numpy", "mujoco", "numba"})
    if (sha256(lock).hexdigest() != runtime["lock_sha256"] or len(names) != len(lines)
            or not {"qpsolvers", "quadprog"} <= names or {"robocasa", "robosuite", "lerobot", "tianshou"} & names
            or len(required) != 5 or sorted(profile["require"]) != sorted(required)):
        raise ValueError("RoboCasa wheels differ from the registered simulation profile")
    return dict(evidence, receipt_sha256=source["receipt_sha256"], upstream_dependencies_satisfied=False,
                missing_upstream_requirements=MISSING)


def check_role(role, recipe):
    names = [row["name"] for row in recipe["runtimes"]]
    if (role not in ROLES or names != [ROLES[role]] or "openpi_fork" not in recipe
            or ("robocasa_simulation" in recipe) != (role == "bench-robocasa")):
        raise ValueError("RoboCasa fork is restricted to its registered simulator and policy roles")


def stage(store, read, materials, recipe, inventory):
    if store is None:
        raise ValueError("RoboCasa fork requires the original offline material catalog")
    simulator = "robocasa_simulation" in recipe
    check_role("bench-robocasa" if simulator else "policy-openpi-robocasa", recipe)
    source = inventory["openpi_fork"] = fork.stage_robocasa_fork(store, read, materials, recipe)
    if not simulator:
        return
    proof = inventory["robocasa_simulation"] = simulation_inputs(read, recipe, source)
    sources = materials / "sources"
    for directory, (name, version) in PROJECTS.items():
        checkout = sources / directory
        if (checkout / name / "models/assets").exists():
            raise ValueError("RoboCasa assets must remain external")
        build.bind_editable(sources, inventory["sources"],
                            {"directory": directory, "distribution": name, "version": version})
    native = fork.protocol_source(read, fork.SIMULATION_PROTOCOL, "robocasa")
    repo = inventory["sources"][0]
    if (repo["commit"] != native["revision"] or repo["repository"].removesuffix(".git") != native["repository"]
            or not native["files"]):
        raise ValueError("RoboCasa checkout differs from its protocol")
    for item in native["files"]:
        path = sources / "robocasa-source" / build.source_path(item["path"])
        if sha256(path.read_bytes()).hexdigest() != item["sha256"]:
            raise ValueError("RoboCasa protocol source changed")
    controller = sources / "robocasa-robosuite-source/robosuite/controllers/config/robots/default_pandaomron.json"
    if sha256(controller.read_bytes()).hexdigest() != proof["controller_sha256"]:
        raise ValueError("RoboCasa controller changed")


def check_receipt(read, role, recipe, inventory):
    check_role(role, recipe)
    expected = fork.robocasa_fork_inputs(read, recipe)
    if inventory.get("openpi_fork") != expected:
        raise ValueError("RoboCasa fork receipt differs from the registered inputs")
    if role == "bench-robocasa":
        if inventory.get("robocasa_simulation") != simulation_inputs(read, recipe, expected):
            raise ValueError("RoboCasa simulation receipt differs from the registered inputs")
    elif "robocasa_simulation" in inventory:
        raise ValueError("Simulation diagnostics do not apply to the policy image")
