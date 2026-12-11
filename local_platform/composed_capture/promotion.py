"""Promote the worker-verified recording under its capture lease."""
from contextlib import nullcontext
import logging
from pathlib import Path
import shutil
import tempfile

from local_platform.data_assets.dataset import read_json
from local_platform.data_assets.manifest import read_manifest
from local_platform.native.content import digest, file_digest, safe_path
from local_platform.native.serde import now
from local_platform.native.worker_identity import worker_code_identity
from .publication import EPISODE_PATH

ARRAY_PATH = 'episodes/capture-episode.npz'


def checked_publication(directory, summary):
    manifest = read_manifest(directory)
    source = summary['source']
    expected = {'id': 'dataset-' + summary['id'], 'capture_id': summary['id'], 'status': 'READY',
                'capture_code_sha256': summary['capture_code_sha256'], 'source': source,
                'quality_origin': 'native_teleoperation', 'native_success_verified': True,
                'accepted_episodes': 1, 'split': 'TRAIN', 'device': 'keyboard_mouse'}
    if (source['instance'] != summary['request']['instance']
            or any(manifest.get(k) != v for k, v in expected.items())):
        raise ValueError('Sealed dataset belongs to a different capture')
    entry = manifest['episodes'][0]
    index = read_json(safe_path(directory, EPISODE_PATH))
    if not isinstance(index, dict):
        raise ValueError('Published capture episode index must be a JSON object')
    checksum = digest({k: v for k, v in index.items() if k != 'sha256'})
    blob = safe_path(directory, ARRAY_PATH)
    quality = index['quality']
    if (entry['path'] != EPISODE_PATH or index['array_file'] != ARRAY_PATH
            or entry['sha256'] != checksum or index['sha256'] != checksum
            or entry['T'] != index['T'] or index['split'] != entry['split'] or entry['split'] != 'TRAIN'
            or index['source_family_id'] != entry['source_family_id']
            or entry['source_family_id'] != 'source-' + source['instance']['content_sha256']
            or index['task_id'] != manifest['task_id'] or index['provenance']['source'] != source
            or quality['accepted'] is not True or quality['native_success'] is not True
            or blob.stat().st_size != index['size_bytes'] or file_digest(blob) != index['array_sha256']):
        raise ValueError('Sealed episode differs from its published index or source')
    return manifest, quality


def promote_candidate(service, record, path):
    service._assert_current(record)
    summary, generation = record['summary'], service.generation
    if path != EPISODE_PATH or worker_code_identity('local_platform.composed_capture.worker') != summary['capture_code_sha256']:
        raise ValueError('Capture episode or worker identity changed')
    verified = record.get('sealed_attempt')
    if record.get('remote_capture'):
        from local_platform.generation.composed_capture_cluster import ROUTE
        profile = service.manager.cluster_execution.profile_for('capture', route=ROUTE)
        envelope = verified.handle.attempt['envelope']
        if profile.image != envelope['image_digest'] or profile.sha256 != envelope['profile_sha256']:
            raise ValueError('Capture image or resource profile changed before publication')
        verified.assert_current()
    dataset_id = 'dataset-' + summary['id']
    sealed = record['directory'] / 'output' / 'sealed' / dataset_id
    generation.datasets.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='.composed-', dir=generation.datasets) as temporary:
        stage = Path(temporary) / dataset_id
        (stage / 'episodes').mkdir(parents=True)
        for relative in ('manifest.json', EPISODE_PATH, ARRAY_PATH):
            shutil.copyfile(safe_path(sealed, relative), safe_path(stage, relative))
        manifest, quality = checked_publication(stage, summary)
        fingerprint = manifest['recording_sha256']
        if (manifest['sha256'] != record['manifest_sha256'] or fingerprint != record['recording_sha256']
                or quality != record['finish_quality']):
            raise ValueError('Publication differs from the live worker receipt')
        family = manifest['episodes'][0]['source_family_id']
        with service._end_guard(record):
            service._assert_current(record)
            with generation.lock:
                additions = {family: 'TRAIN', 'source-' + fingerprint: 'TRAIN'}
                aliases = generation._merge_aliases({fingerprint: family})
                destination = generation.datasets / dataset_id
                if destination.exists() and checked_publication(destination, summary)[0] != manifest:
                    raise ValueError('Existing dataset differs from this capture')
                with verified.handle.executor.store.lock if verified is not None else nullcontext():
                    service._assert_current(record)
                    if verified is not None:
                        verified.assert_current()
                    if generation.dataset_assets is not None:
                        generation.dataset_assets.reserve_families(additions)
                    families = generation._merge_families(additions)
                    generation.records.write(generation.root / 'source-families.json', families)
                    generation.records.write(generation.root / 'source-family-aliases.json', aliases)
                    if not destination.exists():
                        stage.rename(destination)
                    if verified and getattr(generation, "domain_files", None) is not None:
                        verified.bind_published_tree("capture/sealed/" + dataset_id, destination, generation.domain_files)
                    service._publication_committed(record, manifest)
        generation._link_dataset(manifest)
        return manifest


def recovered_demonstration(generation, summary):
    # Atomic promotion can survive a stop between directory rename and session.json.
    if generation is None or summary.get('mode') != 'keyboard_control':
        return None
    destination = generation.datasets / ('dataset-' + summary['id'])
    if not destination.is_dir():
        return None
    try:
        manifest, quality = checked_publication(destination, summary)
    except (FileNotFoundError, ValueError, KeyError, TypeError, IndexError) as exc:
        logging.getLogger(__name__).warning('Composed capture %s recovery failed: %s', summary['id'], exc)
        return {'status': 'failed', 'reason': 'publication_recovery_failed', 'ended_at': now()}
    generation._link_dataset(manifest)
    return {'status': 'saved', 'reason': 'operator_finished', 'dataset_id': manifest['id'],
            'steps': quality['steps'], 'quality': quality, 'ended_at': now()}
