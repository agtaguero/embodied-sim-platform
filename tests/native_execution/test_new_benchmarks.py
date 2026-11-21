"""Native adapter contracts; fake simulators here are never runtime fallbacks."""
import importlib.util
import json
from pathlib import Path
import sys
import types

import numpy as np
import pytest

from local_platform.runners import robocasa, robotwin, simpler

ROOT = Path(__file__).resolve().parents[2]


def spec(benchmark, task, **changes):
    value = {"benchmark": benchmark, "task": task, "backend": "mujoco" if benchmark == "robocasa" else "sapien",
             "policy": "zero", "episodes": 1, "max_steps": 2, "seed": 7}
    value.update(changes)
    return value


@pytest.mark.native
@pytest.mark.parametrize("benchmark,count", [("robocasa", 365), ("robotwin", 50), ("simpler", 72)])
def test_frozen_catalog_matches_complete_pinned_source(benchmark, count):
    source = ROOT / ".runtimes/sources" / f"{benchmark}-source"
    if not source.exists():
        pytest.skip("Optional official source checkout unavailable")
    generator = ROOT / "config/runtime-specs" / benchmark / "generate_catalog.py"
    module_spec = importlib.util.spec_from_file_location(f"generate_{benchmark}", generator)
    module = importlib.util.module_from_spec(module_spec)
    module_spec.loader.exec_module(module)
    frozen = robocasa.catalog(benchmark)
    assert frozen == module.generate(source)
    assert len(frozen["tasks"]) == count
    assert len({t["id"] for t in frozen["tasks"]}) == count
    assert all(isinstance(t["max_episode_steps"], int) and t["max_episode_steps"] > 0 for t in frozen["tasks"])


def test_robocasa_missing_official_protocols_are_explicit():
    tasks = robocasa.catalog("robocasa")["tasks"]
    assert sum(t["suite"] == "atomic" for t in tasks) == 65
    assert sum(t["suite"] == "composite" for t in tasks) == 300
    missing = [t for t in tasks if not t["protocol_available"]]
    assert len(missing) == 48
    assert all(t["dataset_splits"] == [] and "smoke only" in t["horizon_source"] for t in missing)


def test_simpler_aliases_preserve_variant_arguments_and_do_not_claim_distinct_tasks():
    catalog = robocasa.catalog("simpler")
    tasks = {t["id"]: t for t in catalog["tasks"]}
    assert tasks["google_robot_pick_horizontal_coke_can"]["env_kwargs"] == {"lr_switch": True}
    assert tasks["google_robot_pick_vertical_coke_can"]["env_kwargs"] == {"laid_vertically": True}
    assert tasks["google_robot_place_apple_in_closed_top_drawer"]["env_kwargs"] == {"model_ids": "baked_apple_v2"}
    assert sum(t["prepackaged_config"] for t in tasks.values()) == 25
    assert "Not a count of independent" in catalog["counting_note"]


@pytest.mark.parametrize("module,benchmark", [(robocasa, "robocasa"), (robotwin, "robotwin"), (simpler, "simpler")])
@pytest.mark.parametrize("policy", ["pi05", "groot17", "scripted"])
def test_environment_checks_reject_learned_policy_claims_before_import(module, benchmark, policy, monkeypatch):
    monkeypatch.setattr(module, "source_identity", lambda *a: pytest.fail("Must reject before source/native import"))
    task = robocasa.catalog(benchmark)["tasks"][0]["id"]
    with pytest.raises(ValueError, match="environment checks"):
        module.run(spec(benchmark, task, policy=policy), lambda *a, **k: None, lambda *a: None)


@pytest.mark.parametrize("module", [robocasa, robotwin, simpler])
def test_missing_source_is_a_diagnostic_not_mock_success(module, tmp_path):
    result = module.runtime_status(sys.executable, str(tmp_path / "missing"))
    assert result["reason"]
    assert result["tasks"] == {}


def test_source_mismatch_blocks_before_assets(monkeypatch, tmp_path):
    monkeypatch.setattr(robocasa.subprocess, "check_output", lambda *a, **k: "a" * 40 + "\n")
    with pytest.raises(RuntimeError, match="revision mismatch"):
        robocasa.verified_source("robocasa", tmp_path)


@pytest.mark.parametrize("capture", [False, True])
def test_simpler_runs_native_api_and_cleans_up_on_failure(monkeypatch, capture):
    monkeypatch.setattr("local_platform.native.allocated_resources.configure_worker", lambda renderer: None)
    class Space:
        shape = (7,)
        dtype = np.float32
        def seed(self, seed): self.seed_value = seed
        def sample(self): return np.ones(7, dtype=self.dtype)
    class Env:
        control_freq = 10
        action_space = Space()
        agent = types.SimpleNamespace(robot=types.SimpleNamespace(get_qpos=lambda: np.array([1., 2.])))
        def __init__(self): self.unwrapped = self; self.closed = False; self.n = 0
        def reset(self, seed, options): self.seed = seed; return {}, {"success": False}
        def step(self, action):
            assert action.shape == (7,)
            self.n += 1
            return {}, 0.0, False, False, {"success": self.n == 2}
        def close(self): self.closed = True
    env = Env()
    made = []
    frames = []
    def official_image(native, observation, camera_name=None):
        assert native is env and camera_name is None
        return np.ones((16, 16, 3), dtype=np.uint8)
    monkeypatch.setitem(sys.modules, "simpler_env.utils.env.observation_utils",
                        types.SimpleNamespace(get_image_from_maniskill2_obs_dict=official_image))
    media = types.SimpleNamespace(enabled=True, should_capture=lambda t: True,
        start_episode=lambda n: None, end_episode=lambda: None,
        capture=lambda frame, **kwargs: frames.append(frame)) if capture else None
    monkeypatch.setitem(sys.modules, "gymnasium", types.SimpleNamespace(make=lambda task, **kwargs: (made.append((task, kwargs)) or env)))
    monkeypatch.setattr(simpler, "source_identity", lambda *a: {"source_path": "/fixture"})
    monkeypatch.setattr(simpler, "_activate", lambda *a: None)
    records, events = [], []
    episodes, _, _, details = simpler.run(spec("simpler", "google_robot_pick_vertical_coke_can"),
        lambda event, **data: events.append((event, data)), lambda *args: records.append(args), media=media)
    assert env.closed and env.seed == 7
    assert made[0][1]["laid_vertically"] is True
    assert episodes[0]["success"] is True and episodes[0]["truncated"] is True
    assert episodes[0]["steps"] == 2 and details["eligible_for_comparison"] is False
    assert len(records) == 3
    assert len(frames) == (3 if capture else 0)
    env.closed = False
    def fail(action): raise RuntimeError("native physics failed")
    env.step = fail
    with pytest.raises(RuntimeError, match="native physics failed"):
        simpler.run(spec("simpler", "google_robot_pick_vertical_coke_can"), lambda *a, **k: None, lambda *a: None)
    assert env.closed


@pytest.mark.parametrize("missing_reset_return", [False, True])
def test_robocasa_native_success_and_reward_are_not_inferred(monkeypatch, missing_reset_return):
    monkeypatch.setattr("local_platform.native.allocated_resources.configure_worker", lambda renderer: None)
    class Env:
        control_freq = 20
        action_spec = (np.full(12, -1.), np.ones(12))
        def __init__(self):
            self.closed = False; self.n = 0; self.observation_reads = 0; self.forwarded = False
            self.sim = types.SimpleNamespace(data=types.SimpleNamespace(qpos=np.zeros(12)), forward=self.forward)
        def forward(self): self.forwarded = True
        def reset(self): return None if missing_reset_return else {"robot0_proprio-state": np.zeros(12)}
        def _get_observations(self, force_update):
            assert force_update and self.forwarded
            self.observation_reads += 1
            return {"robot0_proprio-state": np.zeros(12)}
        def step(self, action):
            self.n += 1
            return {"robot0_proprio-state": np.zeros(12)}, 5., False, {}
        def _check_success(self): return False
        def close(self): self.closed = True
    env = Env()
    monkeypatch.setattr(robocasa, "source_identity", lambda *a: {"source_path": "/fixture"})
    monkeypatch.setattr(robocasa, "_activate", lambda *a: None)
    monkeypatch.setitem(sys.modules, "robocasa.utils.env_utils", types.SimpleNamespace(create_env=lambda *a, **k: env))
    episodes, _, _, details = robocasa.run(spec("robocasa", "OpenDrawer"), lambda *a, **k: None, lambda *a: None)
    assert env.closed and episodes[0]["reward"] == 10
    assert episodes[0]["success"] is False
    assert env.observation_reads == int(missing_reset_return)
    assert details["eligible_for_comparison"] is False


def test_counting_scene_uses_actual_physics_steps():
    scene = types.SimpleNamespace(step=lambda: "native", get_timestep=lambda: .004)
    wrapper = robotwin._CountingScene(scene)
    assert wrapper.step() == "native"
    wrapper.step()
    assert wrapper.steps * wrapper.get_timestep() == .008


def test_robotwin_fails_invalid_configuration_before_native_instantiation(tmp_path):
    with pytest.raises(ValueError, match="robotwin_task_config"):
        robotwin._configuration(tmp_path, {"robotwin_task_config": "../outside"})


def test_robotwin_native_actions_count_physics_and_restore_working_directory(monkeypatch, tmp_path):
    monkeypatch.setattr("local_platform.native.allocated_resources.configure_worker", lambda renderer: None)
    class Env:
        robot = types.SimpleNamespace(left_arm_joints=[1], right_arm_joints=[1])
        eval_success = False
        def __init__(self):
            self.scene = types.SimpleNamespace(step=lambda: None, get_timestep=lambda: .004)
            self.closed = False
        def setup_demo(self, **args): self.args = args
        def get_obs(self): return {"joint_action": {"vector": np.zeros(4)}}
        def _arm_joint_bounds(self, joints): return np.array([[-2, 2]])
        def take_action(self, action, action_type):
            assert action_type == "qpos" and np.array_equal(action, np.zeros(4))
            for _ in range(3): self.scene.step()
        def check_success(self): return False
        def close_env(self, **kwargs): self.closed = True
    env = Env()
    original_cwd = Path.cwd()
    monkeypatch.setattr(robotwin, "source_identity", lambda *a: {"source_path": str(tmp_path)})
    monkeypatch.setattr(robotwin, "asset_reason", lambda *a: "")
    monkeypatch.setattr(robotwin, "_activate", lambda *a: None)
    monkeypatch.setattr(robotwin, "_configuration", lambda *a: ({}, "aloha-agilex"))
    monkeypatch.setitem(sys.modules, "envs.adjust_bottle", types.SimpleNamespace(adjust_bottle=lambda: env))
    episodes, _, _, details = robotwin.run(spec("robotwin", "adjust_bottle"), lambda *a, **k: None, lambda *a: None)
    assert env.closed and Path.cwd() == original_cwd
    assert episodes[0]["physics_steps"] == 6
    assert episodes[0]["success"] is False and episodes[0]["reward_available"] is False
    assert details["eligible_for_comparison"] is False
    assert env.args["seed"] == 7
    env.closed = False
    env._arm_joint_bounds = lambda joints: np.array([[-3.0718, -0.0698]])
    monkeypatch.setattr(robotwin, "_configuration", lambda *a: ({}, "franka-panda"))
    with pytest.raises(ValueError, match="Literal zero qpos is outside"):
        robotwin.run(spec("robotwin", "adjust_bottle"), lambda *a, **k: None, lambda *a: None)
    assert env.closed and Path.cwd() == original_cwd
    env._arm_joint_bounds = lambda joints: np.array([[-2, 2]])
    env.take_action = lambda *a, **k: None
    with pytest.raises(RuntimeError, match="no physical simulation steps"):
        robotwin.run(spec("robotwin", "adjust_bottle"), lambda *a, **k: None, lambda *a: None)
    assert env.closed and Path.cwd() == original_cwd


def test_gpu_failure_is_reported_even_with_source_assets(monkeypatch):
    monkeypatch.setattr(simpler, "source_identity", lambda *a: {"source_path": "/fixture"})
    monkeypatch.setattr(simpler, "_activate", lambda *a: pytest.fail("GPU must be checked before importing native runtime"))
    def unavailable(): raise RuntimeError("NVIDIA GPU inaccessible")
    monkeypatch.setattr(simpler, "require_nvidia_gpu", unavailable)
    status = simpler.runtime_status(sys.executable)
    assert "NVIDIA GPU inaccessible" in status["reason"] and not status["tasks"]


def test_robotwin_clean_geometry_and_randomized_assets_are_gated_separately(tmp_path):
    tasks = {t["id"]: t for t in robocasa.catalog("robotwin")["tasks"]}
    assert sum(not t["requires_object_assets"] for t in tasks.values()) == 5
    assert robotwin.asset_reason(tmp_path, tasks["blocks_ranking_rgb"], "clean") == ""
    assert "objects" in robotwin.asset_reason(tmp_path, tasks["blocks_ranking_rgb"], "randomized")
    assert "objects" in robotwin.asset_reason(tmp_path, tasks["adjust_bottle"], "clean")
    assets = tmp_path / "assets"
    (assets / "objects").mkdir(parents=True)
    (assets / "objects.zip.revision").write_text("3dc3b798668feb99ac61cc9086d84cbcc3d79186\n")
    assert robotwin.asset_reason(tmp_path, tasks["adjust_bottle"], "clean") == ""
    assert "background_texture" in robotwin.asset_reason(tmp_path, tasks["adjust_bottle"], "randomized")


def test_robotwin_one_urdf_is_not_a_complete_embodiment_install(monkeypatch, tmp_path):
    root = tmp_path / "assets/embodiments"
    root.mkdir(parents=True)
    (root / "incomplete.urdf").write_text("x" * 1024)
    monkeypatch.setattr(robotwin, "verified_source", lambda *a: {"source_path": str(tmp_path)})
    with pytest.raises(RuntimeError, match="complete SHA256-verified"):
        robotwin.source_identity(tmp_path)
    (tmp_path / "assets/embodiments.zip.revision").write_text("3dc3b798668feb99ac61cc9086d84cbcc3d79186\n")
    with pytest.raises(RuntimeError, match="Missing default RoboTwin embodiment configuration"):
        robotwin.source_identity(tmp_path)


def test_robotwin_native_import_restores_cwd_on_failure(monkeypatch, tmp_path):
    original = Path.cwd()
    def import_failure(name):
        assert Path.cwd() == tmp_path
        raise RuntimeError("Native import failure")
    monkeypatch.setattr(robotwin.importlib, "import_module", import_failure)
    with pytest.raises(RuntimeError, match="Native import failure"):
        robotwin._native_class(tmp_path, "blocks_ranking_rgb")
    assert Path.cwd() == original


def test_simpler_protocols_preserve_official_matrix_and_binding():
    data = json.loads((ROOT / "config/runtime-specs/simpler/protocol-presets.json").read_text())
    assert len(data["source"]["script_sha256"]) == 21
    assert len(data["presets"]) == 437
    tasks = {t["id"]: t for t in robocasa.catalog("simpler")["tasks"]}
    for preset in data["presets"]:
        assert simpler.protocol_preset(preset["id"], tasks[preset["task_id"]]) == preset
        assert preset["source_scripts"] and preset["reset_grid"]
    first = data["presets"][0]
    with pytest.raises(ValueError, match="different native task"):
        simpler.protocol_preset(first["id"], tasks["google_robot_pick_coke_can"])
    with pytest.raises(ValueError, match="Unknown"):
        simpler.protocol_preset("arbitrary_kwargs", tasks[first["task_id"]])


def test_robotwin_archive_lock_serializes_verification_and_install(monkeypatch, tmp_path):
    import hashlib
    from concurrent.futures import ThreadPoolExecutor
    from zipfile import ZipFile
    path = ROOT / "config/runtime-specs/robotwin/download_assets.py"
    definition = importlib.util.spec_from_file_location("robotwin_asset_installer_test", path)
    module = importlib.util.module_from_spec(definition)
    definition.loader.exec_module(module)
    archive = tmp_path / "objects.zip"
    monkeypatch.setenv("SIM_PLATFORM_ROBOTWIN_ARCHIVE_DIR", str(tmp_path / "retained"))
    with ZipFile(archive, "w") as output:
        output.writestr("objects/example.json", '{"native_asset": true}')
    monkeypatch.setattr(module, "ARCHIVES", {"objects.zip": (archive.stat().st_size, hashlib.sha256(archive.read_bytes()).hexdigest())})
    calls = []
    original = module.download_archive
    def observed_download(*args):
        calls.append(args)
        assert not (args[0] / "objects.zip.revision").exists()
        return original(*args)
    monkeypatch.setattr(module, "download_archive", observed_download)
    with ThreadPoolExecutor(max_workers=2) as executor:
        first = executor.submit(module.install_archive, tmp_path, "objects.zip")
        second = executor.submit(module.install_archive, tmp_path, "objects.zip")
        first.result(); second.result()
    assert len(calls) == 1
    assert json.loads((tmp_path / "objects/example.json").read_text()) == {"native_asset": True}
    assert (tmp_path / "objects.zip.revision").read_text().strip() == module.REVISION
    assert hashlib.sha256(archive.read_bytes()).hexdigest() == module.ARCHIVES["objects.zip"][1]
    retained = tmp_path / "retained"
    retained.mkdir()
    archive.rename(retained / archive.name)
    other = tmp_path / "second installation"
    other.mkdir()
    module.install_archive(other, "objects.zip")
    assert (other / "objects/example.json").read_bytes() == (tmp_path / "objects/example.json").read_bytes()
    (retained / archive.name).write_bytes(b"wrong")
    with pytest.raises(ValueError, match="differs from the release"):
        original(other, archive.name)


def test_robotwin_reads_catalog_members_from_an_offline_objects_archive(tmp_path, monkeypatch):
    import hashlib
    from zipfile import ZipFile
    spec = importlib.util.spec_from_file_location("robotwin_metadata", ROOT / "config/runtime-specs/robotwin/download_metadata.py")
    metadata = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(metadata)
    original = tmp_path / "objects.zip"
    with ZipFile(original, "w") as archive:
        archive.writestr("objects/same.json", b"[]")
    monkeypatch.setattr(metadata, "FILES", {"objects/same.json": hashlib.sha256(b"[]").hexdigest()})
    monkeypatch.setattr(metadata.RemoteArchive, "size", original.stat().st_size)
    monkeypatch.setattr(metadata.RemoteArchive, "__init__", lambda self: pytest.fail("unexpected network access"))
    destination = tmp_path / "new installation"
    metadata.download(destination, original)
    assert (destination / "objects/same.json").read_bytes() == b"[]"


def test_robotwin_pending_acceptance_requires_exact_extracted_asset_markers(tmp_path):
    path = ROOT / "config/runtime-specs/robotwin/finish_install.py"
    definition = importlib.util.spec_from_file_location("robotwin_acceptance_wait_test", path)
    module = importlib.util.module_from_spec(definition)
    definition.loader.exec_module(module)
    assert not module.completed_assets(tmp_path, ["objects"])
    assets = tmp_path / "assets"
    assets.mkdir()
    (assets / "objects.zip.revision").write_text(module.REVISION)
    assert not module.completed_assets(tmp_path, ["objects"])
    (assets / "objects").mkdir()
    assert module.completed_assets(tmp_path, ["objects"])
    (assets / "objects.zip.revision").write_text("wrong revision")
    assert not module.completed_assets(tmp_path, ["objects"])


def _robotwin_downloader_module():
    path = ROOT / "config/runtime-specs/robotwin/download_assets.py"
    definition = importlib.util.spec_from_file_location("robotwin_download_reconnect_test", path)
    module = importlib.util.module_from_spec(definition)
    definition.loader.exec_module(module)
    return module


def test_robotwin_stalled_download_stops_gracefully_and_redacts_diagnostics(monkeypatch, tmp_path, capsys):
    import io
    module = _robotwin_downloader_module()
    class Process:
        returncode = None
        stdout = io.StringIO("HTTP 403 URI=https://cdn.example/file?X-Amz-Signature=secret\nAuthorization: private\n")
        signals = []
        def __enter__(self): return self
        def __exit__(self, *a): pass
        def poll(self): return self.returncode
        def send_signal(self, value): self.signals.append(value); self.returncode = 7
        def wait(self, timeout): return self.returncode
    process = Process()
    clock = [0]
    monkeypatch.setattr(module, "time", types.SimpleNamespace(monotonic=lambda: clock[0], sleep=lambda n: clock.__setitem__(0, clock[0] + n)))
    monkeypatch.setattr(module, "STALL_TIMEOUT_SECONDS", 3)
    monkeypatch.setattr(module.subprocess, "Popen", lambda *a, **k: process)
    archive = tmp_path / "objects.zip"
    archive.write_bytes(b"original partial")
    control = tmp_path / "objects.zip.aria2"
    control.write_bytes(b"original resume state")
    code, stalled = module._download_attempt([], archive, "objects.zip", 100)
    assert code == 7 and stalled and process.signals == [module.signal.SIGINT]
    assert archive.read_bytes() == b"original partial" and control.read_bytes() == b"original resume state"
    logs = capsys.readouterr().out
    assert "HTTP 403" in logs and "<redacted-url>" in logs
    assert "secret" not in logs and "private" not in logs and "https://" not in logs


@pytest.mark.parametrize("outcome", ["success", "exhausted", "bad_checksum"])
def test_robotwin_reconnect_is_bounded_preserves_resume_and_verifies_hash(monkeypatch, tmp_path, outcome):
    import hashlib
    module = _robotwin_downloader_module()
    monkeypatch.setenv("SIM_PLATFORM_ROBOTWIN_ARCHIVE_DIR", str(tmp_path / "retained"))
    payload = b"complete official archive"
    monkeypatch.setattr(module, "ARCHIVES", {"objects.zip": (len(payload), hashlib.sha256(payload).hexdigest())})
    monkeypatch.setattr(module.shutil, "which", lambda name: "/usr/bin/aria2c")
    monkeypatch.setattr(module, "MAX_DOWNLOAD_ATTEMPTS", 2)
    monkeypatch.setattr(module, "time", types.SimpleNamespace(sleep=lambda n: None))
    archive = tmp_path / "objects.zip"
    archive.write_bytes(b"partial")
    control = tmp_path / "objects.zip.aria2"
    control.write_bytes(b"resume")
    calls = []
    def attempt(command, path, name, size):
        calls.append(command)
        assert control.read_bytes() == b"resume"
        assert "--lowest-speed-limit=16K" in command and "--continue=true" in command
        if len(calls) == 1 or outcome == "exhausted":
            assert path.read_bytes() == b"partial"
            return 7, True
        path.write_bytes(payload if outcome == "success" else b"x" * len(payload))
        return 0, False
    monkeypatch.setattr(module, "_download_attempt", attempt)
    if outcome == "success":
        assert module.download_archive(tmp_path, "objects.zip") == archive
    elif outcome == "exhausted":
        with pytest.raises(RuntimeError, match="exhausted 2"):
            module.download_archive(tmp_path, "objects.zip")
        assert archive.read_bytes() == b"partial"
    else:
        with pytest.raises(ValueError, match="official size/SHA256"):
            module.download_archive(tmp_path, "objects.zip")
    assert len(calls) == 2 and control.read_bytes() == b"resume"


@pytest.mark.parametrize('module', [robocasa, robotwin, simpler])
def test_runtime_inventory_never_creates_an_unleased_renderer(module, monkeypatch, tmp_path):
    def forbidden(*args, **kwargs):
        raise AssertionError('Status inventory must not initialize GPU rendering')

    native = types.SimpleNamespace(ALL_KITCHEN_ENVIRONMENTS=['fixture'])
    monkeypatch.setattr(module, 'source_identity', lambda source: {'source_path': str(tmp_path)})
    monkeypatch.setattr(module, 'require_nvidia_gpu', lambda: ['visible-device'])
    monkeypatch.setattr(module, '_activate', lambda source: native)
    monkeypatch.setattr(module, 'catalog', lambda name: {'tasks': [
        {'id': 'fixture', 'native_id': 'fixture', 'protocol_available': True}]})
    monkeypatch.setitem(sys.modules, 'mujoco', types.SimpleNamespace(GLContext=forbidden))
    monkeypatch.setitem(sys.modules, 'sapien', types.SimpleNamespace(core=types.SimpleNamespace(SapienRenderer=forbidden)))
    monkeypatch.setitem(sys.modules, 'sapien.core', types.SimpleNamespace(SapienRenderer=forbidden))
    monkeypatch.setitem(sys.modules, 'gymnasium', types.SimpleNamespace(registry={'fixture': object()}))
    monkeypatch.setitem(sys.modules, 'torch', types.SimpleNamespace(cuda=types.SimpleNamespace(is_available=lambda: True)))
    if module is robotwin:
        monkeypatch.setattr(module, '_native_class', lambda *args: object)
        monkeypatch.setattr(module, 'asset_reason', lambda *args: '')
    result = module.runtime_status('python', tmp_path)
    assert result['reason'] == '' and result['tasks']['fixture']['available']
    assert result['render_execution_validated'] is False
