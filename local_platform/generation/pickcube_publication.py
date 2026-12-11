"""Bind a verified PickCube recording and its promoted bytes to one capture session."""
import logging

import numpy as np

from local_platform.data_assets.dataset import atomic_json, read_json
from local_platform.data_assets.manifest import read_manifest
from local_platform.native.content import digest, file_digest, safe_path
from local_platform.native.serde import now

RECEIPT_FILE = 'finish-receipt.json'


def is_pickcube(spec):
    recipe = spec.get('recipe', {})
    return recipe.get('capture_backend') == 'maniskill' and recipe.get('task_id') == 'PickCube-v1'


def verify_recording(spec, metadata, arrays, receipt, fingerprint):
    request, recipe = spec['request'], spec['recipe']
    provenance, quality = metadata['provenance'], metadata['quality']
    expected = {'capture_id': spec['id'], 'capture_code_sha256': spec['capture_code_sha256'],
                'recipe_identity_sha256': recipe['identity_sha256'], 'seed': request['seed'],
                'device': request['device'], 'reset_count': 1, 'task_expert_executed': False}
    if (any(provenance.get(k) != v for k, v in expected.items())
            or metadata['task_id'] != recipe['task_id'] or metadata['split'] != request['split']):
        raise ValueError('PickCube episode belongs to a different session, seed or task')
    if (not isinstance(receipt, dict) or receipt.get('episode_sha256') != metadata['sha256']
            or receipt.get('recording_sha256') != fingerprint or receipt.get('quality') != quality):
        raise ValueError('PickCube readback differs from the live recording')
    success = arrays['state__success']
    placed, static = arrays['state__is_obj_placed'], arrays['state__is_robot_static']
    if (quality.get('accepted') is not True or quality.get('native_success') is not True
            or quality['steps'] != metadata['T'] or success.dtype != np.bool_
            or success.size != metadata['T'] + 1 or success[0].item() or not success[-1].item()
            or not np.array_equal(success, np.logical_and(placed, static))):
        raise ValueError('PickCube recording differs from the native placement and static-arm result')
    return {'recording_sha256': fingerprint, 'source_episode_sha256': metadata['sha256'],
            'seed': request['seed'], 'recipe_identity_sha256': recipe['identity_sha256']}


def journal_publication(directory, spec, receipt, published_index_sha256):
    # Written only under the terminal guard, after native readback and before
    # rename. The normalized index binds the compressed bytes installed by this
    # publisher, even if the worker and publisher used different compressors.
    atomic_json(directory / RECEIPT_FILE, {'schema': 'pickcube-finish-receipt.v1',
        'spec_sha256': digest(spec), 'worker': receipt, 'published_index_sha256': published_index_sha256})


def clear_linked_receipt(generation, directory, manifest):
    if generation.dataset_assets is None or generation._dataset_binding(manifest).get('data_asset_binding'):
        (directory / RECEIPT_FILE).unlink(missing_ok=True)


def _checked_promotion(destination, directory, saved):
    spec = read_json(directory / 'spec.json')
    journal = read_json(directory / RECEIPT_FILE)
    if (not is_pickcube(spec) or spec['id'] != directory.name or spec['id'] != saved['id']
            or spec['request'] != saved['request'] or spec['request']['recipe_id'] != spec['recipe']['id']
            or spec['capture_code_sha256'] != saved['capture_code_sha256']
            or journal['schema'] != 'pickcube-finish-receipt.v1' or journal['spec_sha256'] != digest(spec)):
        raise ValueError('Saved PickCube capture specification differs from the private receipt')
    recipe, request = spec['recipe'], spec['request']
    receipt, manifest = journal['worker'], read_manifest(destination)
    quality = receipt['quality']
    expected = {'id': destination.name, 'capture_id': spec['id'], 'task_id': recipe['task_id'],
                'recipe_id': recipe['id'], 'recipe_identity_sha256': recipe['identity_sha256'],
                'capture_code_sha256': spec['capture_code_sha256'], 'execution': recipe['execution'],
                'seed': request['seed'], 'device': request['device'], 'split': request['split'],
                'recording_sha256': receipt['recording_sha256'], 'source_episode_sha256': receipt['episode_sha256'],
                'status': 'READY', 'quality_origin': 'native_teleoperation', 'accepted_episodes': 1}
    if (any(manifest.get(k) != v for k, v in expected.items()) or manifest.get('format_verified') is not True
            or manifest.get('native_success_verified') is not True or quality['accepted'] is not True
            or quality['native_success'] is not True or quality['steps'] <= 0):
        raise ValueError('Promoted PickCube dataset differs from the finished native recording')
    entry, = manifest['episodes']
    if entry['path'] != 'episodes/capture-episode.json' or entry['sha256'] != journal['published_index_sha256']:
        raise ValueError('Published PickCube index differs from the verified index')
    index = read_json(safe_path(destination, entry['path']))
    if (index['sha256'] != entry['sha256'] or digest({k: v for k, v in index.items() if k != 'sha256'}) != entry['sha256']
            or index['quality'] != quality or index['T'] != quality['steps']
            or any(index[k] != entry[k] for k in ('T', 'candidate_id', 'source_family_id', 'split'))
            or index['array_file'] != 'episodes/capture-episode.npz'):
        raise ValueError('Published PickCube episode does not match the sealed recording')
    archive = safe_path(destination, index['array_file'])
    if (archive.stat().st_size != index['size_bytes'] or index['size_bytes'] > request['max_bytes']
            or file_digest(archive) != index['array_sha256']):
        raise ValueError('Published PickCube archive differs from the verified bytes')
    if saved['status'] == 'saved' and (saved.get('dataset_id') != manifest['id'] or saved.get('quality') != quality):
        raise ValueError('Saved capture summary belongs to a different publication')
    return manifest, quality


def recover_publication(service, session_path, saved):
    directory, generation = session_path.parent, service.generation
    if not (directory / RECEIPT_FILE).is_file():
        return False
    try:
        destination = safe_path(generation.datasets, 'dataset-' + directory.name)
        if not destination.is_dir():
            return False
        manifest, quality = _checked_promotion(destination, directory, saved)
    except (OSError, ValueError, TypeError, KeyError) as exc:
        logging.getLogger(__name__).warning('PickCube capture %s recovery failed: %s', directory.name, exc)
        if saved['status'] != 'saved':
            service._assert_owner()
            saved.update(status='failed', reason='publication_recovery_failed', ended_at=now())
            atomic_json(session_path, saved)
        return True
    service._assert_owner()
    if saved['status'] != 'saved':
        saved.update(status='saved', reason='operator_finished', ended_at=now(),
                     dataset_id=manifest['id'], quality=quality, steps=quality['steps'])
        atomic_json(session_path, saved)
    if generation.dataset_assets is not None and not generation._dataset_binding(manifest).get('data_asset_binding'):
        service._assert_owner()
        generation._link_dataset(manifest)
    service._assert_owner()
    clear_linked_receipt(generation, directory, manifest)
    return True
