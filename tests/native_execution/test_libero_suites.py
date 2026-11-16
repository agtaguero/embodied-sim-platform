"""Suite coverage, task identity and native smoke-run behavior for LIBERO."""
import ast
from collections import Counter
import hashlib
import sys
from types import ModuleType, SimpleNamespace

import numpy as np
import pytest

from local_platform.model_evaluation import libero as libero_evaluation
from local_platform.runners import libero
from local_platform.integration import native_profile as profile


def first_task(suite):
    return next(dict(entry) for entry in libero.TASK_ENTRIES if entry["suite"] == suite)


def test_complete_catalog_preserves_legacy_ids_and_distinguishes_suites():
    assert Counter(entry["suite"] for entry in libero.TASK_ENTRIES) == libero.SUITE_COUNTS
    assert len(libero.TASKS) == len(set(entry["id"] for entry in libero.TASK_ENTRIES)) == 130
    assert len(libero.TASK_IDS) == 10
    for entry in libero.TASK_ENTRIES:
        assert libero.resolve_task(entry["id"]) == entry
        assert entry["max_episode_steps"] == 600
        assert entry["reference_initial_state_count"] == 50
        if entry["suite"] == "libero_10":
            assert entry["id"] == entry["native_id"] in libero.TASK_IDS
        else:
            assert entry["id"] == f"{entry['suite']}/{entry['native_id']}"
            with pytest.raises(ValueError, match="Unknown registered"):
                libero.resolve_task(entry["native_id"])
    copied = libero.resolve_task(libero.TASK_IDS[0])
    copied["suite"] = "changed"
    assert libero.resolve_task(libero.TASK_IDS[0])["suite"] == "libero_10"


@pytest.mark.parametrize("value", [None, True, 3, "libero_100/unknown", "../unknown", ""])
def test_unknown_tasks_fail_without_importing_a_native_runtime(value):
    with pytest.raises(ValueError, match="Unknown registered"):
        libero.resolve_task(value)


@pytest.mark.native
def test_catalog_matches_pinned_native_task_map_and_all_official_assets():
    source = libero.ROOT / ".runtimes/sources/libero-source/libero/libero"
    path = source / "benchmark/libero_suite_task_map.py"
    if not path.exists():
        pytest.skip("Optional pinned LIBERO source is not installed")
    assignment = next(node for node in ast.parse(path.read_text()).body
        if isinstance(node, ast.Assign) and any(isinstance(target, ast.Name) and target.id == "libero_task_map"
                                               for target in node.targets))
    native = ast.literal_eval(assignment.value)
    assert {name: tuple(native[name]) for name in libero.SUITE_COUNTS} == libero.SUITE_TASK_IDS
    for entry in libero.TASK_ENTRIES:
        assert libero._sha256(source / entry["bddl_file"]) == entry["bddl_sha256"]
        assert libero._sha256(source / entry["init_state_file"]) == entry["init_state_sha256"]


@pytest.mark.parametrize("suite_name", list(libero.SUITE_COUNTS))
def test_native_suite_selection_checks_order_identity_and_reference_states(suite_name):
    entry = first_task(suite_name)
    task = SimpleNamespace(name=entry["native_id"], problem_folder=suite_name,
        language="native instruction", bddl_file=entry["native_id"] + ".bddl",
        init_states_file=entry["native_id"] + ".pruned_init")
    suite = SimpleNamespace(get_task_names=lambda: libero.SUITE_TASK_IDS[suite_name],
        get_task=lambda index: task, get_task_init_states=lambda index: list(range(50)))
    calls = []
    def factory(**kwargs): calls.append(kwargs); return suite
    benchmark = SimpleNamespace(get_benchmark_dict=lambda: {suite_name: factory})
    assert libero.native_task(benchmark, entry) == (suite, 0, task)
    assert calls == [{"task_order_index": 0}]
    assert len(libero.reference_states(suite, 0, entry)) == 50
    suite.get_task_init_states = lambda index: list(range(49))
    with pytest.raises(RuntimeError, match="reference state count"):
        libero.reference_states(suite, 0, entry)
    task.problem_folder = "other-suite"
    with pytest.raises(RuntimeError, match="identity"):
        libero.native_task(benchmark, entry)
    suite.get_task_names = lambda: tuple(reversed(libero.SUITE_TASK_IDS[suite_name]))
    with pytest.raises(RuntimeError, match="order"):
        libero.native_task(benchmark, entry)


def test_task_assets_are_checked_before_the_pickle_loader(tmp_path):
    entry = first_task("libero_spatial")
    package = tmp_path / "libero/libero"
    for field, digest_field in [("bddl_file", "bddl_sha256"), ("init_state_file", "init_state_sha256")]:
        path = package / entry[field]
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"unit-only fixture")
        entry[digest_field] = hashlib.sha256(path.read_bytes()).hexdigest()
    suite = SimpleNamespace(get_task_bddl_file_path=lambda index: package / entry["bddl_file"])
    assert libero.task_files({"source_path": tmp_path}, suite, 0, entry) == (
        package / entry["bddl_file"], package / entry["init_state_file"])
    (package / entry["init_state_file"]).write_bytes(b"modified")
    with pytest.raises(RuntimeError, match="assets differ"):
        libero.task_files({"source_path": tmp_path}, suite, 0, entry)


@pytest.mark.parametrize("suite_name", [name for name in libero.SUITE_COUNTS if name != "libero_10"])
def test_new_environment_suites_do_not_grant_vla_checkpoint_compatibility(suite_name):
    entry = first_task(suite_name)
    with pytest.raises(ValueError, match="Invalid registered LIBERO"):
        profile.protocol(entry["id"])
    with pytest.raises(ValueError, match="validated only for LIBERO-10"):
        libero_evaluation._validate_protocol({"task": entry["id"]}, {})


@pytest.mark.parametrize("index", [-1, 50, True, 1.5])
def test_invalid_reference_state_is_rejected_before_source_loading(index, monkeypatch, tmp_path):
    monkeypatch.setattr(libero, "source_identity", lambda *args: pytest.fail("must validate state before loading source"))
    with pytest.raises(ValueError, match="official reference state"):
        libero.run({"task": libero.TASK_IDS[0], "backend": "mujoco", "policy": "zero", "init_state_index": index},
                   None, None, output_dir=tmp_path)


@pytest.mark.parametrize("suite_name", list(libero.SUITE_COUNTS))
def test_each_suite_smoke_runner_uses_selected_task_and_official_state(suite_name, monkeypatch, tmp_path):
    monkeypatch.setattr("local_platform.native.allocated_resources.configure_worker", lambda renderer: None)
    entry = first_task(suite_name)
    source = tmp_path / "source"
    package = source / "libero/libero"
    package.mkdir(parents=True)
    bddl = tmp_path / "task.bddl"
    init_file = tmp_path / "states.pruned_init"
    bddl.write_text("unit-only BDDL fixture")
    init_file.write_text("unit-only states fixture")
    config_file = tmp_path / "config.yaml"
    task = SimpleNamespace(name=entry["native_id"], language="native instruction", problem_folder=suite_name,
        bddl_file=entry["native_id"] + ".bddl", init_states_file=entry["native_id"] + ".pruned_init")
    suite = SimpleNamespace(get_task_names=lambda: libero.SUITE_TASK_IDS[suite_name], get_task=lambda index: task,
        get_task_init_states=lambda index: [np.array([i, .5]) for i in range(50)])
    benchmark = SimpleNamespace(get_benchmark_dict=lambda: {suite_name: lambda **kwargs: suite})
    native_package = ModuleType("libero.libero")
    native_package.__file__ = str(package / "__init__.py")
    native_package.config_file = str(config_file)
    native_package.benchmark = benchmark
    outer = ModuleType("libero")
    outer.libero = native_package
    envs = []

    class Env:
        def __init__(self, **kwargs):
            self.env = SimpleNamespace(action_spec=(-np.ones(7), np.ones(7)), model_timestep=.002)
            self.sim = SimpleNamespace(data=SimpleNamespace(time=0.))
            self.indices, self.seeds, self.actions = [], [], []
            self.closed = False
            envs.append(self)
        def observation(self): return {"robot0_eef_pos": np.zeros(3), "robot0_eef_quat": np.array([0, 0, 0, 1]), "robot0_gripper_qpos": np.zeros(2)}
        def seed(self, seed): self.seeds.append(seed)
        def reset(self): self.sim.data.time = 0
        def set_init_state(self, value): self.indices.append(int(value[0])); return self.observation()
        def get_sim_state(self): return np.array([self.sim.data.time])
        def check_success(self): return False
        def step(self, action):
            self.actions.append(action)
            self.sim.data.time += .05
            return self.observation(), 0., False, {}
        def close(self): self.closed = True

    wrappers = SimpleNamespace(ControlEnv=Env, OffScreenRenderEnv=Env)
    for name, value in {"libero": outer, "libero.libero": native_package,
        "libero.libero.benchmark": benchmark, "libero.libero.envs": ModuleType("libero.libero.envs"),
        "libero.libero.envs.env_wrapper": wrappers, "torch": SimpleNamespace(manual_seed=lambda seed: None)}.items():
        monkeypatch.setitem(sys.modules, name, value)
    monkeypatch.setattr(libero, "source_identity", lambda path: {"source_path": str(source)})
    monkeypatch.setattr(libero, "_configure_source", lambda *args: config_file)
    monkeypatch.setattr(libero, "task_files", lambda *args: (bddl, init_file))
    monkeypatch.setattr(libero.importlib.metadata, "version", lambda name: "unit-test")
    spec = {"task": entry["id"], "backend": "mujoco", "policy": "zero", "init_state_index": 49,
            "episodes": 2, "max_steps": 2, "seed": 42}
    episodes, _, _, details = libero.run(spec, lambda *args, **kwargs: None, lambda *args: None, output_dir=tmp_path)
    assert details["suite"] == suite_name and details["registered_task_id"] == entry["id"]
    assert details["native_task_name"] == entry["native_id"]
    assert [episode["steps"] for episode in episodes] == [2, 2]
    assert envs[0].indices == [49, 49] and envs[0].seeds == [42, 43]
    assert len(envs[0].actions) == 14 and envs[0].closed
