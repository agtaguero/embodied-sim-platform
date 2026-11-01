"""Controlled policy/runtime doubles test recording, never claim native acceptance."""
import hashlib
import json
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

from local_platform.model_generation import dataset, worker
from local_platform.model_generation.contract import implementation_identity
from local_platform.resource_evaluation import worker as evaluation
from local_platform.resource_evaluation.contract import build_contract


class Runtime:
    def __init__(self, success_at=None):
        self.count, self.success_at = 0, success_at
        self.p = {'control_substeps': 5}
        self.data = SimpleNamespace(time=0.)
        self.last_wrist_pose = {'position_m': [0., 0., 0.]}
        self.commands = []

    def integration_state(self):
        return np.asarray([self.count, self.data.time], dtype='<f8')

    def observation(self):
        return {'simulation_seconds': self.data.time, 'joint_positions': [self.count]*7}

    def policy_observation(self):
        return {'agentview_image': np.full((256, 256, 3), self.count, dtype=np.uint8),
                'robot0_eye_in_hand_image': np.full((256, 256, 3), self.count+1, dtype=np.uint8),
                'robot0_eef_pos': np.zeros(3, dtype='<f4'), 'robot0_eef_quat': np.asarray([0, 0, 0, 1], dtype='<f4'),
                'robot0_gripper_qpos': np.asarray([.04, -.04], dtype='<f4')}

    def step_policy(self, action):
        self.count += 1
        self.data.time += .05
        self.commands.append(list(action))
        return {'raw_action': list(action), 'applied': {'actuator_controls': [*action, 0.]},
                'observation': self.observation(), 'predicate': {'fixture_native_success': self.count == self.success_at},
                'success': self.count == self.success_at}

    def render_pair(self):
        return None

    def check_budget(self):
        return None

    def close(self):
        pass


class Client:
    fail_at = None

    def __init__(self, *args):
        pass

    def describe(self, **kwargs):
        return SimpleNamespace(prediction_horizon=10, execution_horizon=5)

    def open_episode(self, *args, **kwargs):
        return 'fixture-context'

    def act(self, context, env_id, episode_id, sequence, observation, **kwargs):
        if sequence == self.fail_at:
            raise RuntimeError('controlled policy failure')
        return SimpleNamespace(action=[.01*sequence]*7, prediction_compute_ns=10,
            payload_sha256=hashlib.sha256(str(sequence).encode()).hexdigest(), inference_seq=sequence,
            chunk_id='fixture-chunk-'+str((sequence-1)//5), chunk_offset=(sequence-1)%5,
            prediction_horizon=10, execution_horizon=5)

    def close_episode(self, *args, **kwargs):
        pass

    def close(self):
        pass


@pytest.fixture
def execution(tmp_path, monkeypatch):
    identity = {'source_runtime_identity': {'fixture': True}}
    entry = {'instance': {'version_id': 'instance-v1', 'data': {'seed': 9}},
             'task': {'version_id': 'task-v1'}, 'snapshot': {'sha256': 'a'*64}}
    config = {'endpoint': 'fixture', 'scope': {'policy_epoch': 'fixture-epoch'}, 'token': 'fixture',
              'binding': {'model_id': 'fixture-model', 'model_manifest_sha256': 'b'*64},
              'model_identity': {'weights_sha256': 'c'*64}}
    contract = build_contract(max_steps=3, policy_seed=42, instruction_text='Fixture only',
                              algorithm='pi05-libero', capture=False, control_period_seconds=.05)
    request = {'frozen_contract': contract, 'output_dir': str(tmp_path/'attempt'), 'max_wall_seconds': 10,
               'resource_binding': {'instances': [{'task': {'data': {'initialization': {'parameters': {'control_substeps': 5}}}}}]},
               'model_generation': {'schema_version': 'model-rollout-request.v1', 'plan_id': 'plan-1',
                    'attempt_id': 'attempt-1', 'source_family_id': 'family-1', 'split': 'TRAIN',
                    'max_storage_bytes': 8*1024**2, 'minimum_free_bytes': 0,
                    'implementation_sha256': implementation_identity()}}
    instances = []
    success_at = [None]
    def restore(*args, **kwargs):
        value = Runtime(success_at[0]); instances.append(value); return value
    monkeypatch.setattr(evaluation, '_inputs', lambda req: (contract, {'identity_sha256': 'd'*64}, identity, tmp_path, entry, config))
    monkeypatch.setattr(evaluation, 'runtime_identity', lambda: identity)
    monkeypatch.setattr(evaluation, 'restore_runtime', restore)
    return request, instances, success_at


def test_full_normal_failure_has_t_plus_one_and_recording_preserves_semantics(execution, tmp_path):
    request, runtimes, _ = execution
    plain = dict(request, output_dir=str(tmp_path/'plain'))
    original = evaluation.execute(plain, client_factory=Client)
    result = worker.execute(request, client_factory=Client)
    assert original['execution_status'] == result['execution_status'] == 'completed'
    assert original['resource_evaluation']['outcome'] == result['model_rollout']['outcome'] == 'TASK_FAILURE'
    assert runtimes[0].commands == runtimes[1].commands
    np.testing.assert_array_equal(runtimes[0].integration_state(), runtimes[1].integration_state())
    assert original['episodes'][0]['predicate'] == result['episodes'][0]['predicate']
    report = dataset.validate_rollout(request['output_dir'], {'attempt_id': 'attempt-1', 'split': 'TRAIN'})
    assert report['status'] == 'COMPLETE' and report['steps'] == 3 and report['frames'] == 4
    transitions = list(dataset.iter_transitions(request['output_dir']))
    assert len(transitions) == 3
    for index, value in enumerate(transitions):
        assert value['action']['raw_action'] == runtimes[1].commands[index]
        assert value['observation']['agentview_image'][0, 0, 0] == index
        assert value['next_observation']['robot0_eye_in_hand_image'][0, 0, 0] == index+2
        assert value['next_observation']['integration_state'][0] == index+1
    assert report['model_manifest_sha256'] == 'b'*64 and report['weights_sha256'] == 'c'*64


def test_success_has_terminal_observation_and_no_extra_step(execution):
    request, runtimes, success_at = execution
    success_at[0] = 2
    result = worker.execute(request, client_factory=Client)
    assert result['model_rollout']['outcome'] == 'SUCCESS'
    assert result['model_rollout']['steps'] == 2 and result['model_rollout']['frames'] == 3
    assert runtimes[0].count == 2
    dataset.validate_rollout(request['output_dir'])


def test_policy_error_is_diagnostic_and_cannot_publish_or_overwrite(execution):
    request, _, _ = execution
    class Failing(Client):
        fail_at = 2
    result = worker.execute(request, client_factory=Failing)
    assert result['model_rollout']['status'] == 'DIAGNOSTIC'
    assert result['model_rollout']['outcome'] == 'EXECUTION_ERROR'
    with pytest.raises(ValueError, match='cannot be published'):
        dataset.validate_rollout(request['output_dir'])
    dataset.validate_rollout(request['output_dir'], require_complete=False)
    before = Path(request['output_dir'], 'rollout/manifest.json').read_bytes()
    with pytest.raises(FileExistsError):
        worker.execute(request, client_factory=Client)
    assert Path(request['output_dir'], 'rollout/manifest.json').read_bytes() == before


def test_storage_budget_failure_cannot_become_normal_failure(execution):
    request, _, _ = execution
    request['model_generation']['max_storage_bytes'] = 1024**2
    result = worker.execute(request, client_factory=Client)
    assert result['execution_status'] == 'failed'
    assert result['model_rollout']['status'] == 'DIAGNOSTIC'
    assert result['model_rollout']['outcome'] == 'EXECUTION_ERROR'
    assert sum(p.stat().st_size for p in Path(request['output_dir']).rglob('*') if p.is_file()) <= 1024**2
    with pytest.raises(ValueError, match='cannot be published'):
        dataset.validate_rollout(request['output_dir'])


def test_frozen_identity_and_exact_file_inventory_are_verified(execution):
    request, _, _ = execution
    worker.execute(request, client_factory=Client)
    with pytest.raises(ValueError, match='expected identity'):
        dataset.validate_rollout(request['output_dir'], {'policy_seed': 123})
    frame = Path(request['output_dir'], 'rollout/frame-000001.npz')
    data = frame.read_bytes(); frame.write_bytes(data[:-1]+bytes([data[-1]^1]))
    with pytest.raises(ValueError, match='checksum'):
        dataset.validate_rollout(request['output_dir'])


def test_changed_recorder_identity_rejected_before_outputs(execution):
    request, _, _ = execution
    request['model_generation']['implementation_sha256'] = '0'*64
    with pytest.raises(ValueError, match='implementation changed'):
        worker.execute(request, client_factory=Client)
    assert not Path(request['output_dir']).exists()


@pytest.mark.parametrize('preview', [None, 2])
def test_cpu_checker_cli_roundtrip_and_error(execution, tmp_path, preview):
    request, _, _ = execution
    worker.execute(request, client_factory=Client)
    import os
    import subprocess
    import sys
    expected = tmp_path/'expected.json'; expected.write_text(json.dumps({'attempt_id': 'attempt-1'}))
    output = tmp_path/'check.json'
    process = subprocess.run([sys.executable, '-m', 'local_platform.model_generation.dataset',
        '--directory', request['output_dir'], '--expected', str(expected), '--output', str(output),
        *([] if preview is None else ['--preview-frame', str(preview)])],
        env=dict(os.environ, CUDA_VISIBLE_DEVICES='', OPENBLAS_NUM_THREADS='1'), timeout=15, capture_output=True)
    assert process.returncode == 0, process.stderr.decode()
    value = json.loads(output.read_text())['result']
    assert value['status'] == 'COMPLETE'
    if preview is not None:
        assert value['preview']['frame'] == preview and value['preview']['agentview_png_base64']
    else:
        assert 'preview' not in value


def test_interrupted_attempt_is_not_reopened_and_fresh_attempt_is_independent(execution):
    request, _, _ = execution
    from local_platform.model_generation.recorder import RolloutRecorder
    recorder = RolloutRecorder(request)
    runtime = Runtime()
    recorder.begin(runtime.policy_observation(), runtime.integration_state(), runtime.observation())
    recorder.close()  # Durable state left by interruption before any result/manifest.
    with pytest.raises(ValueError, match='missing'):
        dataset.validate_rollout(request['output_dir'])
    with pytest.raises(FileExistsError):
        worker.execute(request, client_factory=Client)
    resumed = dict(request, output_dir=request['output_dir']+'-retry',
                   model_generation=dict(request['model_generation'], attempt_id='attempt-2'))
    result = worker.execute(resumed, client_factory=Client)
    assert result['model_rollout']['attempt_id'] == 'attempt-2'
    assert Path(request['output_dir'], 'rollout/frame-000000.npz').is_file()


def test_valid_file_hashes_do_not_allow_relabelled_model_observations(execution):
    request, _, _ = execution
    worker.execute(request, client_factory=Client)
    root = Path(request['output_dir'])
    first, second = root/'rollout/frame-000000.npz', root/'rollout/frame-000001.npz'
    first.write_bytes(second.read_bytes())
    path = root/'rollout/manifest.json'; manifest = json.loads(path.read_bytes())
    manifest['files'] = [dataset.file_info(root, item['path'], item['format']) for item in manifest['files']]
    path.write_bytes(dataset.encoded(manifest))
    with pytest.raises(ValueError, match='model input'):
        dataset.validate_rollout(root)


@pytest.mark.parametrize('field,value', [('physics_steps', 500), ('simulation_time_seconds', 5.)])
def test_control_time_misalignment_is_rejected_even_with_updated_hashes(execution, field, value):
    request, _, _ = execution
    worker.execute(request, client_factory=Client)
    root = Path(request['output_dir'])
    path = root/'rollout/transitions.jsonl'
    rows = [json.loads(line) for line in path.read_bytes().splitlines()]
    rows[0][field] = value
    path.write_bytes(b''.join(dataset.encoded(row)+b'\n' for row in rows))
    manifest_path = root/'rollout/manifest.json'
    manifest = json.loads(manifest_path.read_bytes())
    manifest['files'] = [dataset.file_info(root, item['path'], item['format']) for item in manifest['files']]
    manifest_path.write_bytes(dataset.encoded(manifest))
    with pytest.raises(ValueError, match='timing'):
        dataset.validate_rollout(root)


def test_preview_reverses_model_orientation_for_both_native_cameras(execution, monkeypatch):
    import base64
    import io
    from PIL import Image
    original = Runtime.policy_observation
    def asymmetric(self):
        observation = original(self)
        observation['agentview_image'][0, 0] = [240, 20, 10]
        observation['robot0_eye_in_hand_image'][0, 0] = [10, 20, 240]
        return observation
    monkeypatch.setattr(Runtime, 'policy_observation', asymmetric)
    request, _, _ = execution
    worker.execute(request, client_factory=Client)
    for index in (0, 1, 3):
        value = dataset.preview_frame(request['output_dir'], index, {'attempt_id': 'attempt-1'})
        preview = value['preview']
        assert preview['frame'] == index and preview['display_orientation'] == 'native_top_left_rgb'
        assert preview['stored_orientation'] == 'model_input_rotated_180'
        arrays = dataset.read_frame(request['output_dir'], f'rollout/frame-{index:06d}.npz')
        for key, image_key in [('agentview_png_base64', 'agentview_image'), ('wrist_png_base64', 'robot0_eye_in_hand_image')]:
            png = base64.b64decode(preview[key])
            assert len(png) <= 256*1024
            pixels = np.asarray(Image.open(io.BytesIO(png)))
            np.testing.assert_array_equal(pixels, arrays[image_key][::-1, ::-1])
        assert len(dataset.encoded({'ok': True, 'result': value})) <= 1024**2


@pytest.mark.parametrize('index', [-1, 4])
def test_preview_cli_rejects_out_of_range_frames_with_bounded_error(execution, tmp_path, index):
    import os
    import subprocess
    import sys
    request, _, _ = execution
    worker.execute(request, client_factory=Client)
    expected = tmp_path/'expected.json'; expected.write_text(json.dumps({'attempt_id': 'attempt-1'}))
    output = tmp_path/'preview.json'
    result = subprocess.run([sys.executable, '-m', 'local_platform.model_generation.dataset',
        '--directory', request['output_dir'], '--expected', str(expected), '--output', str(output),
        '--preview-frame', str(index)], env=dict(os.environ, CUDA_VISIBLE_DEVICES='', OPENBLAS_NUM_THREADS='1'),
        timeout=15, capture_output=True)
    assert result.returncode == 1
    value = json.loads(output.read_bytes())
    assert value['ok'] is False and 'Preview frame' in value['error']
    assert len(output.read_bytes()) < 1024


def test_preview_requires_full_binding_and_all_frames_unchanged(execution):
    request, _, _ = execution
    worker.execute(request, client_factory=Client)
    with pytest.raises(ValueError, match='expected identity'):
        dataset.preview_frame(request['output_dir'], 0, {'model_id': 'different-model'})
    path = Path(request['output_dir'], 'rollout/frame-000003.npz')
    payload = path.read_bytes(); path.write_bytes(payload[:-1]+bytes([payload[-1]^1]))
    with pytest.raises(ValueError, match='checksum'):
        dataset.preview_frame(request['output_dir'], 0)
