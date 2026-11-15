"""Isolated MuJoCo resource sampling/trials; no evaluation or publication path."""
from __future__ import annotations

import argparse
import base64
import hashlib
import json
import math
import os
from pathlib import Path
import platform
import struct
import sys
import tempfile
import zlib

import numpy as np

from local_platform.generation.portable.engines import MujocoEngine
from local_platform.generation.portable.task import (
    DT, HOME, JOINTS, Kinematics, model_xml, quality, script_targets,
)

from local_platform.native.worker_identity import worker_sources, verify_worker_request

WORKER_MODULE = "local_platform.resource_execution.worker"

MAX_JSON_BYTES = 2 * 1024 * 1024
STATE_SPEC = "mjSTATE_INTEGRATION"
_ROOT = Path(__file__).resolve().parents[2]
_SNAPSHOT_FIELDS = {"spec", "values", "model_xml_sha256", "runtime_identity", "origin", "steps"}
_SETTINGS_FIELDS = {"cube_position_m", "goal_position_m", "reference_yaw_rad",
                    "cube_mass_kg", "friction", "seed"}


def _json_bytes(value):
    encoded = json.dumps(value, ensure_ascii=False, sort_keys=True,
                         separators=(",", ":"), allow_nan=False).encode("utf-8")
    if len(encoded) > MAX_JSON_BYTES:
        raise ValueError("Worker JSON exceeds the 2 MiB size limit")
    return encoded


def implementation_sources():
    return worker_sources(WORKER_MODULE, _ROOT)


def runtime_identity():
    """Identify all execution/portable source files and numerical runtimes."""
    import mujoco

    files = [_ROOT / name for name in implementation_sources()]
    identity = {
        "schema_version": "resource-native-runtime.v1",
        "sources": {path.relative_to(_ROOT).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
                    for path in files},
        "versions": {"python": platform.python_version(), "python_implementation": platform.python_implementation(),
                     "mujoco": mujoco.__version__, "numpy": np.__version__},
    }
    return {**identity, "sha256": hashlib.sha256(_json_bytes(identity)).hexdigest()}


def _number(value, name):
    if type(value) not in (int, float) or not math.isfinite(value):
        raise ValueError(f"{name} must be a finite number")
    return float(value)


def _settings(value):
    if not isinstance(value, dict) or value.keys() != _SETTINGS_FIELDS:
        raise ValueError("Settings must contain exactly the supported portable scene fields")
    settings = dict(value)
    for name in ("cube_position_m", "goal_position_m"):
        vector = value[name]
        if not isinstance(vector, list) or len(vector) != 3:
            raise ValueError(f"{name} must have three coordinates")
        settings[name] = [_number(item, name) for item in vector]
        if any(abs(item) > 2 for item in settings[name]):
            raise ValueError(f"{name} lies outside the supported workspace")
    for name in ("reference_yaw_rad", "cube_mass_kg", "friction"):
        settings[name] = _number(value[name], name)
    if not -math.pi <= settings["reference_yaw_rad"] <= math.pi:
        raise ValueError("reference_yaw_rad must lie within [-pi, pi]")
    if not 0.001 <= settings["cube_mass_kg"] <= 10:
        raise ValueError("cube_mass_kg must lie within [0.001, 10]")
    if not 0 <= settings["friction"] <= 10:
        raise ValueError("friction must lie within [0, 10]")
    if type(value["seed"]) is not int or not 0 <= value["seed"] <= 2**63 - 1:
        raise ValueError("seed must be a nonnegative 63-bit integer")
    distance = np.linalg.norm(np.asarray(settings["goal_position_m"][:2]) - settings["cube_position_m"][:2])
    if not 0.01 <= distance <= 0.5:
        raise ValueError("The XY push distance must lie within [0.01, 0.5] m")
    return settings


def _observation(engine):
    state = engine.state()
    if not all(np.isfinite(value).all() for value in state.values()):
        raise ValueError("MuJoCo produced a non-finite observation")
    return {name: value.tolist() for name, value in state.items()}


def _snapshot(engine, model_sha, identity):
    spec = getattr(engine.mj.mjtState, STATE_SPEC)
    values = np.empty(engine.mj.mj_stateSize(engine.model, spec), dtype=np.float64)
    engine.mj.mj_getState(engine.model, engine.data, values, spec)
    if not np.isfinite(values).all():
        raise ValueError("MuJoCo produced a non-finite integration state")
    return {"spec": STATE_SPEC, "values": values.tolist(), "model_xml_sha256": model_sha,
            "runtime_identity": identity, "origin": engine.origin, "steps": engine.steps}


def _restore(engine, snapshot, model_sha, identity):
    if not isinstance(snapshot, dict) or snapshot.keys() != _SNAPSHOT_FIELDS:
        raise ValueError("Snapshot fields do not match the native integration contract")
    if snapshot["spec"] != STATE_SPEC:
        raise ValueError("Unsupported snapshot state specification")
    if snapshot["model_xml_sha256"] != model_sha:
        raise ValueError("Snapshot model identity does not match this scene")
    if snapshot["runtime_identity"] != identity:
        raise ValueError("Snapshot runtime identity changed; sample a new instance")
    if type(snapshot["steps"]) is not int or snapshot["steps"] != 0:
        raise ValueError("Only sampled initial snapshots with zero control steps are supported")
    origin = _number(snapshot["origin"], "snapshot origin")
    if not math.isclose(origin, 120 * DT, rel_tol=0, abs_tol=1e-12):
        raise ValueError("Snapshot origin must follow exactly 120 settling steps")
    spec = getattr(engine.mj.mjtState, STATE_SPEC)
    size = engine.mj.mj_stateSize(engine.model, spec)
    values = snapshot["values"]
    if not isinstance(values, list) or len(values) != size:
        raise ValueError("Snapshot integration state has the wrong size")
    vector = np.asarray([_number(value, "snapshot value") for value in values], dtype=np.float64)
    candidate = engine.mj.MjData(engine.model)
    engine.mj.mj_setState(engine.model, candidate, vector, spec)
    if not math.isclose(float(candidate.time), origin, rel_tol=0, abs_tol=1e-12):
        raise ValueError("Snapshot integration time does not match its origin")
    lower, upper = np.asarray([joint[2] for joint in JOINTS]).T
    if np.any(candidate.qpos[:7] < lower) or np.any(candidate.qpos[:7] > upper):
        raise ValueError("Snapshot robot joints exceed the Panda limits")
    if (np.any(np.abs(candidate.qpos[7:10]) > 2)
            or not math.isclose(float(np.linalg.norm(candidate.qpos[10:14])), 1, rel_tol=0, abs_tol=1e-7)):
        raise ValueError("Snapshot cube pose is invalid")
    if np.any(np.abs(candidate.qvel) > 1) or np.any(np.abs(candidate.qacc_warmstart) > 10000):
        raise ValueError("Snapshot velocity or warmstart exceeds the initial-state limits")
    if not np.allclose(candidate.ctrl, engine.data.ctrl, rtol=0, atol=1e-12):
        raise ValueError("Snapshot controls differ from the sampled initial controller")
    if np.any(candidate.qfrc_applied) or np.any(candidate.xfrc_applied):
        raise ValueError("Snapshot external forces are not supported")
    for name in ("act", "mocap_pos", "mocap_quat", "eq_active", "userdata", "plugin_state"):
        if not np.array_equal(getattr(candidate, name), getattr(engine.data, name)):
            raise ValueError(f"Snapshot {name} differs from the supported native initial state")
    engine.mj.mj_setState(engine.model, engine.data, vector, spec)
    engine.mj.mj_forward(engine.model, engine.data)
    engine.origin, engine.steps = origin, snapshot["steps"]


def _png_base64(engine):
    """Encode the read-only RGB frame without an additional imaging dependency."""
    frame = engine.image()
    if frame is None:
        return None
    if frame.dtype != np.uint8 or frame.ndim != 3 or frame.shape[2] != 3:
        raise ValueError("Renderer must return an RGB uint8 image")
    height, width, _ = frame.shape

    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))

    raw = b"".join(b"\x00" + row.tobytes() for row in frame)
    png = (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
           + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b""))
    return base64.b64encode(png).decode("ascii")


def execute(request):
    """Run a bounded native operation. Trial snapshots come from server storage."""
    _json_bytes(request)
    if not isinstance(request, dict) or set(request) - {"operation", "settings", "snapshot", "max_steps", "render", "implementation_sha256"}:
        raise ValueError("Unsupported worker request fields")
    verify_worker_request(request, WORKER_MODULE, _ROOT)
    operation = request.get("operation")
    if operation not in ("sample", "trial"):
        raise ValueError("operation must be sample or trial")
    render = request.get("render", False)
    if type(render) is not bool:
        raise ValueError("render must be boolean")
    if operation == "sample" and ("snapshot" in request or "max_steps" in request):
        raise ValueError("Sampling does not accept a snapshot or trial step limit")
    max_steps = request.get("max_steps", 120)
    if type(max_steps) is not int or not 1 <= max_steps <= 120:
        raise ValueError("max_steps must be an integer within [1, 120]")
    if operation == "trial" and "snapshot" not in request:
        raise ValueError("Trial requires a saved native snapshot")
    settings = _settings(request.get("settings"))
    if render:
        os.environ.setdefault("MUJOCO_GL", "egl")
    identity = runtime_identity()
    model_sha = hashlib.sha256(model_xml(settings).encode("utf-8")).hexdigest()
    kin = Kinematics(settings)
    start, targets = script_targets(settings)
    initial_q = kin.solve(start, HOME, iterations=250)
    engine = None
    try:
        engine = MujocoEngine(settings, initial_q, rgb=render)
        if operation == "trial":
            _restore(engine, request["snapshot"], model_sha, identity)
        observation = _observation(engine)
        first_png = _png_base64(engine) if render else None
        if operation == "sample":
            snapshot = _snapshot(engine, model_sha, identity)
            # The same constraints apply at sampling and restoration boundaries.
            _restore(engine, snapshot, model_sha, identity)
            result = {"snapshot": snapshot, "observation": observation,
                      "initial_state": {"object_poses": {"cube": {
                          "position": observation["cube_position_m"],
                          "quaternion": observation["cube_quaternion_wxyz"]}},
                          "joint_positions": {"robot": observation["joint_position_rad"]}},
                      "simulation_time": 0.0, "provenance": engine.provenance,
                      "images": {"initial_png_base64": first_png} if render else {}}
        else:
            observations = [observation]
            for target in targets[:max_steps]:
                command = kin.solve(target, np.asarray(observations[-1]["joint_position_rad"]))
                engine.step(command)
                observations.append(_observation(engine))
            measured = {name: np.asarray([state[name] for state in observations]) for name in observation}
            result_quality = quality(measured, settings)
            result = {"initial_observation": observation, "final_observation": observations[-1],
                      "observations": observations, "control_steps": max_steps,
                      "quality": result_quality,
                      "termination": "time_limit",
                      "task_result": "success" if result_quality["native_success"] else "failure",
                      "simulation_time": float(engine.data.time - engine.origin),
                      "provenance": {**engine.provenance, "model_xml_sha256": model_sha,
                                     "runtime_identity": identity, "restored_state_spec": STATE_SPEC},
                      "images": {"initial_png_base64": first_png, "final_png_base64": _png_base64(engine)} if render else {}}
        if runtime_identity() != identity:
            raise ValueError("Runtime source identity changed during execution")
        _json_bytes(result)
        return result
    finally:
        if engine is not None:
            engine.close()


def _read_request(path):
    with path.open("rb") as source:
        raw = source.read(MAX_JSON_BYTES + 1)
    if len(raw) > MAX_JSON_BYTES:
        raise ValueError("Worker request exceeds the 2 MiB size limit")

    def reject_constant(value):
        raise ValueError(f"Non-finite JSON constant: {value}")

    def unique_keys(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError(f"Duplicate JSON field: {key}")
            result[key] = value
        return result

    return json.loads(raw, parse_constant=reject_constant, object_pairs_hook=unique_keys)


def _write_result(path, result):
    encoded = _json_bytes(result)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(dir=path.parent, prefix=path.name + ".", suffix=".tmp", delete=False) as stream:
            temporary = Path(stream.name)
            stream.write(encoded)
        temporary.replace(path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def _configure_service_limits():
    """Contain service children without unsafe API-process preexec callbacks."""
    parent_pid = os.environ.get("SIM_PLATFORM_RESOURCE_PARENT_PID")
    if parent_pid is None:
        return
    if sys.platform != "linux":
        raise RuntimeError("Service native worker containment requires Linux")
    try:
        expected_parent = int(parent_pid)
    except ValueError as exc:
        raise ValueError("Service parent PID must be a positive integer") from exc
    if expected_parent < 1:
        raise ValueError("Service parent PID must be a positive integer")

    import ctypes
    import resource
    import signal

    libc = ctypes.CDLL(None, use_errno=True)
    libc.prctl.argtypes = [ctypes.c_int, ctypes.c_ulong, ctypes.c_ulong, ctypes.c_ulong, ctypes.c_ulong]
    libc.prctl.restype = ctypes.c_int
    # Linux clears this setting across fork. Arm it in the actual worker, then
    # close the race where the API parent died before prctl completed.
    if libc.prctl(1, signal.SIGKILL, 0, 0, 0) != 0:  # PR_SET_PDEATHSIG
        raise OSError(ctypes.get_errno(), "Cannot arm native worker parent-death protection")
    if os.getppid() != expected_parent:
        raise RuntimeError("Service parent PID changed before worker containment was armed")
    # Fatal default SIGALRM also interrupts a stuck native call. The service
    # records a missing result as failure; its own timeout is longer (90 s).
    signal.signal(signal.SIGALRM, signal.SIG_DFL)
    signal.alarm(85)
    soft, hard = resource.getrlimit(resource.RLIMIT_FSIZE)
    limit = min([MAX_JSON_BYTES] + [item for item in (soft, hard) if item != resource.RLIM_INFINITY])
    resource.setrlimit(resource.RLIMIT_FSIZE, (limit, limit))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("request", type=Path)
    parser.add_argument("result", type=Path)
    args = parser.parse_args(argv)
    try:
        _configure_service_limits()
        result = execute(_read_request(args.request))
    except Exception as exc:
        _write_result(args.result, {"status": "failed", "error": {"type": type(exc).__name__, "message": str(exc)[:2000]}})
        return 1
    _write_result(args.result, result)
    return 0


if __name__ == "__main__":
    sys.exit(main())
