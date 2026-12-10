"""Bounded native MuJoCo inspection; consumes a privately staged MJCF or URDF.

The service owns dependency validation and staging. This worker never evaluates
a task, restores a policy, writes a dataset, or modifies the source asset.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
from pathlib import Path
import platform
import sys
import tempfile

from local_platform.asset_inspection.articulation import joint_structure
from local_platform.native.worker_identity import worker_sources, verify_worker_request

WORKER_MODULE = "local_platform.asset_inspection.worker"


MAX_REQUEST_BYTES = 16 * 1024
MAX_REPORT_BYTES = 1024 * 1024
MAX_GEOMETRY_BYTES = 16 * 1024 * 1024
MAX_RESULT_BYTES = MAX_REPORT_BYTES + MAX_GEOMETRY_BYTES + 1024
MAX_MODEL_COUNT = 10000
MAX_DOF = 2048
MAX_MESH_VERTICES = 1000000
MAX_MESH_FACES = 1000000
MAX_ATTRIBUTE_SAMPLES = 256
MAX_CONTACTS = 100000
_ROOT = Path(__file__).resolve().parents[2]


def _encode(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":"), allow_nan=False).encode("utf-8")


def implementation_sources():
    return worker_sources(WORKER_MODULE, _ROOT)


def staging_root():
    """Local inspectors run in their private scratch directory. Pods mount frozen inputs separately."""
    return Path(os.environ.get("SIM_PLATFORM_ASSET_STAGING_ROOT", ".")).resolve(strict=True)


def runtime_identity():
    """Identify every repository dependency of this fixed worker entry."""
    import mujoco
    import numpy as np

    paths = [_ROOT / name for name in implementation_sources()]
    identity = {
        "schema_version": "asset-native-runtime.v1",
        "sources": {path.relative_to(_ROOT).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
                    for path in sorted(paths)},
        "versions": {"python": platform.python_version(),
                     "python_implementation": platform.python_implementation(),
                     "mujoco": mujoco.__version__, "numpy": np.__version__},
    }
    return {**identity, "sha256": hashlib.sha256(_encode(identity)).hexdigest()}


def _empty_geometry(reason):
    return {"schema_version": "mujoco-geometry.v1", "coordinate_frame": "right_handed_z_up",
            "geoms": [], "meshes": [], "complete": False, "omitted_geoms": [],
            "limitations": [reason]}


def _base_result(steps):
    return {"schema_version": "asset-native-inspection.v1",
            "engine_load": {"status": "not_checked"},
            "physics": {"status": "not_checked", "requested_steps": steps,
                        "completed_steps": 0, "simulation_seconds": 0.0,
                        "finite": None, "warnings": [],
                        "contacts_initial": None, "contacts_final": None},
            "model": {}, "runtime_identity": None,
            "geometry": _empty_geometry("Native geometry has not been extracted."),
            "limitations": ["Only the default qpos0 state and zero-control short stepping are checked; "
                            "this is not a task execution or stability certification."],
            "task_execution": "not_checked"}


def _diagnosis(exc):
    return f"{type(exc).__name__}: {exc}"[:2000]


def _check_model_bounds(model):
    for attr in ("nbody", "ngeom", "njnt", "nu", "nmesh", "nsite", "ncam", "nlight", "ntendon"):
        if int(getattr(model, attr)) > MAX_MODEL_COUNT:
            raise ValueError(f"Compiled {attr} exceeds inspection limit {MAX_MODEL_COUNT}")
    if int(model.nv) > MAX_DOF or int(model.nq) > 2 * MAX_DOF:
        raise ValueError(f"Compiled degrees of freedom exceed inspection limit {MAX_DOF}")
    if int(model.nmeshvert) > MAX_MESH_VERTICES or int(model.nmeshface) > MAX_MESH_FACES:
        raise ValueError("Compiled mesh vertices or triangles exceed inspection limits")


def _name(mj, model, kind, index):
    return (mj.mj_id2name(model, kind, index) or "")[:MAX_ATTRIBUTE_SAMPLES]


def _model_report(mj, model):
    joint_names = {int(mj.mjtJoint.mjJNT_FREE): "free", int(mj.mjtJoint.mjJNT_BALL): "ball",
                   int(mj.mjtJoint.mjJNT_SLIDE): "slide", int(mj.mjtJoint.mjJNT_HINGE): "hinge"}
    cap = MAX_ATTRIBUTE_SAMPLES
    return {
        "engine": "mujoco", "engine_version": mj.__version__,
        "nq": int(model.nq), "nv": int(model.nv), "nu": int(model.nu),
        "body_count": int(model.nbody), "geom_count": int(model.ngeom),
        "joint_count": int(model.njnt), "mesh_count": int(model.nmesh),
        "mesh_vertex_count": int(model.nmeshvert), "mesh_face_count": int(model.nmeshface),
        "timestep": float(model.opt.timestep), "gravity": model.opt.gravity.tolist(),
        "bodies": [{"id": i, "name": _name(mj, model, mj.mjtObj.mjOBJ_BODY, i),
                    "mass": float(model.body_mass[i]), "inertia": model.body_inertia[i].tolist()}
                   for i in range(min(int(model.nbody), cap))],
        "joints": [{"id": i, "name": _name(mj, model, mj.mjtObj.mjOBJ_JOINT, i),
                    "type": joint_names.get(int(model.jnt_type[i]), "unknown"),
                    "range": model.jnt_range[i].tolist(), "limited": bool(model.jnt_limited[i]),
                    "qpos_address": int(model.jnt_qposadr[i]), "dof_address": int(model.jnt_dofadr[i])}
                   for i in range(min(int(model.njnt), cap))],
        "actuators": [{"id": i, "name": _name(mj, model, mj.mjtObj.mjOBJ_ACTUATOR, i),
                       "ctrlrange": model.actuator_ctrlrange[i].tolist(),
                       "ctrllimited": bool(model.actuator_ctrllimited[i])}
                      for i in range(min(int(model.nu), cap))],
        "attribute_sample_limit": cap,
        "truncated": {"bodies": int(model.nbody) > cap, "joints": int(model.njnt) > cap,
                      "actuators": int(model.nu) > cap,
                      "names": any(len(name.decode("utf-8", errors="replace")) > cap
                                   for name in model.names.split(b"\0"))},
    }


def _geometry(mj, model, data):
    import base64
    types = {int(getattr(mj.mjtGeom, "mjGEOM_" + name.upper())): name
             for name in ("plane", "sphere", "box", "ellipsoid", "capsule", "cylinder", "mesh")}
    result = _empty_geometry("")
    result["limitations"] = []
    result["complete"] = True
    result["articulation"] = joint_structure(mj, model, data)
    mesh_ids = set()
    for i in range(int(model.ngeom)):
        kind = types.get(int(model.geom_type[i]))
        if kind is None:
            result["omitted_geoms"].append({"id": i, "type": int(model.geom_type[i]),
                                            "reason": "Unsupported native geometry type"})
            result["complete"] = False
            continue
        mesh_id = int(model.geom_dataid[i]) if kind == "mesh" else None
        if mesh_id is not None:
            mesh_ids.add(mesh_id)
        mat_id = int(model.geom_matid[i])
        rgba = model.mat_rgba[mat_id] if mat_id >= 0 else model.geom_rgba[i]
        result["geoms"].append({
            "id": i, "name": _name(mj, model, mj.mjtObj.mjOBJ_GEOM, i), "type": kind,
            "body_id": int(model.geom_bodyid[i]),
            "position": data.geom_xpos[i].tolist(), "rotation": data.geom_xmat[i].tolist(),
            "size": model.geom_size[i].tolist(), "rgba": rgba.tolist(), "mesh_id": mesh_id,
            "group": int(model.geom_group[i]), "contype": int(model.geom_contype[i]),
            "conaffinity": int(model.geom_conaffinity[i]),
        })
    for mesh_id in sorted(mesh_ids):
        first_vertex, vertex_count = int(model.mesh_vertadr[mesh_id]), int(model.mesh_vertnum[mesh_id])
        first_face, face_count = int(model.mesh_faceadr[mesh_id]), int(model.mesh_facenum[mesh_id])
        # Compiled vertices are already scaled and centered in the mesh frame;
        # geom_xpos/xmat already composes the compiler's mesh_pos/mesh_quat.
        # https://mujoco.readthedocs.io/en/stable/XMLreference.html#asset-mesh
        # Preserve compiled float32 bits without expanding each coordinate into
        # a long JSON decimal. Counts and byte order allow bounded browser decode.
        result["meshes"].append({"id": mesh_id, "encoding": "float32-uint32-le-base64",
            "vertex_count": vertex_count, "face_count": face_count,
            "vertices_base64": base64.b64encode(model.mesh_vert[first_vertex:first_vertex + vertex_count].astype('<f4').tobytes()).decode('ascii'),
            "faces_base64": base64.b64encode(model.mesh_face[first_face:first_face + face_count].astype('<u4').tobytes()).decode('ascii')})
    if int(model.ntex):
        result["limitations"].append("Textures are omitted; colors use the native material RGBA.")
    for attr, label in (("nskin", "skins"), ("nflex", "flexible bodies")):
        if int(getattr(model, attr, 0)):
            result["complete"] = False
            result["limitations"].append(f"Native {label} are not represented in this geometry preview.")
    if result["omitted_geoms"]:
        result["limitations"].append("Unsupported geometry is explicitly omitted from the preview.")
    if len(_encode(result)) > MAX_GEOMETRY_BYTES:
        result = _empty_geometry("Native geometry exceeds the 16 MiB preview limit; all geometry is omitted.")
        result["omitted_geom_count"] = int(model.ngeom)
    return result


def _contacts(data):
    count = int(data.ncon)
    if count > MAX_CONTACTS:
        raise ValueError("Native contact count exceeds the inspection limit")
    distances = [float(data.contact[i].dist) for i in range(count)]
    if not all(math.isfinite(value) for value in distances):
        raise ValueError("Native contacts contain non-finite distances")
    return {"count": count, "min_distance": min(distances) if distances else None}


def _warnings(mj, data):
    return [{"type": mj.mjtWarning(i).name, "count": int(item.number),
             "last_info": int(item.lastinfo)}
            for i, item in enumerate(data.warning) if int(item.number)]


def _finite(np, data):
    return bool(all(np.isfinite(getattr(data, key)).all() for key in ("qpos", "qvel", "qacc"))
                and math.isfinite(float(data.time)))


def _state_sample(np, values):
    return [float(value) if np.isfinite(value) else None for value in values[:MAX_ATTRIBUTE_SAMPLES]]


def inspect_asset(entrypoint, steps, *, expected_engine_version=None):
    """Inspect a trusted staged file. Process containment belongs to the CLI."""
    if type(steps) is not int or not 1 <= steps <= 100:
        raise ValueError("steps must be an integer within [1, 100]")
    if expected_engine_version is not None and (not isinstance(expected_engine_version, str)
                                                or not 1 <= len(expected_engine_version) <= 120):
        raise ValueError("expected_engine_version must be a nonempty string of at most 120 characters")
    path = Path(entrypoint)
    if not path.is_absolute() or not path.is_file():
        raise ValueError("entrypoint must be an existing absolute staged file")
    result = _base_result(steps)
    try:
        import mujoco as mj
        import numpy as np

        result["runtime_identity"] = runtime_identity()
        if expected_engine_version is not None and expected_engine_version != mj.__version__:
            raise ValueError(f"Declared MuJoCo version {expected_engine_version!r} does not match "
                             f"the inspection runtime {mj.__version__!r}")
        model = mj.MjModel.from_xml_path(str(path))
    except Exception as exc:
        result["engine_load"] = {"status": "failed", "diagnosis": _diagnosis(exc)}
        return result
    result["engine_load"] = {"status": "passed"}
    physics = result["physics"]
    physics["status"] = "failed"
    data = None
    try:
        _check_model_bounds(model)
        model_report = _model_report(mj, model)
        # MuJoCo can compile NaN XML numbers with a warning. Keep the successful
        # load result but reject metadata which cannot form a finite report.
        if len(_encode(model_report)) > MAX_REPORT_BYTES:
            raise ValueError("Compiled model metadata exceeds the 1 MiB report limit")
        result["model"] = model_report
        data = mj.MjData(model)  # native qpos0, default controls and zero velocity
        mj.mj_forward(model, data)
        physics["finite"] = _finite(np, data)
        physics["warnings"] = _warnings(mj, data)
        physics["qpos_initial"] = _state_sample(np, data.qpos)
        physics["state_samples_truncated"] = max(int(model.nq), int(model.nv)) > MAX_ATTRIBUTE_SAMPLES
        if not physics["finite"] or physics["warnings"]:
            raise ValueError("Initial native forward state is non-finite or generated engine warnings")
        physics["contacts_initial"] = _contacts(data)
        result["geometry"] = _geometry(mj, model, data)
        origin = float(data.time)
        for _ in range(steps):
            before = [int(item.number) for item in data.warning]
            mj.mj_step(model, data)
            physics["completed_steps"] += 1
            physics["finite"] = _finite(np, data)
            warnings = _warnings(mj, data)
            # Stop on the first warning; an automatic reset can otherwise leave
            # finite values and erase earlier warning counters on a later step.
            if warnings or any(int(item.number) != old for item, old in zip(data.warning, before)):
                physics["warnings"] = warnings
                raise ValueError("Native stepping generated engine warnings (including possible auto-reset)")
            if not physics["finite"]:
                raise ValueError("Native stepping produced non-finite qpos, qvel, qacc or time")
            expected = origin + physics["completed_steps"] * float(model.opt.timestep)
            if not math.isclose(float(data.time), expected, rel_tol=1e-10, abs_tol=1e-12):
                raise ValueError("Native simulation time did not advance by exactly the requested steps")
        # Refresh contacts for the final integrated configuration, without a step.
        mj.mj_forward(model, data)
        physics["finite"] = _finite(np, data)
        physics["warnings"] = _warnings(mj, data)
        physics["contacts_final"] = _contacts(data)
        if not physics["finite"] or physics["warnings"]:
            raise ValueError("Final native state is non-finite or generated engine warnings")
        physics["status"] = "passed"
    except Exception as exc:
        physics["diagnosis"] = _diagnosis(exc)
    finally:
        if data is not None:
            physics["simulation_seconds"] = float(data.time) if math.isfinite(float(data.time)) else None
            physics["qpos_final"] = _state_sample(np, data.qpos)
            physics["qvel_final"] = _state_sample(np, data.qvel)
    if runtime_identity() != result["runtime_identity"]:
        physics["status"] = "failed"
        physics["diagnosis"] = "Native inspection source identity changed during execution"
    return result


def execute(request):
    if (not isinstance(request, dict) or not {"entrypoint", "steps"} <= set(request)
            or set(request) - {"entrypoint", "steps", "expected_engine_version", "implementation_sha256"}):
        raise ValueError("Request must contain entrypoint, steps, and optionally expected_engine_version")
    verify_worker_request(request, WORKER_MODULE, _ROOT)
    if not isinstance(request["entrypoint"], str):
        raise ValueError("entrypoint must be a path string")
    if "expected_engine_version" in request and not isinstance(request["expected_engine_version"], str):
        raise ValueError("expected_engine_version must be a string when supplied")
    path = Path(request["entrypoint"])
    if not path.is_absolute() or path.is_symlink() or not path.is_file() or not path.resolve().is_relative_to(staging_root()):
        raise ValueError("entrypoint must be a regular file inside the worker staging directory")
    return inspect_asset(path, request["steps"], expected_engine_version=request.get("expected_engine_version"))


def _read_request(path):
    with path.open("rb") as source:
        raw = source.read(MAX_REQUEST_BYTES + 1)
    if len(raw) > MAX_REQUEST_BYTES:
        raise ValueError("Native inspection request exceeds the size limit")

    def unique_keys(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError(f"Duplicate JSON field: {key}")
            result[key] = value
        return result

    def reject_constant(value):
        raise ValueError(f"Non-finite JSON constant: {value}")

    return json.loads(raw, object_pairs_hook=unique_keys, parse_constant=reject_constant)


def _write_result(path, result):
    report = {key: value for key, value in result.items() if key != "geometry"}
    if len(_encode(report)) > MAX_REPORT_BYTES:
        raise ValueError("Native inspection report exceeds the 1 MiB size limit")
    if len(_encode(result.get("geometry", {}))) > MAX_GEOMETRY_BYTES:
        raise ValueError("Native inspection geometry exceeds the 16 MiB size limit")
    encoded = _encode(result)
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
    """CLI-only Linux containment, before importing the native runtimes."""
    import ctypes
    import resource
    import signal

    if sys.platform != "linux":
        raise RuntimeError("Native asset inspection containment requires Linux")
    from local_platform.native.cpu_resources import assigned_cpu_threads
    for name in ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS", "NUMEXPR_NUM_THREADS"):
        os.environ[name] = str(assigned_cpu_threads())
    parent = os.environ.get("SIM_PLATFORM_ASSET_PARENT_PID")
    if parent is not None:
        expected = int(parent)
        if expected < 1:
            raise ValueError("Service parent PID must be a positive integer")
        libc = ctypes.CDLL(None, use_errno=True)
        libc.prctl.argtypes = [ctypes.c_int, ctypes.c_ulong, ctypes.c_ulong, ctypes.c_ulong, ctypes.c_ulong]
        libc.prctl.restype = ctypes.c_int
        if libc.prctl(1, signal.SIGKILL, 0, 0, 0) != 0:  # PR_SET_PDEATHSIG
            raise OSError(ctypes.get_errno(), "Cannot arm native asset worker parent-death protection")
        if os.getppid() != expected:
            raise RuntimeError("Service parent PID changed before worker containment was armed")
    for key, limit in ((resource.RLIMIT_CPU, 45), (resource.RLIMIT_AS, 2 * 1024**3),
                       (resource.RLIMIT_FSIZE, MAX_RESULT_BYTES), (resource.RLIMIT_CORE, 0)):
        current = resource.getrlimit(key)
        bound = min([limit] + [item for item in current if item != resource.RLIM_INFINITY])
        resource.setrlimit(key, (bound, bound))
    signal.signal(signal.SIGALRM, signal.SIG_DFL)
    signal.alarm(55)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("request", type=Path)
    parser.add_argument("result", type=Path)
    args = parser.parse_args(argv)
    try:
        _configure_service_limits()
        result = execute(_read_request(args.request))
        _write_result(args.result, result)
    except Exception as exc:
        result = _base_result(None)
        result["engine_load"] = {"status": "failed", "diagnosis": _diagnosis(exc)}
        _write_result(args.result, result)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
