"""Bounded CPU-only validation and materialization of frozen managed episodes."""
from __future__ import annotations

import argparse
import os
from pathlib import Path
import resource
import shutil

from local_platform.data_assets.dataset import MAX_BYTES, atomic_json, publish_dataset, read_episode, read_json, read_manifest, source_fingerprint, write_episode
from local_platform.native.content import canonical, digest

MAX_EPISODES = 256
MAX_INPUT_BYTES = 512 * 1024**2


def scan(request):
    parents = {item['version_id']: item for item in request['parents']}
    selected, groups, compatibility, read_cache, total_input = 0, {}, None, {}, 0
    families = {}
    def root(family):
        families.setdefault(family, family)
        while families[family] != family:
            family = families[family]
        return family
    for selection in request['selections']:
        parent = parents[selection['version_id']]
        directory = Path(request['dataset_root']) / parent['dataset_id']
        manifest = read_manifest(directory)
        if manifest['sha256'] != parent['manifest_sha256']:
            raise ValueError('父数据集清单已变化')
        entries = {entry['candidate_id']: entry for entry in manifest['episodes']}
        ids = selection.get('episode_ids') or list(entries)
        for candidate_id in ids:
            selected += 1
            if selected > MAX_EPISODES:
                raise ValueError('一次组合最多选择256条轨迹（包括重复选择）')
            if candidate_id not in entries:
                raise ValueError('选择的轨迹不属于冻结父版本')
            entry = entries[candidate_id]
            key = (parent['version_id'], candidate_id)
            # Cache metadata only. Each trajectory's arrays are released before the next read.
            metadata, arrays = read_episode(directory, entry['path'])
            if metadata['sha256'] != entry['sha256'] or metadata['candidate_id'] != candidate_id:
                raise ValueError('轨迹摘要与父清单不一致')
            if (metadata['quality'].get('native_success') is not True or metadata['quality'].get('accepted') is not True
                    or metadata['provenance'].get('external_quality_claim')):
                raise ValueError('组合只接受具有平台原生成功证据的轨迹')
            schema = {name: {'shape': list(value.shape[1:]), 'dtype': str(value.dtype)} for name, value in sorted(arrays.items())}
            current = {'task_id': metadata['task_id'], 'profile': metadata['profile'], 'split': metadata['split'], 'arrays': schema,
                       'native_task_reference': metadata['provenance'].get('resource_refs', {}).get('task'),
                       'native_task_identity_sha256': metadata['provenance'].get('task_identity_sha256')}
            if current['task_id'] != manifest['task_id'] or current['split'] != manifest['split']:
                raise ValueError('轨迹任务或划分与父清单不一致')
            if compatibility is not None and current != compatibility:
                raise ValueError('组合要求相同任务、profile、数组结构和 TRAIN/DEV/TEST 划分')
            compatibility = current
            if key not in read_cache:
                total_input += metadata['uncompressed_bytes']
                read_cache[key] = True
                if total_input > MAX_INPUT_BYTES:
                    raise ValueError('所选输入的解压总量超过512 MiB预算')
            fingerprint = source_fingerprint(metadata, arrays)
            family = metadata['source_family_id']
            ancestors = metadata['provenance'].get('composition', {}).get('sources', [])
            source_families = sorted({owner for ancestor in ancestors for owner in
                                      ancestor.get('source_family_ids', [ancestor['source_family_id']])} or {family})
            source = {'version_id': parent['version_id'], 'dataset_id': parent['dataset_id'],
                      'candidate_id': candidate_id, 'episode_sha256': metadata['sha256'],
                      'path': entry['path'], 'source_family_id': family, 'source_family_ids': source_families}
            if fingerprint not in groups:
                groups[fingerprint] = {'fingerprint': fingerprint, 'T': metadata['T'],
                                       'uncompressed_bytes': metadata['uncompressed_bytes'], 'sources': []}
            group = groups[fingerprint]
            for owner in source_families:
                families[root(owner)] = root(family)
            for prior in group['sources']:
                families[root(family)] = root(prior['source_family_id'])
            root(family)
            group['sources'].append(source)
            del arrays
        if read_manifest(directory) != manifest:
            raise ValueError('读取期间父清单发生变化')
    if not groups:
        raise ValueError('必须选择非空托管轨迹')
    result = {'schema_version': 'data-asset-composition-preview.v1', 'compatible': True,
              'name': request['name'], 'selections': request['selections'], 'parents': request['parents'],
              'selected_episodes': selected, 'unique_episodes': len(groups), 'duplicate_episodes': selected - len(groups),
              'independent_sources': len({root(family) for family in families}),
              'total_uncompressed_bytes': sum(item['uncompressed_bytes'] for item in groups.values()),
              'input_uncompressed_bytes': total_input, 'compatibility': compatibility, 'episodes': list(groups.values()),
              'budget': {'max_selected_episodes': MAX_EPISODES, 'max_input_bytes': MAX_INPUT_BYTES,
                         'max_output_bytes': MAX_BYTES, 'cpu_seconds': 90, 'wall_seconds': 120}}
    if len(canonical(result)) > 256 * 1024:
        raise ValueError('组合来源与预览描述超过256 KiB预算，请减少选择')
    result['preview_sha256'] = digest(result)
    return result


def materialize(request):
    preview = scan(request)
    if preview != request['preview']:
        raise ValueError('冻结预览与当前输入不一致，请重新预览')
    root = Path(request['output_root'])
    destination = root / request['dataset_id']
    if destination.exists():
        manifest = read_manifest(destination)
        if manifest.get('composition', {}).get('preview_sha256') != preview['preview_sha256']:
            raise ValueError('发布位置被另一组合占用')
        for entry in manifest['episodes']:
            read_episode(destination, entry['path'])
        return manifest
    staging = Path(request['staging'])
    # Interrupted CPU output is private to this operation; its frozen inputs are reread.
    if staging.exists():
        shutil.rmtree(staging)
    staging.mkdir(parents=True)
    paths = []
    try:
        for index, group in enumerate(preview['episodes']):
            source = group['sources'][0]
            metadata, arrays = read_episode(Path(request['dataset_root']) / source['dataset_id'], source['path'])
            if metadata['sha256'] != source['episode_sha256'] or source_fingerprint(metadata, arrays) != group['fingerprint']:
                raise ValueError('发布期间源轨迹发生变化')
            metadata = dict(metadata, provenance=dict(metadata['provenance'], composition={
                'operation_id': request['operation_id'], 'preview_sha256': preview['preview_sha256'],
                'fingerprint': group['fingerprint'], 'sources': group['sources']}))
            paths.append(write_episode(staging, f'composed-{index:06d}', arrays, metadata))
            del arrays
        manifest = {'id': request['dataset_id'], 'created_at': request['created_at'], 'status': 'READY',
                    'task_id': preview['compatibility']['task_id'], 'split': preview['compatibility']['split'],
                    'generation_id': None, 'recipe_id': None, 'provider': 'managed_dataset_composition',
                    'target_episodes': preview['unique_episodes'], 'format_verified': True,
                    'native_success_verified': True, 'quality_origin': 'inherited_verified_native_evidence',
                    'composition': {'operation_id': request['operation_id'], 'preview_sha256': preview['preview_sha256'],
                                    'parents': preview['parents'], 'episodes': preview['episodes'],
                                    'selected_episodes': preview['selected_episodes'],
                                    'duplicate_episodes': preview['duplicate_episodes'],
                                    'independent_sources': preview['independent_sources']}}
        return publish_dataset(staging, root, manifest, paths)
    finally:
        if staging.exists():
            shutil.rmtree(staging)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('request')
    parser.add_argument('response')
    args = parser.parse_args()
    # The supervised startup gate has already bound the execution identity.
    # Preserve the worker's graceful death signal against that actual parent.
    import ctypes
    import signal
    parent = os.getppid()
    if parent <= 1 or ctypes.CDLL(None).prctl(1, signal.SIGTERM, 0, 0, 0) != 0 or parent != os.getppid():
        raise RuntimeError('Composition supervisor has exited')
    resource.setrlimit(resource.RLIMIT_CPU, (90, 90))
    resource.setrlimit(resource.RLIMIT_AS, (2 * 1024**3, 2 * 1024**3))
    resource.setrlimit(resource.RLIMIT_FSIZE, (1024**3, 1024**3))
    request = read_json(args.request)
    try:
        result = materialize(request) if request.get('mode') == 'publish' else scan(request)
        atomic_json(args.response, {'ok': True, 'result': result})
    except Exception as exc:
        # Details are bounded and contain no server paths in public responses.
        atomic_json(args.response, {'ok': False, 'error': str(exc)[:500]})
        raise SystemExit(1)


if __name__ == '__main__':
    main()
