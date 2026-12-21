"""Injected engine tests are contract tests, never native or policy acceptance."""
from copy import deepcopy
import json
import os
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace

import numpy as np
import pytest

from local_platform.robocasa_execution import io, native


def observed():
    result = {name: np.arange(size, dtype=np.float32) for name, size in io.STATE_FIELDS}
    result.update({name: np.full((256, 256, 3), index, np.uint8)
                   for index, name in enumerate(io.CAMERAS)})
    result[io.INSTRUCTION] = "Close the blender lid."
    return result


@pytest.fixture
def runtime(monkeypatch, tmp_path):
    objects = tmp_path / "robocasa/models/assets/objects"
    objects.mkdir(parents=True)
    model = objects / "selected.xml"
    model.write_bytes(b"<mujoco/>")
    processed = []

    class Loader:
        def __init__(self, name, mjcf_path):
            xml = Path(mjcf_path)
            assert xml.is_symlink() and xml.resolve() == model
            assert xml.parent != model.parent
            (xml.parent / "temporary.xml").write_bytes(xml.read_bytes())
            processed.append(xml.parent)
            if controls.object_error:
                raise controls.object_error
            self.folder = str(xml.parent)
            self.resolve_asset_dependency()

        def resolve_asset_dependency(self):
            assert Path(self.folder) == objects

    utils = SimpleNamespace(MJCFObject=Loader)
    monkeypatch.setitem(sys.modules, "robocasa.models.objects.objects", SimpleNamespace(MJCFObject=Loader))
    monkeypatch.setitem(sys.modules, "robocasa.utils", SimpleNamespace(env_utils=utils))
    controls = SimpleNamespace(object_error=None, reset_error=None, step_error=None, close_error=None,
                               bad_camera=False, increment=1, reward=0., success=False,
                               wrong_split=False, retain_sim=False)
    events, adapters = [], []
    identity = {"horizon": 2, "profile": io.PROFILE}

    class HybridMobileBase:
        _action_split_indexes = {"right": (0, 6), "right_gripper": (6, 7), "base": (7, 10), "torso": (10, 11)}
        action_limits = (np.full(12, -1), np.ones(12))
        part_controllers = {"right": SimpleNamespace(name="OSC_POSE", input_type="delta", input_ref_frame="base")}

    class PandaOmron:
        pass

    class Env:
        def __init__(self, seed, **kwargs):
            events.append(("construct", seed, kwargs))
            self.unwrapped = self
            self.env = self
            self.rng = np.random.default_rng(seed)
            self.horizon, self.control_freq, self.ignore_done = 2, 20, True
            self.robots = [SimpleNamespace(robot_model=PandaOmron(), composite_controller=HybridMobileBase())]
            self.action_spec = (np.full(12, -1), np.ones(12))
            self.camera_names = [name.removeprefix("video.") for name in io.CAMERAS]
            self.camera_heights = self.camera_widths = [256] * 3
            self.camera_depths = [False] * 3
            self.enable_render = self.use_camera_obs = self.has_offscreen_renderer = True
            self.EXCLUDE_LAYOUTS = self.EXCLUDE_STYLES = []
            self.obj_instance_split = "pretrain" if controls.wrong_split else "target"
            self.layout_and_style_ids = [(i, i) for i in range(1, 11)]
            self.layout_id = self.style_id = 1
            self.viewer = None
            self.sim = SimpleNamespace(data=SimpleNamespace(time=0.),
                                       model=SimpleNamespace(get_xml=lambda: '<mujoco model="fixture"/>'),
                                       get_state=lambda: SimpleNamespace(flatten=lambda: np.array([self.timestep, .125])))
            self.reset()

        def reset(self, seed=None):
            events.append(("reset", seed))
            obj = utils.MJCFObject(name="selected", mjcf_path=str(model))
            assert obj.mjcf_path == str(model) and not processed[-1].exists()
            if seed is not None:
                self.rng = np.random.default_rng(seed)
            self.rng.random()
            np.random.random()
            self.timestep = 0
            self.sim.data.time = .5  # Native ten-control-period settling.
            if controls.reset_error:
                raise controls.reset_error
            raw = observed()
            if controls.bad_camera:
                del raw[io.CAMERAS[0]]
            return raw, {"success": False}

        def step(self, action):
            events.append(("step", deepcopy(action)))
            self.timestep += controls.increment
            self.sim.data.time += .05
            if controls.step_error:
                raise controls.step_error
            return observed(), controls.reward, False, False, {"success": controls.success}

        def get_ep_meta(self):
            return {"layout_id": np.int64(1), "lang": "Close the blender lid.", "pose": np.zeros(3)}

        def close(self):
            events.append(("close",))
            if controls.close_error:
                raise controls.close_error
            if not controls.retain_sim:
                self.sim = None

    monkeypatch.setattr(native, "_POISONED", False)
    monkeypatch.setattr(native, "_ACTIVE", None)
    monkeypatch.setattr(native, "inspect_runtime", lambda *args: (tmp_path, {}, deepcopy(identity)))
    monkeypatch.setattr(native, "_load", lambda *args: SimpleNamespace(make=lambda name, **kwargs: Env(**kwargs)))

    def create(**kwargs):
        result = native.NativeRoboCasa(tmp_path, "CloseBlenderLid", "target", **kwargs)
        adapters.append(result)
        return result

    yield SimpleNamespace(create=create, events=events, controls=controls, identity=identity,
                          utils=utils, original=Loader, processed=processed, model=model)
    controls.close_error = None
    controls.retain_sim = False
    for adapter in adapters:
        adapter.close()


def test_constructor_and_hard_reset_release_private_objects(runtime):
    adapter = runtime.create()
    assert runtime.utils.MJCFObject is runtime.original
    adapter.reset()
    assert len(set(runtime.processed)) == 2
    assert runtime.utils.MJCFObject is runtime.original
    runtime.controls.object_error = RuntimeError("upstream XML failure")
    with pytest.raises(native.NativeBoundaryError, match="upstream XML failure"):
        adapter.reset()
    assert len(runtime.processed) == 3
    assert runtime.utils.MJCFObject is runtime.original
    assert not any(path.parent.exists() for path in runtime.processed)
    assert list(runtime.model.parent.iterdir()) == [runtime.model]
    assert runtime.model.read_bytes() == b"<mujoco/>"


def test_constructor_failure_restores_object_loader_and_requires_exit(runtime):
    runtime.controls.object_error = RuntimeError("object failed during construction")
    with pytest.raises(RuntimeError, match="object failed during construction"):
        runtime.create()
    assert runtime.utils.MJCFObject is runtime.original
    assert not runtime.processed[0].parent.exists()
    with pytest.raises(RuntimeError, match="worker exit"):
        runtime.create()


def test_object_boundary_rejects_different_loader_or_linked_assets(runtime, tmp_path):
    runtime.utils.MJCFObject = object
    with pytest.raises(ValueError, match="constructor"):
        runtime.create()
    assert runtime.utils.MJCFObject is object
    runtime.utils.MJCFObject = runtime.original
    directory = runtime.model.parent
    directory.rename(tmp_path / "other")
    directory.symlink_to(tmp_path / "other", target_is_directory=True)
    with pytest.raises(ValueError, match="registered"):
        runtime.create()
    assert not runtime.events


def test_execution_source_identity_includes_shared_object_loader():
    import hashlib
    from local_platform.generation.robocasa_shared import object_scratch

    path = Path(object_scratch.__file__)
    assert native.platform_source_hashes()["generation/robocasa_shared/object_scratch.py"] == hashlib.sha256(path.read_bytes()).hexdigest()


def test_constructor_reset_is_discarded_and_episode_has_no_extra_warmup(runtime):
    adapter = runtime.create()
    with pytest.raises(RuntimeError, match="Reset"):
        adapter.observation()
    raw, evidence = adapter.reset()
    assert evidence["reset_count"] == 2 and evidence["episode_reset_count"] == 1
    assert evidence["native_timestep"] == evidence["steps"] == 0
    assert evidence["simulation_time"] == .5
    assert [event[0] for event in runtime.events] == ["construct", "reset", "reset"]
    assert evidence["ep_meta"]["layout_id"] == 1
    assert len(evidence["sim_state_sha256"]) == len(evidence["xml_sha256"]) == 64
    json.dumps(evidence, allow_nan=False)
    raw[io.CAMERAS[0]][0, 0, 0] = 99
    assert adapter.observation()[io.CAMERAS[0]][0, 0, 0] == 0
    returned = adapter.identity
    returned["horizon"] = 200
    assert adapter.identity["horizon"] == 2
    result = adapter.step(np.arange(12))
    assert result["steps"] == result["native_timestep"] == 1 and result["action_dim"] == 12
    snapshot = adapter.snapshot()
    assert result["sim_state_sha256"] == snapshot["sim_state_sha256"]
    assert result["rng_sha256"] == snapshot["rng_sha256"]
    assert runtime.events[-1][1]["action.base_motion"].tolist() == [7, 8, 9, 10]
    assert not result["truncated"]
    result = adapter.step(np.zeros(12))
    assert result["truncated"] and result["steps"] == 2
    with pytest.raises(RuntimeError):
        adapter.step(np.zeros(12))
    assert adapter.close()["native_sim_released"]
    assert adapter.close()["closed"]


def test_expected_identity_rejects_before_construction_and_after_qualification(runtime):
    with pytest.raises(ValueError, match="before construction"):
        runtime.create(expected_identity={"horizon": 3})
    assert not runtime.events
    with pytest.raises(ValueError, match="after construction"):
        runtime.create(expected_identity=runtime.identity)
    assert runtime.events[-1] == ("close",)


def test_matching_identity_reconstruction_repeats_initial_evidence(runtime):
    first = runtime.create()
    identity = first.identity
    _, a = first.reset()
    first.close()
    second = runtime.create(expected_identity=identity)
    _, b = second.reset()
    for key in ("xml_sha256", "sim_state_sha256", "rng_sha256", "rng_before_reset"):
        assert a[key] == b[key]


def test_preconstruction_binding_is_explicit_and_still_qualifies_native_contract(runtime):
    with pytest.raises(ValueError, match="explicit"):
        runtime.create(identity_scope="preconstruction")
    with pytest.raises(ValueError, match="exactly"):
        runtime.create(identity_scope="preconstruction", expected_identity={**runtime.identity, "extra": True})
    with runtime.create(identity_scope="preconstruction", expected_identity=runtime.identity) as adapter:
        assert "native_contract" in adapter.identity
        adapter.reset()
    runtime.controls.wrong_split = True
    with pytest.raises(ValueError, match="instance split"):
        runtime.create(identity_scope="preconstruction", expected_identity=runtime.identity)


def test_one_owner_and_process_guard(runtime, monkeypatch):
    adapter = runtime.create()
    with pytest.raises(RuntimeError, match="one native owner"):
        runtime.create()
    with monkeypatch.context() as patch:
        patch.setattr(os, "getpid", lambda: adapter._pid + 1)
        with pytest.raises(RuntimeError, match="another process"):
            adapter.reset()
    with monkeypatch.context() as patch:
        patch.setattr(native.threading, "active_count", lambda: 2)
        with pytest.raises(RuntimeError, match="single-threaded"):
            adapter.reset()


@pytest.mark.parametrize("fault", ["reset_error", "bad_camera"])
def test_reset_fault_poisoned_episode_cannot_be_reused(runtime, fault):
    adapter = runtime.create()
    setattr(runtime.controls, fault, RuntimeError("reset failed") if fault.endswith("error") else True)
    with pytest.raises(native.NativeBoundaryError) as caught:
        adapter.reset()
    assert caught.value.stage == "reset" and caught.value.steps == 0
    with pytest.raises(RuntimeError, match="faulted"):
        adapter.reset()
    adapter.close()


@pytest.mark.parametrize("fault", ["step_error", "increment", "reward"])
def test_step_fault_preserves_native_advance_and_blocks_reuse(runtime, fault):
    adapter = runtime.create()
    adapter.reset()
    setattr(runtime.controls, fault, {"step_error": RuntimeError("post-step failure"), "increment": 2, "reward": np.nan}[fault])
    with pytest.raises(native.NativeBoundaryError) as caught:
        adapter.step(np.zeros(12))
    assert caught.value.stage == "step" and caught.value.native_timestep >= 1
    assert caught.value.steps == (0 if fault == "step_error" else 1)
    with pytest.raises(RuntimeError, match="faulted"):
        adapter.observation()
    adapter.close()


@pytest.mark.parametrize("fault", ["close_error", "retain_sim"])
def test_cleanup_failure_requires_process_exit(runtime, fault):
    adapter = runtime.create()
    setattr(runtime.controls, fault, RuntimeError("close failed") if fault.endswith("error") else True)
    with pytest.raises(native.NativeBoundaryError) as caught:
        adapter.close()
    assert caught.value.cleanup_error
    with pytest.raises(RuntimeError, match="worker exit"):
        runtime.create()
    assert adapter.close()["process_exit_required"]


def test_wrong_native_split_rejected_and_closed(runtime):
    runtime.controls.wrong_split = True
    with pytest.raises(ValueError, match="instance split"):
        runtime.create()
    assert runtime.events[-1] == ("close",)


@pytest.mark.parametrize("value", [np.nan, object(), {2: "invalid"}])
def test_snapshot_json_rejects_unsafe_values(value):
    with pytest.raises(ValueError):
        native.safe_json(value)


def test_import_does_not_load_native_engine():
    root = Path(__file__).resolve().parents[2]
    result = subprocess.run([sys.executable, "-c", "import sys; import local_platform.robocasa_execution.native; "
                             "assert not {'robocasa','robosuite','mujoco','gymnasium','torch'} & set(sys.modules)"],
                            cwd=root, capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stderr


@pytest.mark.parametrize("field,value", [("horizon", 3), ("control_freq", 30), ("ignore_done", False),
                                        ("camera_names", ["fake"]), ("camera_depths", [True] * 3),
                                        ("camera_widths", [128] * 3), ("enable_render", False),
                                        ("layout_and_style_ids", [(11, 11)])])
def test_reset_rechecks_actual_native_configuration(runtime, field, value):
    adapter = runtime.create()
    setattr(adapter._native, field, value)
    with pytest.raises(native.NativeBoundaryError):
        adapter.reset()
    adapter.close()


def test_success_and_native_horizon_are_separate(runtime):
    adapter = runtime.create()
    adapter.reset()
    runtime.controls.success = True
    runtime.controls.reward = 1.
    result = adapter.step(np.zeros(12))
    assert result["success"] and result["reward"] == 1.
    assert not result["terminated"] and not result["truncated"]


def test_invalid_seed_and_action_never_reach_native_engine(runtime):
    with pytest.raises(ValueError, match="uint32"):
        runtime.create(seed=True)
    assert not runtime.events
    adapter = runtime.create()
    adapter.reset()
    before = len(runtime.events)
    with pytest.raises(ValueError):
        adapter.step(np.zeros(7))
    assert len(runtime.events) == before and adapter.steps == 0


def test_failed_gym_constructor_requires_worker_exit(runtime):
    runtime.controls.reset_error = RuntimeError("constructor-reset failed")
    with pytest.raises(RuntimeError, match="constructor-reset failed"):
        runtime.create()
    runtime.controls.reset_error = None
    with pytest.raises(RuntimeError, match="worker exit"):
        runtime.create()


def test_source_identity_checks_tracked_changes_without_rewriting_index(tmp_path):
    def git(*args):
        return subprocess.check_output(["git", "-C", str(tmp_path), *args], text=True).strip()

    git("init", "--quiet", "--template=")
    source = tmp_path / "robocasa"
    source.mkdir()
    module = source / "__init__.py"
    module.write_text("VERSION = 1\n")
    git("add", "robocasa")
    git("-c", "user.name=test", "-c", "user.email=test@example.invalid",
        "-c", "commit.gpgSign=false", "commit", "-qm", "fixture")
    rev = git("rev-parse", "HEAD")
    index = tmp_path / ".git/index"
    before = index.read_bytes()
    # A fresh checkout has different stat data even with identical file contents.
    os.utime(module, (1_600_000_000, 1_600_000_000))
    assert native._source_identity(tmp_path, "robocasa", rev)["tracked_source_clean"]
    assert index.read_bytes() == before
    module.write_text("VERSION = 2\n")
    with pytest.raises(ValueError, match="tracked source is dirty"):
        native._source_identity(tmp_path, "robocasa", rev)
    assert index.read_bytes() == before


def test_source_digest_rejects_revision_drift_and_tracked_changes(tmp_path, monkeypatch):
    source = tmp_path / "robocasa"
    source.mkdir()
    (source / "__init__.py").write_text("VERSION = 1\n")
    outputs = iter(["wrong"])
    monkeypatch.setattr(native.subprocess, "check_output", lambda *args, **kwargs: next(outputs))
    with pytest.raises(ValueError, match="revision"):
        native._source_identity(tmp_path, "robocasa", "pinned")
    outputs = iter(["pinned", " M robocasa/__init__.py"])
    with pytest.raises(ValueError, match="dirty"):
        native._source_identity(tmp_path, "robocasa", "pinned")
    outputs = iter(["pinned", ""])
    first = native._source_identity(tmp_path, "robocasa", "pinned")
    (source / "macros_private.py").write_text("EXTRA = True\n")
    outputs = iter(["pinned", ""])
    second = native._source_identity(tmp_path, "robocasa", "pinned")
    assert first["files_sha256"] != second["files_sha256"]


def test_inspection_rejects_missing_official_task_split_before_engine_load():
    with pytest.raises(ValueError, match="split must"):
        native.inspect_runtime("/no-runtime", "CloseBlenderLid", "all")
    with pytest.raises(ValueError, match="official registered"):
        native.inspect_runtime("/no-runtime", "unregistered", "target")


def test_global_numpy_continues_across_tasks_when_initialization_disabled(runtime):
    np.random.seed(19)
    before = np.random.get_state()
    np.random.random()  # Exactly the constructor reset's one native draw.
    expected_after_constructor = np.random.get_state()
    np.random.set_state(before)
    adapter = runtime.create(seed=7, initialize_numpy=False)
    assert adapter.initialize_numpy is False
    assert adapter.constructor_rng_before == adapter.constructor_rng_after_initialization
    actual = np.random.get_state()
    assert actual[0] == expected_after_constructor[0]
    np.testing.assert_array_equal(actual[1], expected_after_constructor[1])
    assert actual[2:] == expected_after_constructor[2:]
    # Gym gets its own same explicit seed, independent of the global stream.
    expected_generator = np.random.default_rng(7)
    expected_generator.random()
    assert adapter._native.rng.bit_generator.state == expected_generator.bit_generator.state
    _, evidence = adapter.reset()
    assert evidence["initialize_numpy"] is False
    assert evidence["constructor_rng_before"] == evidence["constructor_rng_after_initialization"]
    assert runtime.events[0][1] == 7


def test_default_numpy_initialization_records_before_and_initialized_states(runtime):
    np.random.seed(19)
    before = native.safe_json(np.random.get_state()[1])
    adapter = runtime.create(seed=7)
    _, evidence = adapter.reset()
    assert evidence["initialize_numpy"] is True
    assert evidence["constructor_rng_before"]["numpy_global"]["keys"] == before
    np.random.seed(7)
    assert evidence["constructor_rng_after_initialization"]["numpy_global"]["keys"] == np.random.get_state()[1].tolist()
    assert evidence["constructor_rng_after_initialization"]["numpy_global"]["position"] == 624


def test_numpy_initialization_choice_must_be_explicit_bool(runtime):
    with pytest.raises(ValueError, match="boolean"):
        runtime.create(initialize_numpy=0)
    assert not runtime.events


@pytest.fixture
def metadata_runtime(tmp_path, monkeypatch):
    controller = tmp_path / "robosuite/robosuite/controllers/config/robots/default_pandaomron.json"
    controller.parent.mkdir(parents=True)
    controller.write_text(json.dumps({"type": "HYBRID_MOBILE_BASE", "body_parts": {"arms": {"right": {"type": "OSC_POSE"}}}}))
    monkeypatch.setattr(native, "_source_identity", lambda source, package, revision: {"path": str(tmp_path / package), "revision": revision})
    versions = {"robocasa": "1.0.1", "robosuite": "1.5.2", "numpy": "2.2.5", "mujoco": "3.3.1", "gymnasium": "0.29.1"}
    monkeypatch.setattr(native.importlib.metadata, "version", versions.__getitem__)
    monkeypatch.setattr(native.importlib.metadata, "distributions", lambda: [])
    monkeypatch.setattr(native, "_load", lambda *_: pytest.fail("Metadata inspection must not construct an engine"))
    return tmp_path


@pytest.mark.parametrize("raw_platform", [None, ""])
def test_default_renderer_identity_survives_engine_import_between_tasks(metadata_runtime, monkeypatch, raw_platform):
    monkeypatch.delenv("MUJOCO_GL", raising=False)
    if raw_platform is None:
        monkeypatch.delenv("PYOPENGL_PLATFORM", raising=False)
    else:
        monkeypatch.setenv("PYOPENGL_PLATFORM", raw_platform)
    before = dict(os.environ)
    modules = set(sys.modules)
    tasks = ("CloseToasterOvenDoor", "CloseBlenderLid")
    frozen = {task: native.inspect_runtime(metadata_runtime, task, "pretrain") for task in tasks}
    assert dict(os.environ) == before
    assert not any(name.split(".")[0] in {"robocasa", "robosuite", "mujoco", "gymnasium"}
                   for name in set(sys.modules) - modules)
    assert frozen[tasks[0]][2]["renderer_environment"]["MUJOCO_GL"] == "egl"
    assert frozen[tasks[0]][2]["renderer_environment"]["PYOPENGL_PLATFORM"] == "egl"
    # Simulate only the pinned engine's documented environment side effect.
    monkeypatch.setenv("MUJOCO_GL", "egl")
    assert native.inspect_runtime(metadata_runtime, tasks[0], "pretrain") == frozen[tasks[0]]
    monkeypatch.setenv("PYOPENGL_PLATFORM", "egl")
    for task in tasks:
        assert native.inspect_runtime(metadata_runtime, task, "pretrain") == frozen[task]


@pytest.mark.parametrize("backend, platform", [
    ("unknown", None), ("osmesa", None), ("glx", None), ("", None),
    ("egl", "osmesa"), ("unknown", ""), ("egl", "EGL"), ("egl", "egl"),
])
def test_renderer_identity_preserves_explicit_selection_and_conflicts(metadata_runtime, monkeypatch, backend, platform):
    monkeypatch.setenv("MUJOCO_GL", backend)
    if platform is None:
        monkeypatch.delenv("PYOPENGL_PLATFORM", raising=False)
    else:
        monkeypatch.setenv("PYOPENGL_PLATFORM", platform)
    monkeypatch.setenv("CUDA_VISIBLE_DEVICES", "2")
    monkeypatch.setenv("MUJOCO_EGL_DEVICE_ID", "2")
    monkeypatch.setenv("__EGL_VENDOR_LIBRARY_FILENAMES", "/fixture/vendor.json")
    monkeypatch.setenv("LIBGL_ALWAYS_SOFTWARE", "1")
    before = dict(os.environ)
    _, _, identity = native.inspect_runtime(metadata_runtime, "CloseToasterOvenDoor", "pretrain")
    assert identity["renderer_environment"] == {
        "MUJOCO_GL": backend, "PYOPENGL_PLATFORM": platform, "CUDA_VISIBLE_DEVICES": "execution_lease_gpu_uuid",
        "MUJOCO_EGL_DEVICE_ID": "execution_lease_egl_uuid", "__EGL_VENDOR_LIBRARY_FILENAMES": "/fixture/vendor.json",
        "LIBGL_ALWAYS_SOFTWARE": "1"}
    assert dict(os.environ) == before


@pytest.mark.parametrize("split", ["pretrain", "target"])
def test_scene_split_does_not_require_demonstrations_in_that_split(tmp_path, monkeypatch, split):
    """The official unseen task has target data but evaluates in both scene splits."""
    from local_platform.runners.robocasa import catalog
    task = next(item for item in catalog("robocasa")["tasks"] if item["id"] == "ArrangeBreadBasket")
    assert task["dataset_splits"] == ["target"] and task["protocol_available"]
    controller = tmp_path / "robosuite/robosuite/controllers/config/robots/default_pandaomron.json"
    controller.parent.mkdir(parents=True)
    controller.write_text(json.dumps({"type": "HYBRID_MOBILE_BASE", "body_parts": {"arms": {"right": {"type": "OSC_POSE"}}}}))
    monkeypatch.setattr(native, "_source_identity", lambda source, package, revision: {"path": str(tmp_path / package), "revision": revision})
    versions = {"robocasa": "1.0.1", "robosuite": "1.5.2", "numpy": "2.2.5", "mujoco": "3.3.1", "gymnasium": "0.29.1"}
    monkeypatch.setattr(native.importlib.metadata, "version", versions.__getitem__)
    monkeypatch.setattr(native.importlib.metadata, "distributions", lambda: [])
    monkeypatch.setattr(native, "_load", lambda *_: pytest.fail("Metadata inspection must not construct an engine"))
    _, kwargs, identity = native.inspect_runtime(tmp_path, task["id"], split)
    assert kwargs["split"] == identity["split"] == split
    assert kwargs["horizon"] == identity["horizon"] == task["max_episode_steps"] == 4350
    with pytest.raises(ValueError, match="No official registered task"):
        native.inspect_runtime(tmp_path, "UnregisteredTask", split)
