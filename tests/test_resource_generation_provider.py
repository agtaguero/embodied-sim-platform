"""Real saved Panda instances: exact replay, RGB alignment and bounded output."""
from copy import deepcopy
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time

import numpy as np
import pytest

from local_platform.composed_tasks import worker
from local_platform.generation import composed_panda_push as provider
from local_platform.generation.dataset import digest, read_episode
from local_platform.scene_composition.worker import _ref
from test_composed_task_worker import PANDA, ROOT, native_request


@pytest.fixture(scope="module")
def saved_source(tmp_path_factory):
    monkeypatch = pytest.MonkeyPatch()
    try:
        request = native_request.__wrapped__(monkeypatch)
        initial = worker.execute(request)
    finally:
        monkeypatch.undo()
    directory = tmp_path_factory.mktemp("composed-generation-native")
    root = directory / "inputs"
    package = root / "request-rgin-gen-test" / "files"
    robot = request["composition"]["nodes"][0]["asset"]
    staged = package / robot["resource_id"] / robot["version_id"]
    shutil.copytree(PANDA, staged)
    scene = {"kind": "scene", "resource_id": "scene", "version_id": "v_scene",
             "content_sha256": worker.digest(request["composition"]["scene"]),
             "data": request["composition"]["scene"]}
    task = request["task"]
    instance = {"kind": "instance", "resource_id": "instance", "version_id": "v_instance",
        "content_sha256": "1"*64, "data": {"task": _ref(task), "seed": request["composition"]["seed"],
        "static_configuration": {"native_snapshot": initial["snapshot"], "scene": _ref(scene)}}}
    nodes = deepcopy(request["composition"]["nodes"])
    nodes[0]["entrypoint"] = f"{robot['resource_id']}/{robot['version_id']}/panda.xml"
    entry = {"instance": instance, "task": task, "scene": scene, "nodes": nodes,
             "snapshot": initial["snapshot"], "source_family_id": "family-fixed-native-instance"}
    files = [{**item, "path": f"{robot['resource_id']}/{robot['version_id']}/{item['path']}"}
             for item in robot["data"]["files"]]
    binding = {"instances": [entry], "files": files, "runtime_identity": initial["runtime_identity"]}
    binding["identity_sha256"] = digest(binding)
    return directory, root, package, binding, request, initial


def make_spec(saved_source, **request):
    directory, root, package, binding, _, _ = saved_source
    identity = provider.runtime_identity()
    return {"sha256": "a"*64, "runtime_job_id": "gen-test", "resource_binding": deepcopy(binding),
        "execution": {"resource_inputs_root": str(root), "composed_runtime_identity": identity["source_runtime_identity"],
                      "provider_runtime_identity": identity},
        "recipe": {"id": "composed-test", "task_id": "custom.composed_panda_push_v1", "provider": "composed_panda_push"},
        "request": {"seed": 17, "max_wall_seconds": 90, "max_steps": 360, "max_candidates": 3,
                    "target_episodes": 1, "max_bytes": 96*1024**2, "split": "TRAIN", **request}}


@pytest.fixture(scope="module")
def native_reference(saved_source):
    request, initial = saved_source[-2:]
    with provider._directory(PANDA):
        return worker.execute({**request, "operation": "trial", "snapshot": initial["snapshot"]})


def child_generate(spec, output_dir):
    spec_path = output_dir.parent / (output_dir.name + "-spec.json")
    result_path = output_dir.parent / (output_dir.name + "-result.json")
    spec_path.write_text(json.dumps(spec))
    code = ("import json,sys; from pathlib import Path; "
            "from local_platform.generation.composed_panda_push import generate; "
            "s=json.loads(Path(sys.argv[1]).read_text()); "
            "r=generate(s,Path(sys.argv[2]),lambda kind,**fields: print(json.dumps(dict(type=kind,**fields)),flush=True)); "
            "Path(sys.argv[3]).write_text(json.dumps(r))")
    env = {**os.environ, "PYTHONPATH": str(ROOT), "PYTHONDONTWRITEBYTECODE": "1", "MUJOCO_GL": "egl",
           "PYOPENGL_PLATFORM": "egl", "OPENBLAS_NUM_THREADS": "1", "OMP_NUM_THREADS": "1", "MKL_NUM_THREADS": "1"}
    completed = subprocess.run([sys.executable, "-c", code, str(spec_path), str(output_dir), str(result_path)],
                               cwd=ROOT, env=env, capture_output=True, text=True, timeout=100)
    assert completed.returncode == 0, completed.stdout + completed.stderr
    return json.loads(result_path.read_text()), completed.stdout


def test_restore_exact_snapshot_and_controller_trajectory(saved_source, native_reference):
    _, _, package, binding, request, initial = saved_source
    with provider._directory(package.parent):
        runtime = provider.restore_runtime(binding["instances"][0], package, initial["runtime_identity"],
            deadline=time.monotonic()+60, max_bytes=96*1024**2)
    assert runtime.snapshot() == initial["snapshot"]
    assert runtime.observation() == initial["observation"]
    assert runtime.initial_state() == initial["initial_state"]
    actual = runtime.trial(360)
    assert actual == {key: native_reference[key] for key in actual}
    assert actual["success"] and all(actual["predicate"]["checks"].values())


def test_real_rgb_t_plus_one_commands_predicate_and_resume(saved_source, native_reference, tmp_path):
    spec = make_spec(saved_source)
    output = tmp_path / "accepted"
    result, events = child_generate(spec, output)
    assert result["accepted_episodes"] == 1, result
    assert result["stopped_reason"] == "target_reached"
    report = result["candidates"][0]
    assert report["status"] == "accepted" and report["seed_text"] == str(2**63-1)
    assert '"type": "candidate"' in events
    meta, arrays = read_episode(output, report["episode_path"])
    count = meta["T"]
    assert count > 200
    assert arrays["obs__rgb_overview"].shape == (count+1, 128, 128, 3)
    assert np.any(arrays["obs__rgb_overview"][0] != arrays["obs__rgb_overview"][100])
    assert np.any(arrays["obs__rgb_overview"][100] != arrays["obs__rgb_overview"][-1])
    assert arrays["obs__joint_position_rad"].shape == (count+1, 7)
    assert arrays["command__joint_position_target_rad"].shape == (count, 7)
    assert np.any(arrays["obs__joint_position_rad"][1:] != arrays["command__joint_position_target_rad"])
    for name, native in (("joint_position_rad", "joint_positions"),
                         ("joint_velocity_rad_s", "joint_velocities"), ("tcp_position_m", "tcp_position_m")):
        expected = [native_reference["observation"][native],
                    *[row["observation"][native] for row in native_reference["trajectory"]]]
        assert np.array_equal(arrays["obs__"+name], expected)
    assert np.array_equal(arrays["command__joint_position_target_rad"],
                          [row["command"]["joint_position_targets"] for row in native_reference["trajectory"]])
    assert np.array_equal(arrays["state__mujoco_integration"][0], saved_source[-1]["snapshot"]["values"])
    assert arrays["sim_time_ns"].dtype == np.int64
    assert np.array_equal(arrays["sim_time_ns"], np.arange(count+1, dtype=np.int64)*20_000_000)
    assert arrays["terminated"][-1] and not arrays["truncated"].any()
    assert arrays["rewards"][-1] == 1 and not arrays["rewards"][:-1].any()
    assert meta["profile"]["task_reward"] is None and not meta["quality"]["native_reward_available"]
    assert meta["source_family_id"] == "family-fixed-native-instance"
    assert meta["provenance"]["dataset_seed"] == 17
    assert meta["provenance"]["instance_seed_text"] == str(2**63-1)
    assert meta["quality"]["array_identity_complete"]
    before = {path.name: path.read_bytes() for path in (output/"episodes").iterdir()}
    spec["resume"] = {"completed_indices": [0], "accepted_episodes": 1}
    spec["request"]["target_episodes"] = 2
    resumed, _ = child_generate(spec, output)
    assert resumed["candidates"] == [] and resumed["accepted_episodes"] == 1
    assert resumed["stopped_reason"] == "instances_exhausted"
    assert before == {path.name: path.read_bytes() for path in (output/"episodes").iterdir()}


def test_short_failure_is_rejected_and_never_published(saved_source, tmp_path):
    result, _ = child_generate(make_spec(saved_source, max_steps=3), tmp_path/"short")
    report = result["candidates"][0]
    assert report["status"] == "rejected" and report["reason"] == "native_task_failure"
    assert report["termination"] == "time_limit" and report["steps"] == 3
    assert not all(report["predicate"]["checks"].values())
    assert result["accepted_episodes"] == 0 and result["stopped_reason"] == "instances_exhausted"
    assert not list((tmp_path/"short").rglob("*.npz"))


def test_byte_budget_stops_before_retaining_a_frame(saved_source, tmp_path):
    result, _ = child_generate(make_spec(saved_source, max_bytes=1024), tmp_path/"small")
    assert result["stopped_reason"] == "byte_budget"
    assert result["candidates"][0]["status"] == "rejected"
    assert result["candidates"][0]["reason"] == "byte_budget"
    assert not list((tmp_path/"small").rglob("*.npz"))


def test_saved_snapshot_tamper_is_execution_error(saved_source, tmp_path):
    spec = make_spec(saved_source)
    entry = spec["resource_binding"]["instances"][0]
    entry["snapshot"]["values"][1] += .001
    spec["resource_binding"]["identity_sha256"] = digest({k: v for k, v in spec["resource_binding"].items() if k != "identity_sha256"})
    result, _ = child_generate(spec, tmp_path/"tampered")
    assert result["accepted_episodes"] == 0
    assert result["candidates"][0]["status"] == "error"
    assert "Snapshot hash mismatch" in result["candidates"][0]["detail"]
    assert not list((tmp_path/"tampered").rglob("*.npz"))


def test_edited_pose_mass_changes_native_model_and_invalidates_saved_state(saved_source):
    _, _, package, binding, _, initial = saved_source
    entry = deepcopy(binding["instances"][0])
    obj = entry["scene"]["data"]["objects"][1]
    obj["position"][0] += .015
    obj["parameters"]["mass_kg"] = .12
    with provider._directory(package.parent):
        composition = provider._composition(entry, package)
        import mujoco as mj
        model, summary = provider.composition_worker._compose(composition, mj, np)
        object_id = mj.mj_name2id(model, mj.mjtObj.mjOBJ_BODY, "cube/root")
        assert model.body_mass[object_id] == pytest.approx(.12)
        assert model.body_pos[object_id][0] == pytest.approx(.415)
        assert summary["model_identity_sha256"] != initial["composition"]["source_composed_model_identity_sha256"]
        with pytest.raises(ValueError, match="model_identity_sha256"):
            provider.restore_runtime(entry, package, initial["runtime_identity"], deadline=time.monotonic()+60, max_bytes=1024**2)


def test_binding_identity_and_duplicate_instances_fail_closed(saved_source):
    spec = make_spec(saved_source)
    spec["resource_binding"]["files"][0]["sha256"] = "0"*64
    with pytest.raises(ValueError, match="binding identity"):
        provider._inputs(spec)
    spec = make_spec(saved_source)
    spec["resource_binding"]["instances"] *= 2
    spec["resource_binding"]["identity_sha256"] = digest({k: v for k, v in spec["resource_binding"].items() if k != "identity_sha256"})
    with pytest.raises(ValueError, match="only once"):
        provider._inputs(spec)


def test_materialized_input_tamper_and_traversal_rejected(saved_source):
    spec = make_spec(saved_source)
    package = saved_source[2]
    item = next(item for item in spec["resource_binding"]["files"] if item["path"].endswith("panda.xml"))
    path = package / item["path"]
    original = path.read_bytes()
    try:
        path.write_bytes(original + b"\n")
        with pytest.raises(ValueError, match="Materialized resource file differs"):
            provider._inputs(spec)
    finally:
        path.write_bytes(original)
    spec["resource_binding"]["files"][0]["path"] = "../outside.xml"
    spec["resource_binding"]["identity_sha256"] = digest({k: v for k, v in spec["resource_binding"].items() if k != "identity_sha256"})
    with pytest.raises(ValueError, match="Unsafe artifact path"):
        provider._inputs(spec)
