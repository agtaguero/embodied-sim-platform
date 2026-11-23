"""CPU tests of capture ordering, provenance, admission and process cleanup."""
import copy
import inspect
import os
from pathlib import Path
import subprocess
import sys
import time

from fastapi import FastAPI
from fastapi.testclient import TestClient
import numpy as np
import pytest

from local_platform.generation.capture import CaptureService, code_identity, mount_capture_api
from local_platform.generation.capture_models import CaptureRequest
from local_platform.generation.capture_worker import CaptureLimit, verify_capture_runtime
from local_platform.generation.capture_portable import CaptureSession
from local_platform.data_assets.dataset import read_episode
from local_platform.portable.task import ROBOT_ID, TASK_ID, scene
from local_platform.generation_control.service import GenerationService
from local_platform.generation.worker import code_identity as worker_code_identity
from local_platform.runs.manager import Manager


@pytest.mark.parametrize("owner,parents,expected", [
    ("1", (1, 1), ValueError),
    (None, (1, 1), RuntimeError),
    ("37", (1, 1), RuntimeError),
    ("37", (37, 1), RuntimeError),
    ("37", (37, 37), ValueError),
])
def test_capture_verifies_its_launching_parent_before_reading_spec(tmp_path, monkeypatch, owner, parents, expected):
    from unittest.mock import Mock
    from local_platform.generation import capture_worker

    if owner is None:
        monkeypatch.delenv("SIM_PLATFORM_CAPTURE_PARENT_PID", raising=False)
    else:
        monkeypatch.setenv("SIM_PLATFORM_CAPTURE_PARENT_PID", owner)
    kernel = Mock()
    kernel.prctl.return_value = 0
    monkeypatch.setattr(capture_worker.ctypes, "CDLL", lambda name: kernel)
    monkeypatch.setattr(capture_worker.os, "getppid", Mock(side_effect=parents))
    monkeypatch.setattr(sys, "argv", ["capture_worker", "--spec", str(tmp_path / "absent.json"),
                                      "--output-dir", str(tmp_path)])
    message = "Missing or oversized JSON artifact" if expected is ValueError else "bind capture worker lifetime"
    with pytest.raises(expected, match=message):
        capture_worker.main()
    if expected is ValueError or parents[0] != parents[1]:
        kernel.prctl.assert_called_once_with(1, capture_worker.signal.SIGTERM, 0, 0, 0)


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


class FaultEngine(FakeEngine):
    failure_site = None
    trace_path = None

    def step(self, q):
        super().step(q)
        Path(self.trace_path).write_text(str(self.steps))
        if self.failure_site == 'step':
            raise ValueError('injected native step failure after physics')

    def state(self):
        if self.steps and self.failure_site == 'state':
            raise ValueError('injected state failure after physics')
        value = super().state()
        if self.steps and self.failure_site == 'reply':
            value['joint_position_rad'][0] = np.nan
        return value

    def image(self):
        if self.steps and self.failure_site == 'render':
            raise KeyError('injected render failure after physics')
        return super().image()


class RetryKin(FakeKin):
    def solve(self, target, q, **kwargs):
        if 'iterations' not in kwargs and not getattr(self, 'rejected', False):
            self.rejected = True
            raise ValueError('injected pre-physics IK rejection')
        return super().solve(target, q, **kwargs)


def recipe():
    return {"id": "portable-mujoco-test", "capture_backend": "portable", "resource_mode": "cpu_shared", "method": "HUMAN_TELEOPERATION",
            "task_id": TASK_ID, "backend_id": "mujoco", "robot_id": ROBOT_ID,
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
def setup(tmp_path, monkeypatch, request, execution_capacity):
    class FakeManager:
        directory = tmp_path / "data"
        compute_lock = execution_capacity
        terminate = staticmethod(Manager.terminate)
    recipes = [recipe()]
    manager = FakeManager()
    generation = GenerationService(manager, lambda: {"items": copy.deepcopy(recipes)})
    service = CaptureService(manager, generation, catalog=lambda: {"items": copy.deepcopy(recipes)})
    # The transport/process tests replace only native simulation with a clearly
    # marked fake. Production worker, command parser, lifecycle and writer run.
    worker = tmp_path / "fake_capture.py"
    fault = getattr(request, 'param', None)
    trace = tmp_path / 'physical-steps.txt'
    injection = ''
    if fault:
        injection = (inspect.getsource(FaultEngine) + '\n' + inspect.getsource(RetryKin) + '\n'
                     + f'FaultEngine.failure_site = {fault!r}\nFaultEngine.trace_path = {str(trace)!r}\n'
                     + 'e.MujocoEngine = FaultEngine\n')
        if fault == 'pre_ik':
            injection += 'c.Kinematics = RetryKin\n'
        if fault == 'preview':
            injection += ("original_view = c.CaptureSession.view\n"
                          "def injected_view(self):\n"
                          " if self.engine.steps: raise ValueError('injected preview failure after physics')\n"
                          " return original_view(self)\n"
                          "c.CaptureSession.view = injected_view\n")
        if fault in {'finish_reply', 'finish_timeout'}:
            pause = " __import__('time').sleep(30)\n" if fault == 'finish_timeout' else ""
            injection += ("original_finish = c.CaptureSession.finish\n"
                          "def injected_finish(self, directory):\n"
                          " result = original_finish(self, directory)\n"
                          " assert result['episode_path']\n"
                          " Path(directory).parent.joinpath('finish-written.txt').write_text(result['episode_path'])\n"
                          + pause +
                          " result['injected_nonfinite_response'] = float('nan')\n"
                          " return result\n"
                          "c.CaptureSession.finish = injected_finish\n")
    worker.write_text("import numpy as np\nfrom pathlib import Path\n" + inspect.getsource(FakeKin) + "\n" + inspect.getsource(FakeEngine) + "\n"
                      "import local_platform.generation.capture_portable as c\n"
                      "from local_platform.generation.capture_worker import main\n"
                      "import local_platform.portable.engines as e\n"
                      "c.Kinematics = FakeKin\ne.MujocoEngine = FakeEngine\n" + injection + "main()\n")
    def spawn(directory, recipe):
        environment = os.environ.copy()
        environment["PYTHONPATH"] = str(Path(__file__).resolve().parents[2]) + os.pathsep + environment.get("PYTHONPATH", "")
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
    assert not service.manager.compute_lock.snapshot()["active_count"]
    recipes[0]["available"] = True
    with service.manager.compute_lock.claim("test", "capture-blocker", timeout=0):
        assert client.post("/api/capture-sessions", json={"recipe_id": recipe()["id"]}).status_code == 409
    assert client.post("/api/capture-sessions", json={"recipe_id": "other"}).status_code == 422


def test_shutdown_while_selecting_recipe_creates_no_session_or_lease(setup, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event
    service, _, client, recipes = setup
    entered, release = Event(), Event()

    def selected(_identifier):
        entered.set()
        assert release.wait(5)
        return {"items": recipes}

    monkeypatch.setattr(service, "recipe_catalog", selected)
    with ThreadPoolExecutor(2) as pool:
        request = pool.submit(client.post, "/api/capture-sessions", json={"recipe_id": recipes[0]["id"]})
        try:
            assert entered.wait(3)
            pool.submit(service.close).result(timeout=2)
        finally:
            release.set()
        assert request.result(timeout=3).status_code == 409
    assert not service.sessions and not service.manager.compute_lock.snapshot()["active_count"]


def test_process_capture_publishes_independent_native_teleoperation_dataset(setup):
    service, generation, client, _ = setup
    capture, headers = create(client)
    route = "/api/capture-sessions/" + capture["id"]
    assert client.get(route).status_code == 403
    assert service.manager.compute_lock.snapshot()["active_count"]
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
    assert not service.manager.compute_lock.snapshot()["active_count"]
    assert not (service.root / capture["id"] / "output").exists()


@pytest.mark.parametrize('setup', ['step', 'state', 'render', 'preview', 'reply'], indirect=True)
def test_post_physics_failure_terminates_worker_and_never_reuses_sequence(setup, tmp_path):
    service, generation, client, _ = setup
    capture, headers = create(client)
    route = '/api/capture-sessions/' + capture['id']
    assert client.post(route + '/input', headers=headers, json=packet()).status_code == 409
    record = service.sessions[capture['id']]
    assert record['summary']['status'] == 'failed'
    assert record['process'].poll() is not None
    assert not service.manager.compute_lock.snapshot()["active_count"]
    assert client.post(route + '/input', headers=headers, json=packet()).status_code == 409
    assert client.post(route + '/finish', headers=headers).status_code == 409
    assert (tmp_path / 'physical-steps.txt').read_text() == '12'
    assert generation.list_datasets()['items'] == []


@pytest.mark.parametrize('setup', ['pre_ik'], indirect=True)
def test_pre_physics_ik_error_keeps_sequence_retryable(setup, tmp_path):
    service, _, client, _ = setup
    capture, headers = create(client)
    route = '/api/capture-sessions/' + capture['id']
    assert client.post(route + '/input', headers=headers, json=packet()).status_code == 422
    assert not (tmp_path / 'physical-steps.txt').exists()
    assert service.sessions[capture['id']]['summary']['status'] == 'running'
    assert client.post(route + '/input', headers=headers, json=packet()).json()['steps'] == 1
    assert client.post(route + '/input', headers=headers, json=packet()).json()['steps'] == 1
    assert (tmp_path / 'physical-steps.txt').read_text() == '12'
    assert client.post(route + '/cancel', headers=headers).json()['status'] == 'cancelled'


@pytest.mark.parametrize('setup', ['finish_reply', 'finish_timeout'], indirect=True)
def test_finish_response_failure_is_terminal_and_preserves_written_episode(setup, tmp_path, monkeypatch, request):
    service, generation, client, _ = setup
    timeout_failure = request.node.callspec.params['setup'] == 'finish_timeout'
    receive = service._receive
    monkeypatch.setattr(service, '_receive', lambda record, timeout=10, *, preserve_output=False:
                        receive(record, .5 if preserve_output else timeout, preserve_output=preserve_output))
    capture, headers = create(client)
    route = '/api/capture-sessions/' + capture['id']
    assert client.post(route + '/input', headers=headers, json=packet()).status_code == 200
    response = client.post(route + '/finish', headers=headers)
    assert response.status_code == (504 if timeout_failure else 409)
    record = service.sessions[capture['id']]
    assert record['summary']['status'] == 'failed'
    if timeout_failure:
        assert record['summary']['reason'] == 'native_worker_timeout'
    else:
        assert 'JSON' in record['summary']['reason']
    assert record['process'].poll() is not None
    assert not service.manager.compute_lock.snapshot()["active_count"]
    assert client.post(route + '/input', headers=headers, json=packet()).status_code == 409
    assert client.post(route + '/finish', headers=headers).status_code == 409
    assert (tmp_path / 'physical-steps.txt').read_text() == '12'
    written_path = (record['directory'] / 'finish-written.txt').read_text()
    metadata, arrays = read_episode(record['summary']['recovery_directory'], written_path)
    assert metadata['quality']['accepted'] and metadata['T'] == 1
    assert arrays['obs__rgb_overview'].shape[0] == 2
    assert generation.list_datasets()['items'] == []


def test_cancel_is_idempotent_and_lease_expiry_releases_compute(setup):
    service, _, client, _ = setup
    capture, headers = create(client)
    route = "/api/capture-sessions/" + capture["id"]
    assert client.post(route + "/cancel", headers=headers).json()["status"] == "cancelled"
    assert client.post(route + "/cancel", headers=headers).json()["status"] == "cancelled"
    assert not service.manager.compute_lock.snapshot()["active_count"]
    capture, headers = create(client)
    with service.lock:
        record = service.sessions[capture["id"]]
        record["last_contact"] -= 9
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        # Capacity is released before the terminal summary has been persisted.
        with service.lock:
            if record["summary"]["status"] == "expired":
                break
        time.sleep(.05)
    with service.lock:
        assert record["summary"]["status"] == "expired"
        assert record["process"].poll() is not None
        assert not service.manager.compute_lock.snapshot()["active_count"]


def test_recipe_changes_before_publication_fail_closed(setup):
    service, generation, client, recipes = setup
    capture, headers = create(client)
    route = "/api/capture-sessions/" + capture["id"]
    client.post(route + "/input", headers=headers, json=packet())
    recipes[0]["identity_sha256"] = "changed"
    assert client.post(route + "/finish", headers=headers).status_code == 409
    assert client.get(route, headers=headers).json()["status"] == "failed"
    assert generation.list_datasets()["items"] == []
    assert not service.manager.compute_lock.snapshot()["active_count"]
    failed = client.get(route, headers=headers).json()
    assert failed["recovery_directory"].endswith("/output")
    metadata, _ = read_episode(failed["recovery_directory"], "episodes/capture-episode.json")
    assert metadata["quality"]["accepted"] and failed["quality"] == metadata["quality"]
    recovered = CaptureService(service.manager, generation)
    restored = recovered.get(capture["id"], capture["token"])
    assert restored["recovery_directory"] == failed["recovery_directory"]
    assert restored["quality"] == failed["quality"]
    assert (service.root / capture["id"] / "output/episodes/capture-episode.json").is_file()


def test_recovery_quality_requires_a_matching_on_disk_candidate(setup, monkeypatch):
    service, generation, client, recipes = setup
    capture, headers = create(client)
    route = "/api/capture-sessions/" + capture["id"]
    assert client.post(route + "/input", headers=headers, json=packet()).status_code == 200
    receive = service._receive

    def discrepant_receipt(record, timeout=10, *, preserve_output=False):
        result = receive(record, timeout, preserve_output=preserve_output)
        if preserve_output:
            result["quality"] = dict(result["quality"], steps=123456)
        return result

    monkeypatch.setattr(service, "_receive", discrepant_receipt)
    recipes[0]["identity_sha256"] = "changed"
    assert client.post(route + "/finish", headers=headers).status_code == 409
    failed = client.get(route, headers=headers).json()
    metadata, _ = read_episode(failed["recovery_directory"], "episodes/capture-episode.json")
    assert metadata["quality"].get("steps") != 123456
    assert failed["status"] == "failed" and not failed.get("quality")
    assert failed["recovery_quality_status"] == "unverified"
    assert not generation.list_datasets()["items"]
    assert not service.manager.compute_lock.snapshot()["active_count"]


def test_restart_marks_unfinished_capture_and_removes_only_unpublished_outputs(setup):
    service, generation, client, _ = setup
    capture, headers = create(client)
    record = service.sessions[capture["id"]]
    service.close()
    summary = record["summary"]
    summary["status"] = "running"
    from local_platform.data_assets.dataset import atomic_json
    atomic_json(record["directory"] / "session.json", summary)
    output = record["directory"] / "output"
    output.mkdir()
    (output / "partial.npz").write_bytes(b"partial")
    recovered = CaptureService(service.manager, generation)
    recovered.start()
    try:
        assert recovered.get(capture["id"], capture["token"])["status"] == "interrupted"
        assert not output.exists()
    finally:
        recovered.close()
