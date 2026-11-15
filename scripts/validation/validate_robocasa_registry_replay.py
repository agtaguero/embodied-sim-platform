#!/usr/bin/env python3
"""Independent command/state readback; native success is recorded, not recomputed."""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))


def audit_trajectory(arrays, metadata, count):
    """Cross-check recorded physical clocks and flags, without a simulator."""
    import numpy as np
    if any(len(v) != count+1 for k, v in arrays.items() if k.startswith(('obs__', 'state__'))):
        raise ValueError('Incomplete T+1 source trajectory')
    expected_time = np.arange(count+1, dtype=np.int64)*50000000
    if not np.array_equal(arrays['sim_time_ns'], expected_time):
        raise ValueError('Replay timing does not record one 20 Hz call per source command')
    physical = arrays['state__mujoco_flattened']
    if (physical.ndim != 2 or physical.shape[0] != count+1 or physical.shape[1] < 1
            or not np.isfinite(physical).all()
            or not np.allclose(physical[:, 0]-physical[0, 0], expected_time/1e9, rtol=0, atol=1e-8)):
        raise ValueError('Recorded MuJoCo physical clock differs from trajectory timestamps')
    success, done = arrays['state__native_success'], arrays['state__native_done']
    if (success.dtype != np.bool_ or done.dtype != np.bool_
            or success.shape != (count+1,) or done.shape != (count+1,)
            or success[0] or not success[-1] or done.any()):
        raise ValueError('Recorded native success/done flags differ from the finite replay contract')
    first_success = int(np.flatnonzero(success)[0])
    if metadata['quality'].get('first_success_step') != first_success:
        raise ValueError('First native success metadata differs from recorded state flags')
    for camera in ('robot0_agentview_left', 'robot0_eye_in_hand'):
        rgb = arrays['obs__rgb_'+camera]
        if (rgb.dtype != np.uint8 or rgb.shape != (count+1, 128, 128, 3)
                or not int(np.ptp(rgb[0])) or not np.any(rgb != rgb[0])):
            raise ValueError('Recorded native RGB camera is incomplete, constant or unchanged')
    return first_success


def audit(directory):
    import numpy as np
    import pyarrow.parquet as pq
    from local_platform.data_assets.dataset import iter_episodes, read_manifest
    from local_platform.generation.robocasa_registry_sources import source_identity
    manifest = read_manifest(directory)
    fixed = manifest['execution']['official_source']
    current = source_identity(fixed['source']['id'],manifest['execution']['runtime_root'],fresh=True)
    if current != fixed or not manifest.get('native_success_verified') or manifest['status'] != 'READY':
        raise ValueError('Audit requires the exact source and READY native-success dataset')
    source, seen, results = current['source'], set(), []
    base = Path(current['directory'])/'data'
    for metadata,arrays in iter_episodes(directory,manifest):
        provenance=metadata['provenance'];key=provenance['source_episode']
        number=int(key.removeprefix('episode_'))
        if key in seen or provenance['source_sha256'] != source['sha256']:
            raise ValueError('Repeated or incorrectly bound source episode')
        column=pq.read_table(base/'data/chunk-000'/f'episode_{number:06d}.parquet',columns=['action'])['action'].combine_chunks()
        raw=np.asarray(column.values.to_numpy(zero_copy_only=False)).reshape(len(column),12)
        expected=np.empty_like(raw)
        expected[:,:3]=raw[:,5:8];expected[:,3:6]=raw[:,8:11];expected[:,6]=raw[:,11]
        expected[:,7:11]=raw[:,:4];expected[:,11]=raw[:,4]
        for name,value in (('command__source_lerobot_action',raw),('command__environment_action',expected)):
            if arrays[name].dtype != value.dtype or not np.array_equal(arrays[name],value):
                raise ValueError('Published full source commands or native permutation differ')
        with np.load(base/'extras'/key/'states.npz',allow_pickle=False) as value:
            initial=value['states'][0]
        if not np.array_equal(arrays['state__mujoco_flattened'][0],initial):
            raise ValueError('Published initial physical state differs from source')
        if (arrays['state__native_success'][0] or not arrays['state__native_success'][-1]
                or not metadata['quality'].get('all_source_commands_executed')
                or provenance.get('state_restorations') != 1
                or provenance.get('state_forcing_after_initialization') is not False):
            raise ValueError('Native full-trajectory success/initialization contract differs')
        ep_meta=json.loads((base/'extras'/key/'ep_meta.json').read_text())
        if (provenance.get('fixture_refs') != ep_meta['fixture_refs']
                or provenance.get('source_episode_metadata_sha256') != hashlib.sha256((base/'extras'/key/'ep_meta.json').read_bytes()).hexdigest()
                or provenance.get('bootstrap_assets_sha256') != source['bootstrap_assets_sha256']
                or metadata['quality'].get('native_success_definition') != source['native_success_definition']):
            raise ValueError('Recorded native fixture or selected bootstrap binding differs')
        count=len(raw)
        first_success = audit_trajectory(arrays, metadata, count)
        family='source-'+hashlib.sha256(f"official-source-v1:{source['sha256']}:{source['task_id']}:{key}".encode()).hexdigest()
        if metadata['source_family_id']!=family or metadata['split']!=manifest['split']:
            raise ValueError('Original source family or split differs')
        renderer=provenance['renderer']
        if 'llvmpipe' not in renderer['renderer'].lower() or renderer['vendor']!='Mesa':
            raise ValueError('Actual source replay renderer is not software Mesa')
        seen.add(key)
        results.append(dict(candidate_id=metadata['candidate_id'],source_episode=key,source_family_id=family,
                            steps=count,original_action_dtype=str(raw.dtype),initial_state_exact=True,
                            final_native_success=True,first_native_success_step=first_success))
    if not results or len(results)!=manifest['accepted_episodes']:
        raise ValueError('Audit does not cover all accepted episodes')
    return dict(schema_version='robocasa-registry-replay-audit.v1',status='passed',dataset_sha256=manifest['sha256'],
                source_sha256=source['sha256'],source_manifest_sha256=current['manifest_sha256'],episodes=results,
                bootstrap_assets_sha256=source['bootstrap_assets_sha256'],native_success_definition=source['native_success_definition'],
                exact_original_commands=sum(v['steps'] for v in results),full_source_execution=True,
                source_families_and_split='passed',t_plus_one_contract='passed',software_rendering='passed',
                physical_clock_readback='passed',native_flags_readback='passed',rgb_readback='passed',
                audit_scope='Independent original-command, initial-state and recorded-trajectory readback',
                native_success_evidence='Frozen native worker predicate; this audit does not recompute final-state physics')


def main():
    from local_platform.data_assets.dataset import atomic_json
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('dataset_directory',type=Path)
    parser.add_argument('--report',type=Path,required=True)
    args=parser.parse_args();result=audit(args.dataset_directory);atomic_json(args.report,result)
    print(json.dumps(dict(status=result['status'],episodes=len(result['episodes']),
                          exact_original_commands=result['exact_original_commands'])))


if __name__=='__main__':main()
