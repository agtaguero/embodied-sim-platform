"""Worker recording receipts bind PickCube publication to a seed and all transitions."""
from contextlib import contextmanager
from copy import deepcopy
import json
from types import SimpleNamespace

import numpy as np
import pytest

from local_platform.cluster_pod.capture_publication import run_publication
from local_platform.data_assets.dataset import iter_episodes, read_json, source_fingerprint, write_episode
from local_platform.generation.capture import code_identity


@pytest.mark.parametrize('fault', [None, 'motion', 'camera', 'seed', 'finish', 'predicate', 'missing_receipt'])
def test_pickcube_private_publication_checks_live_receipt(tmp_path, fault):
    recipe = {'id': 'maniskill.PickCube-v1.capture.v1', 'task_id': 'PickCube-v1',
              'capture_backend': 'maniskill', 'identity_sha256': 'fixture-recipe', 'execution': {'fixture': True}}
    code = code_identity(recipe)
    capture_id = 'cap-test'
    request = {'seed': 42, 'device': 'keyboard_mouse', 'max_bytes': 1024**2, 'split': 'DEV'}
    spec = {'schema': 'cluster-capture-spec.v1', 'id': capture_id, 'capture_code_sha256': code,
            'recipe': recipe, 'request': request}
    arrays = {'obs__rgb_base_camera': np.arange(54, dtype=np.uint8).reshape(3, 2, 3, 3),
              'command__environment_action': np.zeros((2, 4), np.float32),
              'rewards': np.arange(2), 'terminated': np.array([False, True]), 'truncated': np.array([False, False]),
              'sim_time_ns': np.arange(3, dtype=np.int64) * 50_000_000,
              'state__is_obj_placed': np.array([False, True, True]),
              'state__is_robot_static': np.array([True, False, True]), 'state__success': np.array([False, False, True])}
    quality = {'accepted': True, 'native_success': True, 'steps': 2}
    metadata = {'task_id': recipe['task_id'], 'split': 'DEV', 'profile': {'action_shape': [4]}, 'quality': quality,
                'provenance': {'capture_id': capture_id, 'capture_code_sha256': code, 'seed': 42,
                               'recipe_identity_sha256': recipe['identity_sha256'], 'device': 'keyboard_mouse',
                               'reset_count': 1, 'task_expert_executed': False}}
    receipt = {'recording_sha256': source_fingerprint(metadata, arrays), 'quality': deepcopy(quality)}
    if fault == 'motion':
        arrays['command__environment_action'][0, 3] = -1
    if fault == 'camera':
        arrays['obs__rgb_base_camera'][1, 0, 0, 0] += 1
    if fault == 'seed':
        metadata['provenance']['seed'] = 43
    if fault == 'finish':
        receipt['quality']['steps'] = 1
    if fault == 'predicate':
        arrays['state__is_robot_static'][-1] = False
        receipt['recording_sha256'] = source_fingerprint(metadata, arrays)
    source, output = tmp_path / 'candidate', tmp_path / 'output'
    path = write_episode(source, 'capture-episode', arrays, metadata)
    receipt['episode_sha256'] = read_json(source / path)['sha256']
    identity = {'image_digest': 'worker@sha256:' + 'a' * 64, 'profile_sha256': 'b' * 64}
    doc = {'schema': 'cluster-capture-publication.v1', 'cluster': identity, 'spec': spec,
           'episode_path': path, 'families': {}, 'aliases': {}, 'capture_attempt_id': 'attempt-1',
           'capture_artifacts_sha256': 'sealed-candidate', 'recording_receipt': receipt}
    if fault == 'missing_receipt':
        del doc['recording_receipt']
    document = tmp_path / 'publication.json'
    document.write_text(json.dumps(doc))
    output.mkdir()
    invocation = {'document': str(document), 'capture_directory': str(source)}
    context = SimpleNamespace(output=output, envelope=identity, check=lambda: None)
    if fault:
        with pytest.raises(ValueError):
            run_publication(invocation, context)
        assert not (output / 'datasets').exists()
    else:
        result = run_publication(invocation, context)
        manifest = result['manifest']
        assert manifest['seed'] == 42
        assert manifest['source_episode_sha256'] == receipt['episode_sha256']
        readback, data = next(iter_episodes(output / result['dataset_prefix']))
        assert manifest['recording_sha256'] == receipt['recording_sha256'] == source_fingerprint(readback, data)
        for key, value in arrays.items():
            np.testing.assert_array_equal(value, data[key])


def test_controller_checks_same_pickcube_recording_after_remote_normalization(tmp_path, monkeypatch):
    from unittest.mock import Mock
    from local_platform.generation import cluster_capture

    digest = 'd' * 64
    profile = SimpleNamespace(image='capture@sha256:' + 'a' * 64, sha256='b' * 64)
    proof = {'cleanup_complete': True, 'state': 'succeeded', 'result_sha256': 'preflight'}
    cluster = SimpleNamespace(profile_for=lambda *a, **kw: profile,
                              executor=SimpleNamespace(store=SimpleNamespace(get=lambda _: proof)))
    spec = {'id': 'cap-fixture', 'request': {'seed': 42}, 'capture_code_sha256': digest,
            'recipe': {'task_id': 'PickCube-v1', 'identity_sha256': 'qualified', 'execution': {}},
            'cluster': {'route': 'capture.maniskill', 'image_digest': profile.image,
                        'profile_sha256': profile.sha256, 'preflight_attempt_id': 'freeze',
                        'preflight_result_sha256': 'preflight'}}
    receipt = {'recording_sha256': digest, 'episode_sha256': digest, 'quality': {'accepted': True}}
    closed = []
    @contextmanager
    def pinned(name, result):
        try:
            yield result
        finally:
            closed.append(name)

    original = SimpleNamespace(assert_current=lambda: None, attempt={'attempt_id': 'capture'},
                               manifest={'sha256': 'captured-files'})
    record = {'spec': spec, 'recording_receipt': receipt, 'directory': tmp_path,
              'remote_capture': SimpleNamespace(handle=SimpleNamespace(wait=lambda **kw: pinned("capture", original)))}
    (tmp_path / 'output').mkdir()
    service = SimpleNamespace(manager=SimpleNamespace(cluster_execution=cluster), stop=Mock(),
                              generation=SimpleNamespace(_families=lambda: {}, _family_aliases=lambda: {}))
    manifest = {'id': 'dataset-cap-fixture', 'capture_id': 'cap-fixture', 'task_id': 'PickCube-v1',
                'execution': {}, 'capture_code_sha256': digest, 'recipe_identity_sha256': 'qualified', 'seed': 42,
                'source_episode_sha256': digest, 'recording_sha256': 'other-recording'}

    class Runner:
        def __init__(self, _):
            pass

        def run(self, *args, **kwargs):
            document = json.loads(kwargs['inputs']['publication.json'])
            assert document['recording_receipt'] == receipt
            return pinned('publication', SimpleNamespace(result={'manifest': manifest, 'capture_attempt_id': 'capture',
                                           'capture_artifacts_sha256': 'captured-files'}))

    monkeypatch.setattr(cluster_capture, 'RemoteWorkerRunner', Runner)
    with pytest.raises(ValueError, match='different frozen input'):
        cluster_capture.publish(service, record, 'episodes/capture-episode.json')
    assert closed == ['publication', 'capture']
