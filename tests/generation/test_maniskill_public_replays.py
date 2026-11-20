"""Coverage and recording contracts for released replay sources and IL derivatives."""
from collections import Counter
from pathlib import Path

import h5py
import numpy as np

from local_platform.generation.catalog import recipe_definitions
from local_platform.generation.maniskill_public_replay import frame_fields, prepare_episode_input
from local_platform.generation.maniskill_public_sources import bindings, recipes


def test_public_replay_catalog_preserves_sources_and_published_il_modes():
    records = [r for r, _ in recipes()]
    assert Counter((r['replay_preset']['kind'], r['replay_preset']['obs_mode']) for r in records) == {
        ('raw', 'rgb'): 18, ('il', 'rgb'): 7, ('il', 'state'): 6}
    catalog_ids = [r['id'] for r, _ in recipe_definitions()]
    assert all(catalog_ids.count(r['id']) == 1 for r in records)
    for source in bindings():
        member = Path(source['files']['trajectory.h5']['member'])
        assert member.parts[:2] == (source['task_id'], source['demonstration_type'])
        assert Path(source['files']['trajectory.json']['member']) == member.with_suffix('.json')
    assert {r['replay_preset']['obs_mode']: (r['control_mode'], r['replay_preset']['reference_num_envs'])
            for r in records if r['task_id'] == 'PushT-v1' and r['replay_preset']['use_env_states']} == {
        'state': ('pd_ee_delta_pose', 1024), 'rgb': ('pd_ee_delta_pos', 256)}


def test_official_recorded_state_and_rgb_are_time_major(tmp_path):
    with h5py.File(tmp_path/'official.h5', 'w') as h:
        g = h.create_group('traj_0')
        state = np.arange(12, dtype=np.float32).reshape(3, 4)
        g['obs'] = state
        for i in range(129):
            g[f'env_states/actors/ink_{i:03}'] = np.full((3, 13), i, np.float32)
        fields, names = frame_fields(g, 2)
        np.testing.assert_array_equal(fields['obs__policy_state'], state)
        assert names[12] == 'ink_012'
        assert fields['state__actors_packed'].shape == (3, 129, 13)
        assert np.all(fields['state__actors_packed'][:, 12] == 12)
        del g['obs']
        pixels = np.arange(3*2*2*3, dtype=np.uint8).reshape(3, 2, 2, 3)
        g['obs/sensor_data/base_camera/rgb'] = pixels
        g['obs/agent/qpos'] = state
        fields, _ = frame_fields(g, 2)
        np.testing.assert_array_equal(fields['obs__rgb_base_camera'], pixels)
        np.testing.assert_array_equal(fields['obs__agent_qpos'], state)


def test_peg_singleton_actor_mapping_preserves_source_and_all_state_values(tmp_path):
    source = tmp_path/'original.h5'
    aliases = {'peg_0': 'peg', 'box_with_hole_0': 'box_with_hole'}
    with h5py.File(source, 'w') as h:
        for i, name in enumerate(aliases):
            h['traj_7/env_states/actors/'+name] = np.arange(39, dtype=np.float32).reshape(3, 13)+i
        h['traj_7/actions'] = np.ones((2, 8))
    replay = tmp_path/'replay.h5'
    prepare_episode_input(source, replay, {'key': 'traj_7', 'steps': 2}, aliases)
    with h5py.File(source) as raw, h5py.File(replay) as adapted:
        assert set(raw['traj_7/env_states/actors']) == set(aliases)
        assert set(adapted['traj_7/env_states/actors']) == set(aliases.values())
        for old, new in aliases.items():
            np.testing.assert_array_equal(raw['traj_7/env_states/actors/'+old][:],
                                          adapted['traj_7/env_states/actors/'+new][:])
        np.testing.assert_array_equal(raw['traj_7/actions'][:], adapted['traj_7/actions'][:])
