"""CPU tests of capture ordering, provenance, admission and process cleanup."""
import copy
import inspect
import os
from pathlib import Path
import subprocess
import sys
import threading
import time

from fastapi import FastAPI
from fastapi.testclient import TestClient
import numpy as np
import pytest

from local_platform.generation.capture import CaptureService, code_identity, mount_capture_api
from local_platform.generation.capture_models import CaptureRequest
from local_platform.generation.capture_worker import CaptureLimit, CaptureSession, verify_capture_runtime
from local_platform.generation.dataset import read_episode
from local_platform.generation.portable.task import ROBOT_ID, TASK_ID, scene
from local_platform.generation.service import GenerationService
from local_platform.generation.worker import code_identity as worker_code_identity
from local_platform.server import Manager


class FakeKin:
    def __init__(self, settings):
        pass

    def solve(self, target, q, **kwargs):
        return np.asarray(q).copy() + .001


class FakeEngine:
    def __init__(self, settings, q=None, **kwargs):
        self.settings, self.steps, self.closed = settings, 0, False

    def state(self):
        cube = self.settings["goal_position_m"] if self.steps else self.settings["cube_position_m"]
        return {"joint_position_rad": np.ones(7) * self.steps, "joint_velocity_rad_s": np.zeros(7),
                "tcp_position_m": np.array([.4, 0., .16]), "cube_position_m": np.asarray(cube),
                "cube_quaternion_wxyz": np.array([1., 0, 0, 0]), "cube_velocity_m_s": np.zeros(3)}

    def step(self, q):
        self.steps += 12

    def image(self):
        return np.arange(120 * 160 * 3, dtype=np.uint8).reshape(120, 160, 3)

    def close(self):
        self.closed = True

    @property
    def provenance(self):
        return {"engine": "unit-test-fake", "physics_steps": self.steps}


def recipe():
    return {"id": "portable-mujoco-test", "provider": "portable_mujoco", "method": "SCRIPT_PLANNER",
            "task_id": TASK_ID, "backend_id": "portable_mujoco", "robot_id": ROBOT_ID,
            "control_mode": "joint_position", "identity_sha256": "test-identity", "available": True,
            "execution": {"python": sys.executable}}


def session(**changes):
    request = CaptureRequest(recipe_id=recipe()["id"], **changes).model_dump()
    spec = {"id": "test-capture", "request": request, "recipe": recipe(), "capture_code_sha256": code_identity()}
    return CaptureSession(spec, FakeEngine(scene(request["seed"])), FakeKin(None))


def packet(sequence=1, deadman=True, velocity=(.06, 0, 0)):
    return {"sequence": sequence, "deadman": deadman, "velocity_m_s": velocity}


def test_deadman_idle_duplicate_and_out_of_order_never_repeat_physics():
    capture = session()
    capture.step(packet(deadman=False))
    assert capture.engine.steps == 0
    capture.step(packet(sequence=2))
    capture.step(packet(sequence=2))
    assert capture.engine.steps == 12
    with pytest.raises(ValueError, match="序列"):
        capture.step(packet(sequence=4))
    with pytest.raises(ValueError, match="序列"):
        capture.step(packet(sequence=2, velocity=(0, 0, 0)))
    assert capture.engine.steps == 12


@pytest.mark.parametrize("velocity", [(1, 0, 0), (float("nan"), 0, 0), (.1, .1, .1)])
def test_invalid_velocity_never_reaches_native_step(velocity):
    capture = session()
    with pytest.raises(ValueError):
        capture.step(packet(velocity=velocity))
    assert capture.engine.steps == 0


def test_step_memory_time_and_workspace_budgets_stop_before_physics():
    capture = session(max_steps=1)
    capture.step(packet())
    with pytest.raises(CaptureLimit, match="step_budget"):
        capture.step(packet(sequence=2))
    assert capture.engine.steps == 12
    capture = session()
    capture.bytes = capture.spec["request"]["max_bytes"]
    with pytest.raises(CaptureLimit, match="byte_budget"):
        capture.step(packet())
    assert capture.engine.steps == 0
    capture = session()
    capture.started -= 601
    with pytest.raises(CaptureLimit, match="wall_budget"):
        capture.step(packet())
    capture = session()
    capture.target = np.array([.75, 0, .1])
    with pytest.raises(ValueError, match="工作空间"):
        capture.step(packet())
    assert capture.engine.steps == 0


def test_successful_capture_preserves_t_plus_one_and_distinguishes_human_input(tmp_path):
    capture = session()
    capture.step(packet())
    capture.step(packet(sequence=2, deadman=False))
    capture.step(packet(sequence=3, velocity=(0, 0, 0)))
    result = capture.finish(tmp_path)
    metadata, arrays = read_episode(tmp_path, result["episode_path"])
    assert metadata["provenance"]["method"] == "HUMAN_TELEOPERATION"
    assert metadata["provenance"]["source_kind"] == "native_teleoperation"
    assert metadata["T"] == 2
    assert arrays["obs__rgb_overview"].shape == (3, 120, 160, 3)
    assert arrays["command__device_sequence"].tolist() == [1, 3]
    assert not np.array_equal(arrays["command__joint_position_target_rad"], arrays["obs__joint_position_rad"][1:])
    assert arrays["sim_time_ns"].tolist() == [0, 50_000_000, 100_000_000]


def test_unsuccessful_capture_is_not_publishable(tmp_path):
    capture = session()
    capture.step(packet())
    capture.states[-1]["cube_position_m"] = capture.states[0]["cube_position_m"].copy()
    result = capture.finish(tmp_path)
    assert not result["quality"]["accepted"]
    assert result["episode_path"] is None
    assert not (tmp_path / "episodes").exists()


def test_portable_capture_preserves_submitted_and_measured_numeric_bytes(tmp_path):
    class ExactEngine(FakeEngine):
        def __init__(self, settings):
            super().__init__(settings)
            self.submitted = []

        def step(self, q):
            self.submitted.append(np.asarray(q).copy())
            super().step(q)

        def state(self):
            result = super().state()
            # Deliberately distinguish native double precision from float32;
            # keep a native float32 field too, so casting everything to double
            # cannot accidentally satisfy this contract.
            result['joint_position_rad'] += np.arange(7) * 1e-10 + 1e-11
            result['joint_velocity_rad_s'] = result['joint_velocity_rad_s'].astype(np.float32)
            return result

    capture = session(device='external')
    capture.engine = ExactEngine(capture.settings)
    capture.states = [capture.engine.state()]
    capture.step(packet(velocity=(.0123456789012345, -.0234567890123456, .0345678901234567)))
    result = capture.finish(tmp_path)
    metadata, arrays = read_episode(tmp_path, result['episode_path'])
    for name, expected in {
        'command__joint_position_target_rad': np.stack(capture.engine.submitted),
        'command__ee_target_world_m': np.stack(capture.targets),
        'command__device_velocity_world_m_s': np.stack(capture.inputs),
        **{('obs__' if key.startswith('joint_') else 'state__') + key:
           np.stack([state[key] for state in capture.states]) for key in capture.states[0]},
    }.items():
        assert arrays[name].dtype == expected.dtype, name
        assert arrays[name].tobytes() == expected.tobytes(), name
    submitted = arrays['command__joint_position_target_rad']
    assert np.any(submitted != submitted.astype(np.float32).astype(submitted.dtype))
    assert 'no float32 quantization' in metadata['profile']['numeric_storage']


@pytest.mark.parametrize("field,value", [("python", "/other/python"), ("python_version", "0.0.0"),
                                          ("versions", {"numpy": "0.0.0"})])
def test_frozen_runtime_is_checked_before_native_engine_initialization(field, value):
    spec = {"execution": dict(recipe()["execution"], **{field: value}),
            "worker_code_sha256": worker_code_identity(), "capture_code_sha256": code_identity()}
    with pytest.raises(ValueError, match="differs|changed"):
        verify_capture_runtime(spec)


@pytest.mark.parametrize("field", ["worker_code_sha256", "capture_code_sha256"])
def test_changed_capture_or_worker_code_is_rejected(field):
    spec = {"execution": recipe()["execution"], "worker_code_sha256": worker_code_identity(),
            "capture_code_sha256": code_identity(), field: "changed"}
    with pytest.raises(ValueError, match="changed"):
        verify_capture_runtime(spec)


@pytest.fixture
def setup(tmp_path, monkeypatch):
    class FakeManager:
        directory = tmp_path / "data"
        compute_lock = threading.Lock()
        terminate = staticmethod(Manager.terminate)
    recipes = [recipe()]
    manager = FakeManager()
    generation = GenerationService(manager, lambda: {"items": copy.deepcopy(recipes)})
    service = CaptureService(manager, generation, catalog=lambda: {"items": copy.deepcopy(recipes)})
    # The transport/process tests replace only native simulation with a clearly
    # marked fake. Production worker, command parser, lifecycle and writer run.
    worker = tmp_path / "fake_capture.py"
    worker.write_text("import numpy as np\n" + inspect.getsource(FakeKin) + "\n" + inspect.getsource(FakeEngine) + "\n"
                      "import local_platform.generation.capture_worker as c\n"
                      "import local_platform.generation.portable.engines as e\n"
                      "c.Kinematics = FakeKin\ne.MujocoEngine = FakeEngine\nc.main()\n")
    def spawn(directory, recipe):
        environment = os.environ.copy()
        environment["PYTHONPATH"] = str(Path(__file__).resolve().parents[1]) + os.pathsep + environment.get("PYTHONPATH", "")
        return subprocess.Popen([sys.executable, "-u", str(worker), "--spec", str(directory / "spec.json"),
                                 "--output-dir", str(directory / "output")], stdin=subprocess.PIPE,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, bufsize=1,
                                start_new_session=True, env=environment)
    monkeypatch.setattr(service, "_spawn", spawn)
    service.start()
    app = FastAPI()
    mount_capture_api(app, service)
    with TestClient(app) as client:
        yield service, generation, client, recipes
    service.close()


def create(client, **changes):
    response = client.post("/api/capture-sessions", json={"recipe_id": recipe()["id"], **changes})
    assert response.status_code == 201, response.text
    capture = response.json()
    return capture, {"X-Capture-Token": capture["token"]}


def test_capture_requires_accepted_recipe_and_available_compute(setup):
    service, _, client, recipes = setup
    recipes[0]["available"] = False
    assert client.post("/api/capture-sessions", json={"recipe_id": recipe()["id"]}).status_code == 409
    assert not service.manager.compute_lock.locked()
    recipes[0]["available"] = True
    service.manager.compute_lock.acquire()
    try:
        assert client.post("/api/capture-sessions", json={"recipe_id": recipe()["id"]}).status_code == 409
    finally:
        service.manager.compute_lock.release()
    assert client.post("/api/capture-sessions", json={"recipe_id": "other"}).status_code == 422


def test_process_capture_publishes_independent_native_teleoperation_dataset(setup):
    service, generation, client, _ = setup
    capture, headers = create(client)
    route = "/api/capture-sessions/" + capture["id"]
    assert client.get(route).status_code == 403
    assert service.manager.compute_lock.locked()
    assert client.post(route + "/input", headers=headers, json=packet()).status_code == 200
    assert client.post(route + "/input", headers=headers, json=packet()).json()["steps"] == 1
    response = client.post(route + "/finish", headers=headers)
    assert response.status_code == 200, response.text
    result = response.json()
    assert result["status"] == "saved"
    manifest = generation.dataset(result["dataset_id"])
    assert manifest["quality_origin"] == "native_teleoperation"
    assert manifest["native_success_verified"]
    assert len(manifest["episodes"]) == 1
    assert not service.manager.compute_lock.locked()
    assert not (service.root / capture["id"] / "output").exists()


def test_cancel_is_idempotent_and_lease_expiry_releases_compute(setup):
    service, _, client, _ = setup
    capture, headers = create(client)
    route = "/api/capture-sessions/" + capture["id"]
    assert client.post(route + "/cancel", headers=headers).json()["status"] == "cancelled"
    assert client.post(route + "/cancel", headers=headers).json()["status"] == "cancelled"
    assert not service.manager.compute_lock.locked()
    capture, headers = create(client)
    record = service.sessions[capture["id"]]
    record["last_contact"] -= 9
    deadline = time.monotonic() + 2
    while time.monotonic() < deadline and service.manager.compute_lock.locked():
        time.sleep(.05)
    assert record["summary"]["status"] == "expired"
    assert record["process"].poll() is not None
    assert not service.manager.compute_lock.locked()


def test_recipe_changes_before_publication_fail_closed(setup):
    service, generation, client, recipes = setup
    capture, headers = create(client)
    route = "/api/capture-sessions/" + capture["id"]
    client.post(route + "/input", headers=headers, json=packet())
    recipes[0]["identity_sha256"] = "changed"
    assert client.post(route + "/finish", headers=headers).status_code == 409
    assert client.get(route, headers=headers).json()["status"] == "failed"
    assert generation.list_datasets()["items"] == []
    assert not service.manager.compute_lock.locked()
    failed = client.get(route, headers=headers).json()
    assert failed["recovery_directory"].endswith("/output")
    metadata, _ = read_episode(failed["recovery_directory"], "episodes/capture-episode.json")
    assert metadata["quality"]["accepted"]
    recovered = CaptureService(service.manager, generation)
    assert recovered.get(capture["id"], capture["token"])["recovery_directory"] == failed["recovery_directory"]
    assert (service.root / capture["id"] / "output/episodes/capture-episode.json").is_file()


def test_restart_marks_unfinished_capture_and_removes_only_unpublished_outputs(setup):
    service, generation, client, _ = setup
    capture, headers = create(client)
    record = service.sessions[capture["id"]]
    service.close()
    summary = record["summary"]
    summary["status"] = "running"
    from local_platform.generation.dataset import atomic_json
    atomic_json(record["directory"] / "session.json", summary)
    output = record["directory"] / "output"
    output.mkdir()
    (output / "partial.npz").write_bytes(b"partial")
    recovered = CaptureService(service.manager, generation)
    assert recovered.get(capture["id"], capture["token"])["status"] == "interrupted"
    assert not output.exists()
