"""Bounded MuJoCo composition of immutable, privately staged resource files.

This is a geometry/physics inspection, never controller or task qualification.
The service owns file validation, staging, version pinning and the inherited gate.
"""
from __future__ import annotations

import argparse
from copy import deepcopy
import hashlib
import json
import math
from pathlib import Path
import platform
import random
import sys
import warnings

from local_platform.asset_inspection import worker as inspection
from local_platform.scene_composition.diagnostics import NodeProblem, compile_problem, contact_pairs, physics_issues
from local_platform.scene_composition.joints import initial_joint_values
from local_platform.resources.models import AssetData, AdaptationData, SceneData
from local_platform.native.worker_identity import worker_sources, verify_worker_request

WORKER_MODULE = "local_platform.scene_composition.worker"


MAX_REQUEST_BYTES = 8 * 1024**2
MAX_STATE_VALUES = 4096
_ROOT = Path(__file__).resolve().parents[2]


def _hash(value):
    return hashlib.sha256(inspection._encode(value)).hexdigest()


def implementation_sources():
    return worker_sources(WORKER_MODULE, _ROOT)


def runtime_identity():
    import mujoco as mj
    import numpy as np

    paths = [_ROOT / name for name in implementation_sources()]
    identity = {"schema_version": "scene-native-runtime.v1",
                "sources": {path.relative_to(_ROOT).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
                            for path in sorted(paths)},
                "versions": {"python": platform.python_version(), "mujoco": mj.__version__,
                             "python_implementation": platform.python_implementation(), "numpy": np.__version__}}
    return {**identity, "sha256": _hash(identity)}


def _number(value, name, low, high):
    if type(value) not in (float, int) or not math.isfinite(value) or not low <= value <= high:
        raise ValueError(f"{name} must be finite within [{low}, {high}]")
    return float(value)


def _ref(record):
    return {key: record[key] for key in ("kind", "resource_id", "version_id", "content_sha256")}


def _sample(scene, seed):
    rng = random.Random(seed)
    for attempt in range(1, 33):
        poses = {node["node_id"]: {key: deepcopy(node[key]) for key in ("position", "quaternion")}
                 for node in scene["objects"]}
        for rule in scene["randomization"]:
            value = rng.uniform(rule["minimum"], rule["maximum"])
            pose = poses[rule["node_id"]]
            if rule["parameter"].startswith("position."):
                pose["position"]["xyz".index(rule["parameter"][-1])] = value
            else:
                # A world-Z yaw offset composes with, rather than erases, the saved orientation.
                w, x, y, z = pose["quaternion"]
                c, s = math.cos(value / 2), math.sin(value / 2)
                pose["quaternion"] = [c*w-s*z, c*x-s*y, c*y+s*x, c*z+s*w]
        results = []
        for rule in scene["constraints"]:
            left, right = (poses[key]["position"] for key in rule["nodes"])
            measured = math.dist(left, right) if rule["kind"] == "minimum_distance" else left[2]-right[2]
            results.append({"constraint": rule, "measured_m": measured,
                            "passed": measured >= rule["value"], "basis": "node_origin_positions"})
        if all(item["passed"] for item in results):
            return poses, attempt, results
        if not scene["randomization"]:
            break
    failed = [item for item in results if not item["passed"]]
    problem = NodeProblem("Node-position constraints failed within 32 sampling attempts; these are not mesh collision tests")
    problem.issues = [{"node_ids": item["constraint"]["nodes"],
                       "constraint": {"kind": item["constraint"]["kind"], "required_m": item["constraint"]["value"], "measured_m": item["measured_m"]},
                       "message": f'{item["constraint"]["kind"]}: {item["measured_m"]:.5g} m < {item["constraint"]["value"]:.5g} m'}
                      for item in failed]
    raise problem


def _primitive(mj, asset):
    data, spec = asset["data"], mj.MjSpec()
    props = data["declared_properties"]
    if "builtin_id" in props:
        from local_platform.portable.task import ROBOT_ID, model_xml
        if props != {"builtin_id": ROBOT_ID} or data["asset_type"] != "robot":
            raise ValueError("Unsupported primitive builtin_id or builtin properties")
        spec = mj.MjSpec.from_string(model_xml({"cube_position_m": [.4, 0, .026],
            "goal_position_m": [.56, 0, .025], "reference_yaw_rad": 0., "cube_mass_kg": .08, "friction": .55}))
        # Keep only the robot subtree and its actuators/contact exclusions.
        spec.delete(spec.body("cube"))
        for collection in (list(spec.worldbody.geoms), list(spec.worldbody.sites),
                           list(spec.cameras), list(spec.lights)):
            for element in collection:
                spec.delete(element)
        return spec
    shape = props.get("shape")
    allowed = {"box": {"half_size_m"}, "sphere": {"radius_m"}, "plane": set(),
               "goal_marker": {"radius_m"}}
    if shape not in allowed or set(props) - ({"shape", "dynamic"} | allowed[shape]):
        raise ValueError("Unsupported primitive shape or declared_properties")
    dynamic = props.get("dynamic", data["asset_type"] == "object" and shape != "goal_marker")
    if type(dynamic) is not bool or (shape in {"plane", "goal_marker"} and dynamic):
        raise ValueError("Primitive dynamic must be boolean; planes and goal markers must be static")
    body = spec.worldbody.add_body(name="root")
    if dynamic:
        body.add_freejoint(name="free")
    if shape == "box":
        size = props.get("half_size_m")
        if not isinstance(size, list) or len(size) != 3:
            raise ValueError("Box requires three half_size_m values")
        size = [_number(v, "half_size_m", .00001, 1000) for v in size]
        body.add_geom(name="shape", type=mj.mjtGeom.mjGEOM_BOX, size=size)
    elif shape == "sphere":
        body.add_geom(name="shape", type=mj.mjtGeom.mjGEOM_SPHERE,
                      size=[_number(props.get("radius_m"), "radius_m", .00001, 1000), 0, 0])
    elif shape == "plane":
        body.add_geom(name="shape", type=mj.mjtGeom.mjGEOM_PLANE, size=[2, 2, .1])
    else:
        body.add_geom(name="shape", type=mj.mjtGeom.mjGEOM_CYLINDER,
                      size=[_number(props.get("radius_m"), "radius_m", .00001, 1000), .001, 0],
                      contype=0, conaffinity=0, rgba=[.1, .8, .25, .7])
    return spec


def _name_elements(spec):
    # Name otherwise anonymous elements before attachment so every compiled item
    # has an unambiguous node owner, including geoms directly in worldbody.
    for collection in ("bodies", "joints", "geoms", "actuators", "sites", "cameras", "lights"):
        elements = list(getattr(spec, collection))
        used = {item.name for item in elements if item.name}
        for index, item in enumerate(elements):
            if collection == "bodies" and item is spec.worldbody:
                continue
            if not item.name:
                candidate = f"composition_{collection}_{index}"
                while candidate in used:
                    candidate += "_"
                item.name = candidate
                used.add(candidate)


def _mass_override(mj, spec, mass):
    model = spec.compile()
    inspection._check_model_bounds(model)
    dynamic = []
    for index in range(1, model.nbody):
        ancestor = index
        while ancestor and not model.body_jntnum[ancestor]:
            ancestor = int(model.body_parentid[ancestor])
        if ancestor and model.body_mass[index] > 0:
            dynamic.append(index)
    if len(dynamic) != 1:
        raise ValueError("mass_kg override requires exactly one massive dynamic body")
    index = dynamic[0]
    body = spec.body(mj.mj_id2name(model, mj.mjtObj.mjOBJ_BODY, index))
    body.mass = mass
    body.inertia = model.body_inertia[index] * (mass / model.body_mass[index])
    body.ipos, body.iquat = model.body_ipos[index], model.body_iquat[index]
    body.explicitinertial = True
    checked = spec.compile()
    checked_index = mj.mj_name2id(checked, mj.mjtObj.mjOBJ_BODY, body.name)
    if not math.isclose(float(checked.body_mass[checked_index]), mass, rel_tol=1e-9):
        raise ValueError("Source compiler settings prevent the requested mass_kg override")


def _options(option):
    return {key: value.tolist() if hasattr(value, "tolist") else float(value) if isinstance(value, float) else int(value)
            for key in dir(option) if not key.startswith("_") and not callable(value := getattr(option, key))}


def _compose(request, mj, np):
    scene = SceneData.model_validate(request["scene"]).model_dump(mode="json")
    if len(scene["objects"]) > 64:
        raise ValueError("Scene composition supports at most 64 nodes")
    physics = scene["physics"]
    if (set(physics) - {"engine", "gravity_m_s2", "timestep_seconds", "friction"}
            or physics.get("engine") != "mujoco"):
        raise ValueError("Scene physics requires engine=mujoco and only gravity_m_s2, timestep_seconds, optional friction")
    gravity = physics.get("gravity_m_s2")
    if not isinstance(gravity, list) or len(gravity) != 3:
        raise ValueError("Scene gravity_m_s2 requires three values")
    gravity = [_number(value, "gravity_m_s2", -10000, 10000) for value in gravity]
    timestep = _number(physics.get("timestep_seconds"), "timestep_seconds", .0001, .02)
    friction = None if "friction" not in physics else _number(physics["friction"], "friction", 0, 10)
    nodes = request["nodes"]
    if not isinstance(nodes, list) or any(not isinstance(node, dict) for node in nodes):
        raise ValueError("nodes must be a list of staged node records")
    by_id = {node.get("node_id"): node for node in nodes}
    if len(by_id) != len(nodes) or set(by_id) != {node["node_id"] for node in scene["objects"]}:
        raise ValueError("Staged nodes must match the scene node set exactly")
    poses, attempts, constraints = _sample(scene, request["seed"])
    parent = mj.MjSpec()
    parent.modelname = "resource_scene_composition"
    parent.option.gravity, parent.option.timestep = gravity, timestep
    composition = {"seed": request["seed"], "sampling_attempts": attempts, "nodes": {},
                   "constraints": constraints, "constraint_basis": "node_origin_positions_not_mesh_collision",
                   "global_configuration": {"physics": physics, "native_option": _options(parent.option)},
                   "cameras": [], "lights": [], "attachment_diagnostics": []}
    package_root = request.get("package_root")
    if package_root is not None:
        if (not isinstance(package_root, str) or not Path(package_root).is_absolute()
                or not Path(package_root).resolve().is_relative_to(inspection.staging_root())):
            raise ValueError("package_root must be an absolute directory inside worker staging")
    path_aliases = []
    for node in scene["objects"]:
        node_id, parameters = node["node_id"], node["parameters"]
        try:
            if set(parameters) - {"mass_kg", "friction", "joint_positions"}:
                raise ValueError(f"Unsupported parameters for node {node_id}")
            staged = by_id[node_id]
            if set(staged) != {"node_id", "asset", "adaptation", "entrypoint"}:
                raise ValueError("Staged node fields do not match the composition contract")
            asset, adaptation = staged["asset"], staged["adaptation"]
            if _ref(asset) != node["asset"]:
                raise ValueError(f"Asset version reference mismatch for {node_id}")
            AssetData.model_validate(asset["data"])
            if adaptation is not None:
                AdaptationData.model_validate(adaptation["data"])
                if (_ref(adaptation) != node["adaptation"] or adaptation["data"]["asset"] != node["asset"]
                        or adaptation["data"]["engine"] != "mujoco"
                        or adaptation["data"]["engine_version"] != mj.__version__):
                    raise ValueError(f"Adaptation version, asset binding or engine mismatch for {node_id}")
            elif node["adaptation"] is not None:
                raise ValueError(f"Missing requested adaptation for {node_id}")
            source = adaptation or asset
            if adaptation is None and (asset["data"]["units"] != "m"
                                       or asset["data"]["coordinate_frame"] != "right_handed_z_up"):
                raise ValueError("Composition requires metres and right_handed_z_up, or an explicit MuJoCo adaptation")
            entrypoint = staged["entrypoint"]
            if entrypoint is None:
                if adaptation is not None or asset["data"]["format"] != "primitive":
                    raise ValueError("File assets require a staged entrypoint")
                child = _primitive(mj, asset)
            else:
                if (not isinstance(entrypoint, str) or (adaptation is None and asset["data"]["format"] not in {"mjcf", "urdf"})):
                    raise ValueError("Only MJCF/URDF file assets can be composed")
                path = Path(entrypoint)
                if (not path.is_absolute() or path.is_symlink() or not path.is_file()
                        or not path.resolve().is_relative_to(inspection.staging_root())):
                    raise ValueError("entrypoint must be a regular staged file inside the worker directory")
                declared = source["data"]["entrypoint"]
                if not declared or path.suffix.lower() not in {".xml", ".urdf"}:
                    raise ValueError("File asset entrypoint must be declared MJCF XML or URDF")
                child = mj.MjSpec.from_file(str(path))
                source_root = path.parents[len(Path(declared).parts)-1]
                if package_root is not None and not path.resolve().is_relative_to(Path(package_root).resolve()):
                    raise ValueError("entrypoint must belong to the declared package_root")
                path_aliases.append((str(source_root), "resource://" + source["content_sha256"]))
            _name_elements(child)
            if "mass_kg" in parameters:
                _mass_override(mj, child, _number(parameters["mass_kg"], "mass_kg", .000001, 100000))
            local_friction = friction
            if "friction" in parameters:
                local_friction = _number(parameters["friction"], "node friction", 0, 10)
            if local_friction is not None:
                for geom in child.geoms:
                    geom.friction = [local_friction, geom.friction[1], geom.friction[2]]
            child_options = _options(child.option)
            overrides = {key: {"source": value, "scene": composition["global_configuration"]["native_option"][key]}
                         for key, value in child_options.items()
                         if value != composition["global_configuration"]["native_option"][key]}
            for key in child_options:
                setattr(child.option, key, getattr(parent.option, key))
            prefix = node_id + "/"
            frame = parent.worldbody.add_frame(name="node/" + node_id,
                                               pos=poses[node_id]["position"], quat=poses[node_id]["quaternion"])
            with warnings.catch_warnings(record=True) as caught:
                warnings.simplefilter("always")
                parent.attach(child, prefix=prefix, frame=frame)
            composition["attachment_diagnostics"].extend(str(item.message)[:2000] for item in caught)
            composition["nodes"][node_id] = {"prefix": prefix, "asset": node["asset"], "adaptation": node["adaptation"],
                "source_files": source["data"]["files"], "sampled_pose": poses[node_id], "parameters": parameters,
                "source_option_overrides": overrides}
        except (ValueError, KeyError, TypeError, OSError, RuntimeError) as exc:
            raise NodeProblem(str(exc), node_id) from exc
    for camera in scene["cameras"]:
        forward = np.asarray(camera["target"])-np.asarray(camera["position"])
        forward /= np.linalg.norm(forward)
        up = np.array([0., 0., 1.]) if abs(forward[2]) < .999 else np.array([0., 1., 0.])
        right = np.cross(forward, up); right /= np.linalg.norm(right)
        up = np.cross(right, forward)
        quat = np.empty(4)
        mj.mju_mat2Quat(quat, np.column_stack((right, up, -forward)).flatten())
        parent.worldbody.add_camera(name="scene/"+camera["name"], pos=camera["position"], quat=quat, fovy=camera["fov_deg"])
    for light in scene["lights"]:
        parent.worldbody.add_light(name="scene/"+light["name"], pos=light["position"],
            diffuse=light["color"], specular=light["color"], intensity=light["intensity"],
            type=mj.mjtLightType.mjLIGHT_POINT)
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        try:
            model = parent.compile()
            xml = parent.to_xml()
        except ValueError as exc:
            problem = compile_problem(exc, composition["nodes"])
            if problem:
                raise problem from exc
            raise
    composition["attachment_diagnostics"].extend(str(item.message)[:2000] for item in caught)
    # Canonical resource identifiers prevent temporary staging paths from changing identity.
    for path, alias in sorted(path_aliases, key=lambda item: -len(item[0])):
        xml = xml.replace(path, alias)
    composition["model_xml_sha256"] = hashlib.sha256(xml.encode()).hexdigest()
    composition["model_identity_sha256"] = _hash({"model_xml_sha256": composition["model_xml_sha256"],
        "scene": scene, "sources": {key: {k: value[k] for k in ("asset", "adaptation", "source_files")}
                                    for key, value in composition["nodes"].items()}})
    composition["initial_joint_qpos"] = initial_joint_values(mj, model, composition["nodes"])
    return model, composition


def execute(request):
    if (not isinstance(request, dict) or not {"scene", "nodes", "steps", "seed"} <= set(request)
            or set(request) - {"scene", "nodes", "steps", "seed", "package_root", "implementation_sha256"}):
        raise ValueError("Request must contain scene, nodes, steps, seed and optional package_root")
    verify_worker_request(request, WORKER_MODULE, _ROOT)
    if type(request["steps"]) is not int or not 1 <= request["steps"] <= 100:
        raise ValueError("steps must be an integer within [1, 100]")
    if type(request["seed"]) is not int or not 0 <= request["seed"] <= 2**63-1:
        raise ValueError("seed must be a nonnegative 63-bit integer")
    if len(inspection._encode(request)) > MAX_REQUEST_BYTES:
        raise ValueError("Composition request exceeds 8 MiB")
    result = inspection._base_result(request["steps"])
    result["schema_version"] = "scene-native-composition.v1"
    result["limitations"] = ["Sampling constraints compare node origins, not mesh surfaces or collision clearance.",
        "All source global options are replaced by scene options and MuJoCo defaults; differences are reported.",
        "The saved integration state includes explicit scene joint coordinates before short stepping; source keyframes are not activated.",
        "Finite short stepping does not certify absence of penetration, settling, controller compatibility or task success.",
        "Randomized yaw is a world-Z rotation offset composed with the saved node quaternion."]
    try:
        import mujoco as mj
        import numpy as np
        result["runtime_identity"] = runtime_identity()
        model, composition = _compose(request, mj, np)
    except Exception as exc:
        result["engine_load"] = {"status": "failed", "diagnosis": inspection._diagnosis(exc)}
        if isinstance(exc, NodeProblem):
            result["engine_load"]["issues"] = exc.issues
        return result
    result["engine_load"] = {"status": "passed"}
    physics, data = result["physics"], None
    physics["status"] = "failed"
    try:
        inspection._check_model_bounds(model)
        data = mj.MjData(model)
        for address, value in composition["initial_joint_qpos"].items():
            data.qpos[address] = value
        mj.mj_forward(model, data)
        result["model"] = inspection._model_report(mj, model)
        for node_id, item in composition["nodes"].items():
            for field, kind, count in (("bodies", mj.mjtObj.mjOBJ_BODY, model.nbody),
                                       ("joints", mj.mjtObj.mjOBJ_JOINT, model.njnt),
                                       ("actuators", mj.mjtObj.mjOBJ_ACTUATOR, model.nu)):
                item[field] = [{"id": index, "name": name} for index in range(count)
                    if (name := mj.mj_id2name(model, kind, index) or "").startswith(item["prefix"])]
        composition["cameras"] = [{"id": i, "name": mj.mj_id2name(model, mj.mjtObj.mjOBJ_CAMERA, i),
            "position": data.cam_xpos[i].tolist(), "rotation": data.cam_xmat[i].tolist(), "fov_deg": float(model.cam_fovy[i])}
            for i in range(model.ncam)]
        composition["lights"] = [{"id": i, "name": mj.mj_id2name(model, mj.mjtObj.mjOBJ_LIGHT, i),
            "position": data.light_xpos[i].tolist(), "color": model.light_diffuse[i].tolist(),
            "intensity": float(model.light_intensity[i])} for i in range(model.nlight)]
        state_spec = mj.mjtState.mjSTATE_INTEGRATION
        count = mj.mj_stateSize(model, state_spec)
        if count > MAX_STATE_VALUES:
            raise ValueError("Compiled integration state exceeds 4096 values")
        state = np.empty(count)
        mj.mj_getState(model, data, state, state_spec)
        if not np.isfinite(state).all():
            raise ValueError("Compiled integration state is not finite")
        snapshot = {"spec": "mjSTATE_INTEGRATION", "values": state.tolist(),
                    "model_identity_sha256": composition["model_identity_sha256"],
                    "runtime_identity_sha256": result["runtime_identity"]["sha256"]}
        composition["compiled_initial_state"] = {**snapshot, "sha256": _hash(snapshot)}
        result["model"]["composition"] = composition
        if len(inspection._encode(result["model"])) > inspection.MAX_REPORT_BYTES:
            raise ValueError("Composition metadata exceeds the 1 MiB report limit")
        physics["finite"] = inspection._finite(np, data)
        physics["warnings"] = inspection._warnings(mj, data)
        physics["qpos_initial"] = inspection._state_sample(np, data.qpos)
        physics["state_samples_truncated"] = max(model.nq, model.nv) > inspection.MAX_ATTRIBUTE_SAMPLES
        if not physics["finite"] or physics["warnings"]:
            raise ValueError("Initial forward state is non-finite or generated warnings")
        physics["contacts_initial"] = inspection._contacts(data)
        physics["contacts_initial"]["pairs"] = contact_pairs(mj, model, data, composition["nodes"])
        result["geometry"] = inspection._geometry(mj, model, data)
        result["geometry"]["node_poses"] = {key: item["sampled_pose"] for key, item in composition["nodes"].items()}
        for geom in result["geometry"]["geoms"]:
            name = mj.mj_id2name(model, mj.mjtObj.mjOBJ_GEOM, geom["id"]) or ""
            geom["node_id"] = next((key for key, item in composition["nodes"].items() if name.startswith(item["prefix"])), None)
            if geom["node_id"] is None:
                raise ValueError("Compiled geom has no composition node owner")
        for _ in range(request["steps"]):
            before = [int(item.number) for item in data.warning]
            mj.mj_step(model, data)
            physics["completed_steps"] += 1
            physics["finite"] = inspection._finite(np, data)
            physics["warnings"] = inspection._warnings(mj, data)
            if physics["warnings"] or any(int(item.number) != old for item, old in zip(data.warning, before)):
                raise ValueError("Native stepping generated warnings, including possible auto-reset")
            if not physics["finite"]:
                raise ValueError("Native stepping produced non-finite state")
            expected = physics["completed_steps"] * float(model.opt.timestep)
            if not math.isclose(float(data.time), expected, rel_tol=1e-10, abs_tol=1e-12):
                raise ValueError("Simulation time did not advance by the requested steps")
        mj.mj_forward(model, data)
        physics["finite"], physics["warnings"] = inspection._finite(np, data), inspection._warnings(mj, data)
        physics["contacts_final"] = inspection._contacts(data)
        physics["contacts_final"]["pairs"] = contact_pairs(mj, model, data, composition["nodes"])
        if not physics["finite"] or physics["warnings"]:
            raise ValueError("Final state is non-finite or generated warnings")
        physics["status"] = "passed"
    except Exception as exc:
        physics["diagnosis"] = inspection._diagnosis(exc)
        if data is not None:
            physics["issues"] = physics_issues(mj, model, data, composition["nodes"], physics["warnings"], physics["diagnosis"])
    finally:
        if data is not None:
            physics["simulation_seconds"] = float(data.time) if math.isfinite(float(data.time)) else None
            physics["qpos_final"] = inspection._state_sample(np, data.qpos)
            physics["qvel_final"] = inspection._state_sample(np, data.qvel)
    if runtime_identity() != result["runtime_identity"]:
        physics.update(status="failed", diagnosis="Composition runtime source identity changed during execution")
    return result


def _read_request(path):
    def unique(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError(f"Duplicate JSON field: {key}")
            result[key] = value
        return result
    with path.open("rb") as stream:
        raw = stream.read(MAX_REQUEST_BYTES + 1)
    if len(raw) > MAX_REQUEST_BYTES:
        raise ValueError("Composition request exceeds 8 MiB")
    return json.loads(raw, object_pairs_hook=unique,
        parse_constant=lambda value: (_ for _ in ()).throw(ValueError("Non-finite JSON: " + value)))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("request", type=Path)
    parser.add_argument("result", type=Path)
    args = parser.parse_args(argv)
    try:
        inspection._configure_service_limits()
        result = execute(_read_request(args.request))
        inspection._write_result(args.result, result)
    except Exception as exc:
        result = inspection._base_result(None)
        result["schema_version"] = "scene-native-composition.v1"
        result["engine_load"] = {"status": "failed", "diagnosis": inspection._diagnosis(exc)}
        inspection._write_result(args.result, result)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
