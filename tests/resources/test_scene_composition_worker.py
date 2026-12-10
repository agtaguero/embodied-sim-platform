"""Real MuJoCo checks for the independent resource composition worker."""
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

import pytest

from local_platform.resources.models import AssetData, SceneData
from local_platform.scene_composition import worker
from local_platform.native.worker_identity import worker_code_identity

mj = pytest.importorskip("mujoco")
np = pytest.importorskip("numpy")


@pytest.fixture
def stage(monkeypatch):
    directory = Path(tempfile.mkdtemp(prefix="scene-composition-worker-"))
    monkeypatch.chdir(directory)
    yield directory
    # All fixture inputs are generated here and have no downstream consumers.
    shutil.rmtree(directory)


def asset(name, *, path=None, props=None, kind="object"):
    data = {"asset_type": kind, "format": "mjcf" if path else "primitive",
            "declared_properties": props or {}}
    if path:
        raw = path.read_bytes()
        data.update(entrypoint=path.name, files=[{"path": path.name, "size_bytes": len(raw),
                                               "sha256": hashlib.sha256(raw).hexdigest()}])
    data = AssetData.model_validate(data).model_dump(mode="json")
    return {"kind": "asset", "resource_id": "asset_"+name, "version_id": "version_"+name,
            "content_sha256": worker._hash(data), "data": data}


def request(items, *, randomization=None, constraints=None):
    objects, nodes = [], []
    for name, record, entrypoint, position in items:
        objects.append({"node_id": name, "asset": worker._ref(record), "position": position})
        nodes.append({"node_id": name, "asset": record, "adaptation": None,
                      "entrypoint": str(entrypoint) if entrypoint else None})
    scene = SceneData.model_validate({"objects": objects,
        "physics": {"engine": "mujoco", "gravity_m_s2": [0., 0., -9.81], "timestep_seconds": .002},
        "randomization": randomization or [], "constraints": constraints or []}).model_dump(mode="json")
    return {"scene": scene, "nodes": nodes, "steps": 5, "seed": 7,
            "implementation_sha256": worker_code_identity(worker.WORKER_MODULE)}


def passed(result):
    assert result["engine_load"]["status"] == "passed", result
    assert result["physics"]["status"] == "passed", result
    assert result["schema_version"] == "scene-native-composition.v1"
    assert result["task_execution"] == "not_checked"


def file_node(stage, name="model", xml=None):
    path = stage / (name + ".xml")
    path.write_text(xml or '<mujoco><option timestep="0.01" gravity="1 2 3"/>'
        '<worldbody><body name="same" pos="0 0 1"><freejoint name="j"/>'
        '<geom name="same" type="box" size=".1 .1 .1"/></body>'
        '<geom type="sphere" size=".1" pos="1 0 0"/></worldbody></mujoco>')
    return asset(name, path=path), path


def test_attach_two_files_pose_free_root_and_static_geometry(stage):
    one, path1 = file_node(stage, "one")
    two, path2 = file_node(stage, "two")
    req = request([("left", one, path1, [1., 2., 3.]), ("right", two, path2, [-1., 0., 0.])])
    req["scene"]["objects"][0]["quaternion"] = [2**-.5, 0., 0., 2**-.5]
    result = worker.execute(req)
    passed(result)
    assert result["model"]["nq"] == 14
    geometry = result["geometry"]
    assert {g["node_id"] for g in geometry["geoms"]} == {"left", "right"}
    positions = {g["name"]: g["position"] for g in geometry["geoms"]}
    assert positions["left/same"] == pytest.approx([1, 2, 4])
    unnamed = next(g for g in geometry["geoms"] if g["node_id"] == "left" and g["name"] != "left/same")
    assert unnamed["position"] == pytest.approx([1, 3, 3])
    assert result["physics"]["qpos_final"][2] < result["physics"]["qpos_initial"][2]
    composition = result["model"]["composition"]
    assert composition["nodes"]["left"]["source_option_overrides"]["gravity"]["source"] == [1, 2, 3]
    assert result["model"]["gravity"] == [0, 0, -9.81]
    assert composition["nodes"]["left"]["joints"][0]["name"] == "left/j"
    snapshot = composition["compiled_initial_state"]
    assert snapshot["spec"] == "mjSTATE_INTEGRATION"
    assert snapshot["sha256"] == worker._hash({k: v for k, v in snapshot.items() if k != "sha256"})
    assert geometry["node_poses"]["left"] == composition["nodes"]["left"]["sampled_pose"]


def test_camera_light_and_primitives_are_compiled(stage):
    cube = asset("cube", props={"shape": "box", "half_size_m": [.1, .2, .3]})
    sphere = asset("sphere", props={"shape": "sphere", "radius_m": .1, "dynamic": False})
    floor = asset("floor", props={"shape": "plane"}, kind="environment")
    goal = asset("goal", props={"shape": "goal_marker", "radius_m": .05})
    req = request([("cube", cube, None, [0., 0., 2.]), ("sphere", sphere, None, [2., 0., 1.]),
                   ("floor", floor, None, [0., 0., 0.]), ("goal", goal, None, [1., 1., .001])])
    req["scene"]["cameras"] = [{"name": "view", "position": [2., -2., 3.], "target": [0., 0., 0.], "fov_deg": 65.}]
    req["scene"]["lights"] = [{"name": "lamp", "position": [1., 2., 3.], "color": [.2, .4, .6], "intensity": 2.5}]
    req["scene"]["objects"][0]["parameters"] = {"mass_kg": .75, "friction": .3}
    req["scene"]["physics"]["friction"] = .9
    result = worker.execute(req)
    passed(result)
    assert result["model"]["nq"] == 7
    comp = result["model"]["composition"]
    cam = comp["cameras"][0]
    assert cam["position"] == [2, -2, 3]
    assert cam["fov_deg"] == 65
    assert -np.asarray(cam["rotation"]).reshape(3, 3)[:, 2] == pytest.approx(np.array([-2, 2, -3])/np.sqrt(17))
    assert comp["lights"][0]["intensity"] == 2.5
    assert comp["lights"][0]["color"] == pytest.approx([.2, .4, .6])
    assert next(body for body in result["model"]["bodies"] if body["name"] == "cube/root")["mass"] == .75
    model, _ = worker._compose(req, mj, np)
    cube_id = mj.mj_name2id(model, mj.mjtObj.mjOBJ_GEOM, "cube/shape")
    floor_id = mj.mj_name2id(model, mj.mjtObj.mjOBJ_GEOM, "floor/shape")
    assert model.geom_friction[cube_id, 0] == .3
    assert model.geom_friction[floor_id, 0] == .9


def test_seeded_sampling_constraints_and_saved_state_repeat(stage):
    record = asset("cube", props={"shape": "box", "half_size_m": [.05]*3})
    floor = asset("floor", props={"shape": "plane"}, kind="environment")
    randomization = [{"node_id": "cube", "parameter": axis, "minimum": low, "maximum": high}
                     for axis, low, high in [("position.x", -.2, .2), ("position.y", -.2, .2),
                                             ("position.z", 1., 2.), ("yaw", -1., 1.)]]
    req = request([("cube", record, None, [0., 0., 1.]), ("floor", floor, None, [0., 0., 0.])],
        randomization=randomization, constraints=[{"kind": "above_support", "nodes": ["cube", "floor"], "value": 1.4}])
    first, second = worker.execute(req), worker.execute(req)
    passed(first); passed(second)
    assert first["model"]["composition"] == second["model"]["composition"]
    assert first["model"]["composition"]["constraints"][0]["passed"]
    req["seed"] += 1
    assert worker.execute(req)["model"]["composition"]["nodes"]["cube"]["sampled_pose"] != first["model"]["composition"]["nodes"]["cube"]["sampled_pose"]
    req["scene"]["constraints"][0]["value"] = 4.
    failure = worker.execute(req)["engine_load"]
    assert "32 sampling" in failure["diagnosis"]
    issue, = failure["issues"]
    assert issue["node_ids"] == ["cube", "floor"]
    assert issue["constraint"]["measured_m"] < issue["constraint"]["required_m"] == 4.


@pytest.mark.parametrize("mutation", ["physics", "parameters", "primitive", "unit", "reference", "static_mass"])
def test_reject_unsupported_configuration(stage, mutation):
    record = asset("cube", props={"shape": "box", "half_size_m": [.1]*3})
    req = request([("cube", record, None, [0., 0., 1.])])
    if mutation == "physics": req["scene"]["physics"]["solver"] = "Newton"
    elif mutation == "parameters": req["scene"]["objects"][0]["parameters"] = {"scale": 2}
    elif mutation == "primitive": record["data"]["declared_properties"]["shape"] = "magic"
    elif mutation == "unit": record["data"]["units"] = "cm"
    elif mutation == "reference": req["scene"]["objects"][0]["asset"]["version_id"] = "wrong"
    else:
        record["data"]["declared_properties"]["dynamic"] = False
        req["scene"]["objects"][0]["parameters"] = {"mass_kg": .5}
    result = worker.execute(req)
    assert result["engine_load"]["status"] == "failed", result
    assert result["task_execution"] == "not_checked"
    assert [item["node_ids"] for item in result["engine_load"].get("issues", [])] == ([] if mutation == "physics" else [["cube"]])


def test_contact_observations_and_native_warning_owners(stage):
    from local_platform.scene_composition.diagnostics import physics_issues
    cube = asset("cube", props={"shape": "box", "half_size_m": [.05]*3})
    floor = asset("floor", props={"shape": "plane"}, kind="environment")
    req = request([("cube", cube, None, [0., 0., .04]), ("floor", floor, None, [0., 0., 0.])])
    result = worker.execute(req)
    passed(result)
    pair, = result["physics"]["contacts_initial"]["pairs"]
    assert pair["node_ids"] == ["cube", "floor"]
    assert pair["distance_m"] == pytest.approx(-.01)
    model, composition = worker._compose(req, mj, np)
    data = mj.MjData(model)
    warnings = [{"type": "mjWARN_BADQACC", "last_info": 1}]
    assert physics_issues(mj, model, data, composition["nodes"], warnings, "acceleration")[0]["node_ids"] == ["cube"]
    assert not physics_issues(mj, model, data, composition["nodes"], [], "global")


def test_native_compiler_failure_locates_named_body(stage):
    robot, path = file_node(stage, xml='<mujoco><worldbody><body name="massless"><joint/></body></worldbody></mujoco>')
    req = request([("arm", robot, path, [0., 0., 0.])])
    result = worker.execute(req)
    assert result["engine_load"]["issues"][0]["node_ids"] == ["arm"]


def test_portable_robot_extracts_only_robot_subtree(stage):
    from local_platform.portable.task import ROBOT_ID
    robot = asset("robot", kind="robot", props={"builtin_id": ROBOT_ID})
    req = request([("robot", robot, None, [1., 0., 0.])])
    result = worker.execute(req)
    passed(result)
    assert result["model"]["nq"] == 7
    assert result["model"]["nu"] == 7
    assert not any("cube" in geom["name"] or "floor" in geom["name"] for geom in result["geometry"]["geoms"])
    assert not result["model"]["composition"]["cameras"]


@pytest.mark.native
def test_full_native_panda_composition(stage, monkeypatch):
    directory = Path(os.environ.get('SIM_PLATFORM_TEST_PANDA_ASSETS',
        str(Path(__file__).resolve().parents[2] / '.runtimes/assets/mujoco-menagerie-b0655057a9df/franka_emika_panda')))
    path = directory / "panda.xml"
    if not path.is_file():
        pytest.skip("Local read-only Menagerie Panda fixture is unavailable")
    # Do not copy/download the original mesh assets. The service performs private
    # staging in production; this test explicitly reads the original fixture.
    monkeypatch.chdir(directory)
    robot = asset("panda", path=path, kind="robot")
    cube = asset("cube", props={"shape": "box", "half_size_m": [.03]*3})
    req = request([("panda", robot, path, [0., 0., .2]), ("cube", cube, None, [2., 0., 1.])])
    req["scene"]["objects"][0]["parameters"]["joint_positions"] = {"joint2": -.3, "finger_joint2": .02}
    result = worker.execute(req)
    passed(result)
    assert result["model"]["mesh_count"] > 0
    assert result["model"]["nu"] == 8
    assert result["model"]["nq"] == 16
    assert len(result["model"]["composition"]["nodes"]["panda"]["joints"]) == 9
    assert result["geometry"]["complete"] is True
    assert {g["node_id"] for g in result["geometry"]["geoms"]} == {"panda", "cube"}
    joints = {j["name"]: j for j in result["geometry"]["articulation"]["joints"]}
    assert joints["panda/joint2"]["value"] == pytest.approx(-.3)
    assert joints["panda/finger_joint2"]["value"] == pytest.approx(.02)
    assert joints["panda/finger_joint1"]["coupling"]["driver"] == "panda/finger_joint2"
    assert joints["panda/finger_joint1"]["value"] == pytest.approx(.02)
    original = mj.MjModel.from_xml_path(str(path))
    data = mj.MjData(original)
    for name, value in [("joint2", -.3), ("finger_joint1", .02), ("finger_joint2", .02)]:
        data.joint(name).qpos[0] = value
    mj.mj_forward(original, data)
    geom = next(g for g in result["geometry"]["geoms"] if g["body_id"] == joints["panda/finger_joint2"]["body"])
    assert geom["position"] == pytest.approx(data.geom_xpos[geom["id"]] + np.array([0, 0, .2]))
    for bad in ({"joint2": 1000}, {"missing": .5}, {"finger_joint1": .02}):
        req["scene"]["objects"][0]["parameters"]["joint_positions"] = bad
        assert worker.execute(req)["engine_load"]["status"] == "failed"


def test_json_reader_and_cli_failure_contract(stage):
    path = stage / "request.json"
    path.write_text('{"seed":1,"seed":2}')
    with pytest.raises(ValueError, match="Duplicate"):
        worker._read_request(path)
    path.write_text('{"seed":NaN}')
    with pytest.raises(ValueError, match="Non-finite"):
        worker._read_request(path)


def test_urdf_native_root_pose(stage):
    path = stage / "object.urdf"
    path.write_text('<robot name="object"><link name="base"><inertial><mass value="1"/>'
        '<inertia ixx=".1" ixy="0" ixz="0" iyy=".1" iyz="0" izz=".1"/></inertial>'
        '<visual><geometry><box size=".2 .4 .6"/></geometry></visual>'
        '<collision><geometry><box size=".2 .4 .6"/></geometry></collision></link></robot>')
    record = asset("urdf", path=path)
    record["data"]["format"] = "urdf"
    result = worker.execute(request([("object", record, path, [1., 2., 3.])]))
    passed(result)
    assert result["geometry"]["geoms"]
    assert all(item["node_id"] == "object" for item in result["geometry"]["geoms"])
    assert all(item["position"] == pytest.approx([1., 2., 3.]) for item in result["geometry"]["geoms"])


def test_model_identity_is_independent_of_staging_directory(stage):
    left, right = stage / "first", stage / "second"
    left.mkdir(); right.mkdir()
    mesh = 'v 0 0 0\nv 1 0 0\nv 0 1 0\nv 0 0 1\nf 1 3 2\nf 1 2 4\nf 1 4 3\nf 2 3 4\n'
    xml = '<mujoco><asset><mesh name="tetra" file="tetra.obj"/></asset><worldbody>'
    xml += '<geom name="tetra" type="mesh" mesh="tetra"/></worldbody></mujoco>'
    for directory in (left, right):
        (directory / "tetra.obj").write_text(mesh)
        (directory / "scene.xml").write_text(xml)
    record = asset("mesh", path=left / "scene.xml")
    record["data"]["files"].append({"path": "tetra.obj", "size_bytes": len(mesh.encode()),
                                   "sha256": hashlib.sha256(mesh.encode()).hexdigest()})
    req = request([("mesh", record, left / "scene.xml", [0., 0., 0.])])
    req["package_root"] = str(stage)
    first = worker.execute(req)
    req["nodes"][0]["entrypoint"] = str(right / "scene.xml")
    second = worker.execute(req)
    passed(first); passed(second)
    first_c, second_c = first["model"]["composition"], second["model"]["composition"]
    assert first_c["model_xml_sha256"] == second_c["model_xml_sha256"]
    assert first_c["compiled_initial_state"] == second_c["compiled_initial_state"]
    assert str(stage) not in json.dumps(first_c)


def test_saved_state_restores_exact_compiled_initial_values(stage):
    record = asset("cube", props={"shape": "box", "half_size_m": [.1]*3})
    req = request([("cube", record, None, [0., 0., 1.])])
    result = worker.execute(req)
    passed(result)
    model, _ = worker._compose(req, mj, np)
    data = mj.MjData(model)
    mj.mj_step(model, data)
    snapshot = result["model"]["composition"]["compiled_initial_state"]
    mj.mj_setState(model, data, np.asarray(snapshot["values"]), mj.mjtState.mjSTATE_INTEGRATION)
    mj.mj_forward(model, data)
    assert data.time == 0
    assert data.qpos == pytest.approx(result["physics"]["qpos_initial"])
    assert data.qvel == pytest.approx(np.zeros(model.nv))


@pytest.mark.egl
@pytest.mark.native
def test_cli_uses_bounded_worker_contract(stage):
    record = asset("cube", props={"shape": "box", "half_size_m": [.1]*3})
    req = request([("cube", record, None, [0., 0., 1.])])
    source, destination = stage / "request.json", stage / "result.json"
    source.write_text(json.dumps(req))
    env = dict(os.environ, PYTHONPATH=str(Path(worker.__file__).resolve().parents[2]),
               PYTHONDONTWRITEBYTECODE="1", SIM_PLATFORM_ASSET_PARENT_PID=str(os.getpid()))
    process = subprocess.run([sys.executable, "-m", "local_platform.scene_composition.worker",
                              str(source), str(destination)], cwd=stage, env=env,
                             capture_output=True, timeout=60)
    assert process.returncode == 0, process.stderr.decode()
    passed(json.loads(destination.read_text()))
