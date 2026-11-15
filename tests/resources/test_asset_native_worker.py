"""Real native loading, geometry transforms, dynamics and worker containment."""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys

import numpy as np
import pytest

from local_platform.asset_inspection import worker
from local_platform.native.worker_identity import worker_code_identity


pytest.importorskip("mujoco")
ROOT = Path(__file__).resolve().parents[2]


def _asset(tmp_path, xml, name="model.xml"):
    path = tmp_path / name
    path.write_text(xml)
    return path


def _falling_xml(gravity="0 0 -9.81"):
    return f'''<mujoco><option timestep=".01" gravity="{gravity}"/>
      <worldbody><geom name="floor" type="plane" size="2 2 .1"/>
        <body name="ball" pos="0 0 1"><freejoint name="root"/>
          <geom name="ball_visual" type="sphere" size=".1" mass="2"/>
        </body></worldbody></mujoco>'''


def test_native_mjcf_exact_steps_gravity_and_initial_geometry(tmp_path):
    result = worker.inspect_asset(_asset(tmp_path, _falling_xml()), 7)
    assert result["schema_version"] == "asset-native-inspection.v1"
    assert result["engine_load"]["status"] == "passed"
    physics = result["physics"]
    assert physics["status"] == "passed"
    assert physics["requested_steps"] == physics["completed_steps"] == 7
    assert physics["simulation_seconds"] == pytest.approx(.07)
    assert physics["finite"] and physics["warnings"] == []
    assert physics["qpos_final"][2] < physics["qpos_initial"][2] == 1
    assert physics["qvel_final"][2] == pytest.approx(-9.81 * .07)
    assert physics["contacts_initial"] == {"count": 0, "min_distance": None}
    ball = next(geom for geom in result["geometry"]["geoms"] if geom["name"] == "ball_visual")
    assert ball["position"] == [0, 0, 1]
    assert result["geometry"]["complete"]
    assert result["model"]["nq"] == 7 and result["model"]["nv"] == 6
    assert result["model"]["bodies"][1]["mass"] == 2
    assert result["task_execution"] == "not_checked"


def test_native_urdf_loads_actual_geometry_and_joint_limits(tmp_path):
    urdf = '''<robot name="arm"><link name="base"/>
      <link name="arm"><inertial><mass value="1"/>
        <inertia ixx=".1" ixy="0" ixz="0" iyy=".1" iyz="0" izz=".1"/></inertial>
        <collision><origin xyz="0 0 .3"/><geometry><box size=".1 .2 .6"/></geometry></collision>
      </link><joint name="hinge" type="revolute"><parent link="base"/><child link="arm"/>
        <origin xyz="0 0 1"/><axis xyz="0 1 0"/>
        <limit effort="10" velocity="1" lower="-.5" upper=".75"/></joint></robot>'''
    result = worker.inspect_asset(_asset(tmp_path, urdf, "arm.urdf"), 4)
    assert result["engine_load"]["status"] == result["physics"]["status"] == "passed"
    assert result["model"]["joints"][0]["range"] == [-.5, .75]
    assert result["model"]["joints"][0]["limited"]
    assert result["geometry"]["geoms"][0]["type"] == "box"
    assert result["geometry"]["geoms"][0]["size"] == [.05, .1, .3]
    np.testing.assert_allclose(result["geometry"]["geoms"][0]["position"], [0, 0, 1.3])


def test_asymmetric_offcenter_scaled_mesh_uses_compiled_frame_once(tmp_path):
    # A scalene tetrahedron with a far-away source origin makes applying the
    # compiler offsets twice, ignoring them, or scaling geom_size fail visibly.
    vertices = np.array([[2, 3, 4], [4, 3, 4], [2, 6, 4], [2, 3, 9]], dtype=float)
    xml = '''<mujoco><asset><mesh name="offset" scale="2 3 4"
      vertex="2 3 4 4 3 4 2 6 4 2 3 9"/></asset><worldbody>
      <body pos="1 2 3" quat=".7071067811865476 0 0 .7071067811865476">
        <geom name="mesh" type="mesh" mesh="offset" pos=".5 -.25 2"/>
      </body></worldbody></mujoco>'''
    result = worker.inspect_asset(_asset(tmp_path, xml), 1)
    assert result["physics"]["status"] == "passed"
    geometry = result["geometry"]
    geom, mesh = geometry["geoms"][0], geometry["meshes"][0]
    import base64
    assert mesh['encoding'] == 'float32-uint32-le-base64'
    decoded_vertices = np.frombuffer(base64.b64decode(mesh['vertices_base64']), dtype='<f4').reshape(-1, 3)
    decoded_faces = np.frombuffer(base64.b64decode(mesh['faces_base64']), dtype='<u4').reshape(-1, 3)
    assert mesh['vertex_count'] == len(decoded_vertices) == 4
    actual = decoded_vertices @ np.asarray(geom["rotation"]).reshape(3, 3).T + geom["position"]
    body_rotation = np.array([[0, -1, 0], [1, 0, 0], [0, 0, 1]])
    expected = (vertices * [2, 3, 4] + [.5, -.25, 2]) @ body_rotation.T + [1, 2, 3]
    np.testing.assert_allclose(actual, expected, atol=3e-6)
    assert len(decoded_faces) == mesh['face_count'] == 4
    assert all(0 <= index < 4 for face in decoded_faces for index in face)
    assert geom["mesh_id"] == mesh["id"] == 0


def test_primitive_material_texture_and_unsupported_heightfield(tmp_path):
    xml = '''<mujoco><asset>
      <texture name="texture" type="2d" builtin="flat" width="4" height="4"/>
      <material name="paint" texture="texture" rgba=".2 .3 .4 .5"/>
      <hfield name="terrain" nrow="2" ncol="2" size="1 1 .1 .1"/>
      </asset><worldbody>
      <geom type="hfield" hfield="terrain"/>
      <geom name="ball" type="sphere" size=".2" pos="0 0 2" material="paint"/>
      <geom type="box" size=".1 .2 .3" pos="1 0 2"/>
      <geom type="ellipsoid" size=".1 .2 .3" pos="2 0 2"/>
      <geom type="capsule" size=".1 .2" pos="3 0 2"/>
      <geom type="cylinder" size=".1 .2" pos="4 0 2"/>
      </worldbody></mujoco>'''
    result = worker.inspect_asset(_asset(tmp_path, xml), 1)
    assert result["physics"]["status"] == "passed"
    geometry = result["geometry"]
    assert not geometry["complete"]
    assert len(geometry["omitted_geoms"]) == 1
    assert {item["type"] for item in geometry["geoms"]} == {"sphere", "box", "ellipsoid", "capsule", "cylinder"}
    np.testing.assert_allclose(geometry["geoms"][0]["rgba"], [.2, .3, .4, .5])
    assert any("Textures" in item for item in geometry["limitations"])


def test_contact_summary_contains_initial_penetration(tmp_path):
    result = worker.inspect_asset(_asset(tmp_path, _falling_xml().replace('pos="0 0 1"', 'pos="0 0 .05"')), 2)
    assert result["physics"]["status"] == "passed"
    assert result["physics"]["contacts_initial"]["count"] == 1
    assert result["physics"]["contacts_initial"]["min_distance"] == pytest.approx(-.05)


def test_native_compiler_failure_is_bounded_and_never_a_physics_pass(tmp_path):
    result = worker.inspect_asset(_asset(tmp_path, '<mujoco><worldbody><geom type="missing"/></worldbody></mujoco>'), 2)
    assert result["engine_load"]["status"] == "failed"
    assert "invalid keyword" in result["engine_load"]["diagnosis"].lower()
    assert len(result["engine_load"]["diagnosis"]) <= 2000
    assert result["physics"]["status"] == "not_checked"
    assert result["physics"]["completed_steps"] == 0
    assert not result["geometry"]["complete"]


def test_declared_engine_version_mismatch_fails_before_native_compilation(tmp_path, monkeypatch):
    import mujoco

    # Malformed input would give a compiler error if the version gate ran late.
    path = _asset(tmp_path, "this is not valid XML")
    result = worker.inspect_asset(path, 1, expected_engine_version="0.0.not-installed")
    assert result["engine_load"]["status"] == "failed"
    assert "does not match" in result["engine_load"]["diagnosis"]
    assert result["runtime_identity"]["versions"]["mujoco"] == mujoco.__version__
    assert result["physics"]["status"] == "not_checked"
    assert result["physics"]["completed_steps"] == 0
    valid_path = _asset(tmp_path, _falling_xml())
    monkeypatch.chdir(tmp_path)
    result = worker.execute({"implementation_sha256": worker_code_identity(worker.WORKER_MODULE), "entrypoint": str(valid_path), "steps": 1,
                             "expected_engine_version": mujoco.__version__})
    assert result["physics"]["status"] == "passed"


def test_nonfinite_compiled_metadata_cannot_escape_as_invalid_json(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    path = _asset(tmp_path, _falling_xml("0 0 nan"))
    result = worker.inspect_asset(path, 1)
    assert result["engine_load"]["status"] == "passed"
    assert result["physics"]["status"] == "failed"
    assert result["physics"]["completed_steps"] == 0
    assert result["model"] == {}
    worker._write_result(tmp_path / "finite-result.json", result)
    assert json.loads((tmp_path / "finite-result.json").read_text())["engine_load"]["status"] == "passed"


def test_native_auto_reset_warning_cannot_look_like_finite_physics_pass(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)  # MuJoCo's native warning log belongs to test scratch.
    result = worker.inspect_asset(_asset(tmp_path, _falling_xml("0 0 -1e30")), 8)
    assert result["engine_load"]["status"] == "passed"
    physics = result["physics"]
    assert physics["status"] == "failed"
    assert physics["finite"]  # The engine reset still produces finite numbers.
    assert physics["completed_steps"] == 1
    assert physics["warnings"][0]["type"] == "mjWARN_BADQACC"
    assert physics["warnings"][0]["count"] > 0


def test_model_bounds_checked_before_data_allocation(tmp_path, monkeypatch):
    import mujoco

    path = _asset(tmp_path, _falling_xml())
    monkeypatch.setattr(worker, "MAX_MODEL_COUNT", 1)
    def unexpected_data(*_):
        pytest.fail("Oversized compiled model must be rejected before allocating data")
    monkeypatch.setattr(mujoco, "MjData", unexpected_data)
    result = worker.inspect_asset(path, 2)
    assert result["engine_load"]["status"] == "passed"
    assert result["physics"]["status"] == "failed"
    assert "nbody exceeds" in result["physics"]["diagnosis"]


def test_compiled_mesh_counts_are_bounded_before_extracting_geometry(tmp_path, monkeypatch):
    path = _asset(tmp_path, '''<mujoco><asset><mesh name="tetra"
      vertex="0 0 0 1 0 0 0 1 0 0 0 1"/></asset>
      <worldbody><geom type="mesh" mesh="tetra"/></worldbody></mujoco>''')
    monkeypatch.setattr(worker, "MAX_MESH_VERTICES", 3)
    result = worker.inspect_asset(path, 1)
    assert result["engine_load"]["status"] == "passed"
    assert result["physics"]["status"] == "failed"
    assert "vertices or triangles exceed" in result["physics"]["diagnosis"]
    assert not result["geometry"]["complete"]


def test_geometry_size_limit_explicitly_omits_preview_without_claiming_complete(tmp_path, monkeypatch):
    monkeypatch.setattr(worker, "MAX_GEOMETRY_BYTES", 512)
    result = worker.inspect_asset(_asset(tmp_path, _falling_xml()), 2)
    assert result["physics"]["status"] == "passed"
    assert not result["geometry"]["complete"]
    assert result["geometry"]["geoms"] == []
    assert result["geometry"]["omitted_geom_count"] == 2


def test_attributes_are_sampled_and_truncation_is_explicit(tmp_path):
    bodies = ''.join(f'<body name="body{i}"><geom type="sphere" size=".1"/></body>' for i in range(260))
    result = worker.inspect_asset(_asset(tmp_path, f'<mujoco><worldbody>{bodies}</worldbody></mujoco>'), 1)
    assert result["model"]["body_count"] == 261
    assert len(result["model"]["bodies"]) == 256
    assert result["model"]["truncated"]["bodies"]


def test_worker_identity_contains_only_new_inspection_sources_and_runtime_versions():
    identity = worker.runtime_identity()
    assert set(identity["sources"]) == set(worker.implementation_sources())
    assert "local_platform/native/worker_identity.py" in identity["sources"]
    assert "local_platform/asset_inspection/service.py" not in identity["sources"]
    assert all(identity["versions"][key] for key in ("python", "numpy", "mujoco"))
    assert identity["sources"]["local_platform/asset_inspection/worker.py"] == hashlib.sha256(Path(worker.__file__).read_bytes()).hexdigest()
    digest = identity.pop("sha256")
    assert digest == hashlib.sha256(worker._encode(identity)).hexdigest()


@pytest.mark.parametrize("steps", [0, 101, True, 1.2, "5"])
def test_invalid_step_requests_rejected(tmp_path, steps):
    with pytest.raises(ValueError, match="steps"):
        worker.inspect_asset(_asset(tmp_path, _falling_xml()), steps)


def _cli(tmp_path, request, parent_pid=None):
    request_path, result_path = tmp_path / "request.json", tmp_path / "result.json"
    request_path.write_text(json.dumps(dict(request, implementation_sha256=worker_code_identity(worker.WORKER_MODULE))))
    env = {**os.environ, "PYTHONPATH": str(ROOT)}
    if parent_pid is not None:
        env["SIM_PLATFORM_ASSET_PARENT_PID"] = str(parent_pid)
    process = subprocess.run([sys.executable, "-m", "local_platform.asset_inspection.worker",
                              str(request_path), str(result_path)], cwd=tmp_path, env=env,
                             capture_output=True, timeout=30)
    return process, json.loads(result_path.read_text())


def test_cli_native_load_and_service_parent_guard(tmp_path):
    path = _asset(tmp_path, _falling_xml())
    process, result = _cli(tmp_path, {"entrypoint": str(path), "steps": 3}, os.getpid())
    assert process.returncode == 0, process.stderr.decode()
    assert result["physics"]["completed_steps"] == 3
    assert result["physics"]["status"] == "passed"
    assert not list(tmp_path.glob("*.tmp"))
    process, result = _cli(tmp_path, {"entrypoint": str(path), "steps": 3}, os.getpid() + 1000000)
    assert process.returncode == 1
    assert "parent PID changed" in result["engine_load"]["diagnosis"]


def test_cli_contains_cpu_memory_file_wall_time_and_parent_death(tmp_path):
    code = '''import ctypes,json,resource,signal
from local_platform.asset_inspection.worker import _configure_service_limits
_configure_service_limits()
value=ctypes.c_int()
ctypes.CDLL(None).prctl(2,ctypes.byref(value),0,0,0)
print(json.dumps({"cpu":resource.getrlimit(resource.RLIMIT_CPU),"memory":resource.getrlimit(resource.RLIMIT_AS),
"file":resource.getrlimit(resource.RLIMIT_FSIZE),"alarm":signal.alarm(0),"parent_signal":value.value}))'''
    process = subprocess.run([sys.executable, "-c", code], cwd=tmp_path,
                             env={**os.environ, "PYTHONPATH": str(ROOT), "SIM_PLATFORM_ASSET_PARENT_PID": str(os.getpid())},
                             capture_output=True, timeout=10)
    assert process.returncode == 0, process.stderr.decode()
    limits = json.loads(process.stdout)
    assert 0 < limits["cpu"][0] <= 45
    assert 0 < limits["memory"][0] <= 2 * 1024**3
    assert 0 < limits["file"][0] <= worker.MAX_RESULT_BYTES
    assert 0 < limits["alarm"] <= 55
    assert limits["parent_signal"] == 9


def test_importing_inspection_worker_does_not_import_native_libraries(tmp_path):
    process = subprocess.run([sys.executable, "-c", "import sys; import local_platform.asset_inspection.worker; "
                              "assert 'mujoco' not in sys.modules; assert 'numpy' not in sys.modules"],
                             cwd=tmp_path, env={**os.environ, "PYTHONPATH": str(ROOT)},
                             capture_output=True, timeout=10)
    assert process.returncode == 0, process.stderr.decode()


def test_request_and_result_byte_limits_and_staging_boundary(tmp_path, monkeypatch):
    request = tmp_path / "oversized.json"
    request.write_bytes(b" " * (worker.MAX_REQUEST_BYTES + 1))
    with pytest.raises(ValueError, match="size limit"):
        worker._read_request(request)
    request.write_text('{"steps":1,"steps":2}')
    with pytest.raises(ValueError, match="Duplicate"):
        worker._read_request(request)
    with pytest.raises(ValueError, match="staging directory"):
        worker.execute({"implementation_sha256": worker_code_identity(worker.WORKER_MODULE), "entrypoint": "/etc/passwd", "steps": 1})
    monkeypatch.setattr(worker, "MAX_REPORT_BYTES", 32)
    with pytest.raises(ValueError, match="report exceeds"):
        worker._write_result(tmp_path / "result.json", {"large": "x" * 64})
