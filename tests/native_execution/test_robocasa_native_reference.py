"""Locked evaluator with synthetic boundaries; not native/model acceptance."""
from contextlib import contextmanager
import os
from pathlib import Path
import sys
from types import ModuleType, SimpleNamespace

import numpy as np
import pytest

from local_platform.robocasa_execution import native, native_input, reference


def model_input():
    return {"prompt": "Close the drawer", "observation/state": np.arange(16, dtype=np.float32),
            **{key: np.full((224, 224, 3), index * 71, np.uint8)
               for index, key in enumerate(native_input.CAMERAS)}}


def test_native_input_preserves_pixels_state_and_preprocessing_boundary(robocasa_policy_backend):
    inputs = model_input()
    packet = native_input.encode(inputs)
    restored = native_input.decode(packet)
    for key in native_input.CAMERAS + ("observation/state",):
        np.testing.assert_array_equal(restored[key], inputs[key])
    received = []
    infer = robocasa_policy_backend.policy.infer
    robocasa_policy_backend.policy.infer = lambda value: (received.append(value), infer(value))[1]
    robocasa_policy_backend.image_tools = None  # Native evaluator already did all resizing.
    result = robocasa_policy_backend.predict_native(packet)
    assert result['forward']['index'] == 1 and robocasa_policy_backend.export_state()['forward_count'] == 1
    for key in native_input.CAMERAS + ("observation/state",):
        np.testing.assert_array_equal(received[0][key], inputs[key])
    assert received[0]['prompt'] == inputs['prompt']


@pytest.mark.parametrize('fault', ['missing_camera', 'wrong_size', 'nonfinite', 'tampered'])
def test_native_input_cannot_fall_back_or_change(fault):
    inputs = model_input()
    if fault == 'missing_camera': inputs.pop(native_input.CAMERAS[1])
    if fault == 'wrong_size': inputs[native_input.CAMERAS[0]] = np.zeros((256, 256, 3), np.uint8)
    if fault == 'nonfinite': inputs['observation/state'][0] = np.nan
    with pytest.raises(ValueError):
        packet = native_input.encode(inputs)
        if fault == 'tampered': packet['state'][0] = 3
        native_input.decode(packet)


@pytest.fixture
def locked(monkeypatch):
    monkeypatch.setattr(reference, 'asset_identity', lambda _, *, verify_assets: {'content_digest': 'a' * 64, 'assets_verified': verify_assets})
    fixtures = os.environ.get("SIM_PLATFORM_TEST_EVALUATOR_ROOT")
    root = Path(fixtures) if fixtures else Path(__file__).resolve().parents[2] / ".runtimes/sources"
    source = root / "openpi-robocasa-source"
    entry = source / "examples/robocasa/main.py"
    if fixtures:
        assert entry.is_file(), "Explicit locked RoboCasa source is missing"
    elif not entry.is_file():
        pytest.skip('Locked native evaluator is not installed')
    modules = ('openpi_client', 'openpi_client.image_tools', 'openpi_client.websocket_client_policy',
               'robocasa', 'robocasa.utils', 'robocasa.utils.dataset_registry_utils',
               'robocasa.utils.robomimic', 'robocasa.utils.robomimic.robomimic_dataset_utils',
               'robocasa.utils.robomimic.robomimic_env_utils', 'robocasa.utils.robomimic.robomimic_obs_utils',
               'robocasa.utils.dataset_registry', 'robocasa.utils.env_utils', 'gymnasium', 'tyro', 'imageio', 'tqdm')
    monkeypatch.setattr(sys, 'path', list(sys.path))
    for name in modules:
        module = ModuleType(name)
        if name == 'openpi_client' or name.startswith('openpi_client.'):
            module.__file__ = str(source / 'packages/openpi-client/src' /
                                  (name.replace('.', '/') + ('/__init__.py' if name == 'openpi_client' else '.py')))
        monkeypatch.setitem(sys.modules, name, module)
    for name in sorted(modules, key=lambda item: item.count('.')):
        if '.' in name:
            parent, _, attr = name.rpartition('.')
            setattr(sys.modules[parent], attr, sys.modules[name])
    sys.modules['openpi_client.image_tools'].resize_with_pad = lambda pixels, h, w: pixels[:h, :w]
    sys.modules['openpi_client.image_tools'].convert_to_uint8 = lambda pixels: pixels
    sys.modules['robocasa.utils.dataset_registry_utils'].get_task_horizon = lambda _: 9
    sys.modules['robocasa.utils.dataset_registry_utils'].get_ds_meta = lambda *_: None
    sys.modules['robocasa.utils.dataset_registry'].TASK_SET_REGISTRY = {}
    sys.modules['robocasa.utils.env_utils'].convert_action = lambda value: {'native': value}
    sys.modules['tqdm'].tqdm = lambda values: values
    videos, environments = [], []
    def write_video(path, frames, fps):
        videos.append((Path(path).name, len(frames), fps))
        Path(path).write_bytes(b'synthetic-video-not-decodable')
    sys.modules['imageio'].mimwrite = write_video
    class Environment:
        def __init__(self):
            self.steps, self.resets, self.closes, self.actions = 0, 0, 0, []
            self.unwrapped = self
            self.env = SimpleNamespace(close=self.close, timestep=0, rng=np.random.default_rng(42),
                get_ep_meta=lambda: {'language': 'Close the drawer'},
                sim=SimpleNamespace(model=SimpleNamespace(get_xml=lambda: '<mujoco/>'),
                                    get_state=lambda: np.asarray([self.resets, self.steps], dtype=float)))
            self.fail = False
        def observation(self):
            from local_platform.robocasa_execution.io import CAMERAS, STATE_FIELDS
            return {**{key: np.full((256, 256, 3), index * 71, np.uint8) for index, key in enumerate(CAMERAS)},
                    **{key: np.full(size, index, np.float32) for index, (key, size) in enumerate(STATE_FIELDS)},
                    'annotation.human.task_description': 'Close the drawer'}
        def reset(self):
            self.resets += 1; self.steps = 0
            return self.observation(), {}
        def step(self, action):
            if self.fail: raise RuntimeError('native step failed')
            self.steps += 1; self.actions.append(action['native'].copy())
            return self.observation(), 0., True, True, {'success': self.steps == 6}
        def render(self): return np.zeros((8, 8, 3), np.uint8)
        def close(self): self.closes += 1
    object_scope = []
    @contextmanager
    def private_objects(directory):
        assert directory == source and not object_scope
        object_scope.append(directory)
        try:
            yield
        finally:
            object_scope.pop()
    monkeypatch.setattr(native, 'private_object_xml', private_objects)
    def make(*args, **kwargs):
        assert kwargs == {'split': 'pretrain', 'seed': 7}
        env = Environment(); environments.append(env)
        return env
    from local_platform.runners import robocasa
    monkeypatch.setattr(robocasa, 'catalog', lambda _: {'tasks': [
        {'id': task, 'protocol_available': True, 'max_episode_steps': 9} for task in ('TaskA', 'TaskB')]})
    monkeypatch.setattr(native, 'inspect_runtime', lambda path, task, split: (Path(path), {}, {'task_id': task}))
    def make_in_scope(*args, **kwargs):
        assert object_scope == [source]
        return make(*args, **kwargs)
    monkeypatch.setattr(native, '_load', lambda *_: SimpleNamespace(make=make_in_scope))
    calls = []
    def predict(inputs):
        calls.append(native_input.decode(native_input.encode(inputs)))
        return np.tile(np.arange(12, dtype=np.float32), (50, 1))
    return source, SimpleNamespace(predict_native=predict), environments, calls, videos, make


def test_original_loop_owns_success_chunking_reset_and_video(locked, tmp_path):
    source, policy, environments, calls, videos, _ = locked
    result = reference.evaluate(source, source, [{'task_id': task, 'episodes': 2} for task in ('TaskA', 'TaskB')], policy, tmp_path)
    assert result['completed_episodes'] == result['successes'] == 4
    assert [env.resets for env in environments] == [2, 2]
    assert [env.closes for env in environments] == [1, 1]
    assert [len(env.actions) for env in environments] == [12, 12]
    assert len(calls) == 8  # Six actions per trial: two original five-action chunks.
    assert len(videos) == 4 and all(count == 4 and fps == 20 for _, count, fps in videos)
    assert all(not case['video_decode_verified'] for task in result['tasks'] for case in task['episodes'])
    assert not result['official_score_available']
    assert len({case['initial_state_sha256'] for case in result['tasks'][0]['episodes']}) == 2
    with pytest.raises(ValueError, match='fresh'):
        reference.evaluate(source, source, [{'task_id': 'TaskA', 'episodes': 2}], policy, tmp_path)


def test_observations_visible_before_completion_and_scoped_to_task_episode(locked, tmp_path, monkeypatch):
    import base64
    from io import BytesIO
    import json
    from PIL import Image
    from local_platform.robocasa_execution.observations import CAMERA, POSITION

    source, policy, environments, _, videos, make = locked
    folder = tmp_path / "observations"

    def native_make(*args, **kwargs):
        env = make(*args, **kwargs)
        observation = env.observation

        def sampled():
            obs = observation()
            obs[POSITION] = np.array([env.resets, env.steps, -env.steps], dtype=np.float32)
            obs[CAMERA][:] = [env.resets * 50, env.steps * 15, 90]
            return obs

        env.observation = sampled
        return env

    monkeypatch.setattr(native, "_load", lambda *_: SimpleNamespace(make=native_make))
    original = policy.predict_native
    live = []

    def predict(inputs):
        preview = json.loads((folder / "latest.json").read_text())
        task, index, step = preview["task_id"], preview["episode_index"], preview["step"]
        live.append((task, index, step))
        assert preview["camera"] == CAMERA
        image = Image.open(BytesIO(base64.b64decode(preview["jpeg_base64"], validate=True)))
        assert image.format == "JPEG" and image.size == (256, 256)
        np.testing.assert_allclose(image.getpixel((128, 128)), [(index + 1) * 50, step * 15, 90], atol=2)
        trace = json.loads((folder / task / f"episode-{index:04d}.json").read_text())
        assert trace["points"][-1] == {"step": step, "values": [index + 1, step, -step]}
        return original(inputs)

    policy.predict_native = predict
    tasks = ["TaskA", "TaskB"]
    result = reference.evaluate(source, source, [{"task_id": task, "episodes": 2} for task in tasks], policy, tmp_path)
    assert result["successes"] == len(videos) == 4
    assert result["runtime_identities"]["observation_schema"] == "robocasa-live-observations.v1"
    assert [env.resets for env in environments] == [2, 2]
    assert live == [(task, episode, step) for task in tasks for episode in range(2) for step in (0, 5)]
    for task in tasks:
        for index in range(2):
            trace = json.loads((folder / task / f"episode-{index:04d}.json").read_text())
            assert (trace["task_id"], trace["episode_index"]) == (task, index)
            assert (trace["source"], trace["frame"], trace["units"]) == (POSITION, "robot_base", "m")
            assert trace["points"] == [{"step": step, "values": [index + 1, step, -step]} for step in (0, 5, 6)]


def test_horizon_sample_is_retained_and_camera_failure_keeps_bounded_trajectory(tmp_path, caplog):
    import json
    from local_platform.robocasa_execution.observations import MAX_POINTS, POSITION, SampledObservations

    horizon = 2000
    recorder = SampledObservations(tmp_path, "TaskA", horizon)
    recorder.reset({POSITION: [0, 0, 0]}, 0)  # Missing camera, valid real state.
    for step in range(1, horizon + 1):
        recorder.advance({POSITION: [step, 0, 0]}, False)
    points = json.loads((tmp_path / "observations/TaskA/episode-0000.json").read_text())["points"]
    assert 2 < len(points) <= MAX_POINTS
    assert points[-1] == {"step": horizon, "values": [horizon, 0, 0]}
    assert [point["step"] for point in points] == list(range(0, horizon, recorder.stride)) + [horizon]
    assert caplog.text.count("write_preview stopped") == 1
    assert not (tmp_path / "observations/latest.json").exists()


def test_original_exception_stays_an_execution_error_and_closes_environment(locked, tmp_path, monkeypatch):
    source, policy, environments, _, videos, make = locked
    def failing(*args, **kwargs):
        env = make(*args, **kwargs); env.fail = True
        return env
    monkeypatch.setattr(native, '_load', lambda *_: SimpleNamespace(make=failing))
    with pytest.raises(RuntimeError, match='native step failed'):
        reference.evaluate(source, source, [{'task_id': 'TaskA', 'episodes': 1}], policy, tmp_path)
    assert environments[0].closes == 1 and not videos
    assert not list(tmp_path.rglob('stats.json'))
    import json
    trace = json.loads((tmp_path / "observations/TaskA/episode-0000.json").read_text())
    assert [point["step"] for point in trace["points"]] == [0]


def test_original_chunking_never_consumes_unused_nonfinite_tail(locked, tmp_path):
    source, policy, environments, calls, _, _ = locked
    original = policy.predict_native
    def predict(inputs):
        chunk = original(inputs)
        chunk[5:] = np.nan
        return chunk
    policy.predict_native = predict
    result = reference.evaluate(source, source, [{'task_id': 'TaskA', 'episodes': 1}], policy, tmp_path)
    assert result['completed_episodes'] == result['successes'] == 1
    assert len(calls) == 2 and len(environments[0].actions) == 6
    assert all(np.isfinite(action).all() for action in environments[0].actions)


def test_original_loop_receives_float64_actions_without_threshold_rounding(locked, tmp_path):
    from local_platform.robocasa_execution import policy as transport

    source, policy, environments, _, _, _ = locked
    expected = np.full((50, 12), np.nextafter(0.5, 0.0), dtype=np.float64)
    policy.predict_native = lambda _: transport._chunk(transport._pack_action_chunk(expected))
    reference.evaluate(source, source, [{'task_id': 'TaskA', 'episodes': 1}], policy, tmp_path)
    assert len(environments[0].actions) == 6
    for action in environments[0].actions:
        assert action.dtype == np.float64
        assert action.tobytes() == expected[0].tobytes()


def test_full_sequence_freezes_shared_runtime_once_per_invocation(monkeypatch, tmp_path):
    import json
    from local_platform.runners import robocasa
    monkeypatch.setattr(reference, 'asset_identity', lambda _, *, verify_assets: {'content_digest': 'a' * 64, 'assets_verified': verify_assets})
    tasks = [{'id': f'Task{i}', 'protocol_available': True, 'max_episode_steps': 400 + i}
             for i in range(50)]
    monkeypatch.setattr(robocasa, 'catalog', lambda _: {'tasks': tasks})
    calls = []
    revision = ['original']
    def inspect(path, task, split):
        calls.append((path, task, split))
        return Path(path), {}, {'task_id': task, 'horizon': 400, 'split': split,
                               'gym_kwargs': {'robots': 'qualification-only'},
                               'source': {'revision': revision[0], 'files': {'fixture': 'x' * 150000}},
                               'control_freq': 20}
    monkeypatch.setattr(native, 'inspect_runtime', inspect)
    ids = [task['id'] for task in tasks]
    _, value = reference.inspect_sequence(tmp_path, ids, 'pretrain', 7)
    assert len(calls) == 1
    assert value['tasks'] == [{'task_id': task['id'], 'horizon': task['max_episode_steps']} for task in tasks]
    assert value['gym_kwargs'] == {'split': 'pretrain', 'seed': 7}
    assert len(json.dumps(value)) < 160000  # Full 50-task request has only one source inventory.
    revision[0] = 'changed'
    _, fresh = reference.inspect_sequence(tmp_path, ids, 'pretrain', 7)
    assert len(calls) == 2 and fresh != value  # No reuse across freeze and launch.
    with pytest.raises(ValueError, match='registered'):
        reference.inspect_sequence(tmp_path, ids + ['Unknown'], 'pretrain', 7)
    assert len(calls) == 2  # Reject the task before expensive source inspection.


def test_sequence_runtime_drift_rejected_before_environment(locked, tmp_path):
    source, policy, environments, calls, videos, _ = locked
    _, frozen = reference.inspect_sequence(source, ['TaskA'], 'pretrain', 7)
    frozen['runtime']['changed_source'] = True
    with pytest.raises(ValueError, match='changed since preflight'):
        reference.evaluate(source, source, [{'task_id': 'TaskA', 'episodes': 1}], policy, tmp_path,
                           expected_identities=frozen)
    assert not environments and not calls and not videos


def test_initial_state_observer_preserves_observation_identity_and_random_stream(locked, tmp_path):
    source, policy, environments, calls, videos, make = locked
    env = make(split='pretrain', seed=7)
    env.reset()
    before = native.safe_json(np.random.get_state())
    first = reference.initial_state(env)
    assert native.safe_json(np.random.get_state()) == before
    assert reference.initial_state(env) == first
    env.steps += 1
    assert reference.initial_state(env)['initial_state_sha256'] != first['initial_state_sha256']
    env.steps -= 1
    env.env.sim.model.get_xml = lambda: '<mujoco><worldbody/></mujoco>'
    assert reference.initial_state(env)['initial_state_sha256'] != first['initial_state_sha256']


def test_evaluation_assets_verify_current_bytes_against_shared_manifest(tmp_path):
    import hashlib
    import json
    import os
    from local_platform import robocasa_assets
    for relative in robocasa_assets.TREES.values():
        folder = tmp_path / relative
        folder.mkdir(parents=True)
        (folder / 'mesh.obj').write_text('original asset')
    manifest = robocasa_assets.prepare_manifest(tmp_path)
    binding = tmp_path / 'config/runtime-specs/robocasa/assets.json'
    binding.parent.mkdir(parents=True)
    binding.write_text(json.dumps({'schema': 'robocasa-installed-assets-binding.v1',
        'manifest': robocasa_assets.MANIFEST, 'manifest_sha256': manifest['manifest_sha256']}))
    identity = reference.asset_identity(tmp_path)
    assert identity['assets_verified'] and identity['file_count'] == 2
    mesh = tmp_path / robocasa_assets.TREES['robocasa'] / 'mesh.obj'
    stamp = mesh.stat()
    mesh.write_text('modified asset')  # Same size and restored mtime still require byte validation.
    os.utime(mesh, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
    with pytest.raises(ValueError, match='content SHA256 changed'):
        reference.asset_identity(tmp_path)
    assert hashlib.sha256((tmp_path / robocasa_assets.MANIFEST).read_bytes()).hexdigest() == manifest['manifest_sha256']


def test_relocated_preparation_binds_pinned_manifest_and_launch_checks_bytes(tmp_path):
    import json
    from local_platform import robocasa_assets

    source, moved = tmp_path / 'before', tmp_path / 'after'
    for relative in robocasa_assets.TREES.values():
        tree = source / relative
        tree.mkdir(parents=True)
        (tree / 'mesh.obj').write_text('original')
    expected = robocasa_assets.prepare_manifest(source)
    binding = source / 'config/runtime-specs/robocasa/assets.json'
    binding.parent.mkdir(parents=True)
    binding.write_text(json.dumps({'schema': 'robocasa-installed-assets-binding.v1',
        'manifest': robocasa_assets.MANIFEST, 'manifest_sha256': expected['manifest_sha256'],
        'link_free_summary': {key: expected[key] for key in ('file_count', 'size_bytes', 'content_digest')}}))
    source.rename(moved)
    planned = reference.asset_identity(moved, verify_assets=False)
    assert planned['assets_verified'] is False
    assert planned['trees']['robocasa']['path'] == str(moved / robocasa_assets.TREES['robocasa'])
    assert reference.asset_identity(moved) == {**planned, 'assets_verified': True}
    (moved / robocasa_assets.TREES['robocasa'] / 'mesh.obj').write_text('modified')
    assert reference.asset_identity(moved, verify_assets=False) == planned
    with pytest.raises(ValueError, match='content SHA256 changed'):
        reference.asset_identity(moved)
    (moved / robocasa_assets.MANIFEST).write_text('{}')
    with pytest.raises(ValueError, match='pinned SHA256'):
        reference.asset_identity(moved, verify_assets=False)


@pytest.mark.parametrize("horizon,first_success", [(990, 401), (1980, 1001), (9, 6), (9, 12)])
def test_trajectory_after_success_and_past_horizon_stays_readable(tmp_path, horizon, first_success):
    import json
    from local_platform.robocasa_execution.observations import MAX_POINTS, POSITION, SampledObservations
    from local_platform.runs.robocasa_evidence import _directories
    from local_platform.runs.robocasa_observations import _points

    recorder = SampledObservations(tmp_path, "TaskA", horizon)
    recorder.reset({POSITION: [0, 0, 0]}, 0)
    for step in range(1, horizon + 8):  # Success holds; the evaluator finishes its last chunk.
        recorder.advance({POSITION: [step, 0, 0]}, step >= first_success)
    steps = [point["step"] for point in
             json.loads((tmp_path / "observations/TaskA/episode-0000.json").read_text())["points"]]
    assert len(steps) <= MAX_POINTS and steps[-1] == horizon
    assert (first_success in steps) == (first_success <= horizon)
    assert [step for step in steps if step > first_success and step % recorder.stride] == ([horizon] if first_success < horizon and horizon % recorder.stride else [])
    with _directories((str(tmp_path / "observations"),)) as folder:
        read = _points(folder, {"task_id": "TaskA", "max_steps": horizon}, 0, {})
    assert read["first_success_step"] == first_success
    assert [point["step"] for point in read["points"]] == steps
