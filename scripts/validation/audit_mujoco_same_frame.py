#!/usr/bin/env python3
"""Audit saved MuJoCo frames using independent CPU FK and command replay.

Uses the reviewed model specifications, never the engine state/frame methods.
Does not render, invoke a planner after reset, or write the source dataset.
"""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import sys

import numpy as np

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))


def audit(report_path):
    import mujoco
    from local_platform.generation.dataset import iter_episodes, read_episode, read_manifest

    report = json.loads(report_path.read_text())
    assert report.get('status') == 'passed', 'Audit requires a successful native validation report'
    directory = Path(report['data_directory'])
    dataset = directory / 'datasets' / report['dataset_id']
    manifest = read_manifest(dataset)
    assert manifest['status'] == 'READY' and manifest['episodes'], 'Audit requires a nonempty READY dataset'
    spec = json.loads((directory / 'generation/outputs' / report['generation_id'] / 'spec.json').read_text())
    assert manifest['sha256'] == report['dataset_sha256']
    assert len(manifest['episodes']) == report['accepted_episodes'] == spec['request']['target_episodes']
    assert report['plan_sha256'] == spec['sha256']
    assert report['identity_sha256'] == spec['recipe']['identity_sha256']
    assert report['worker_code_sha256'] == spec['worker_code_sha256']
    assert report['execution']['code_sha256'] == spec['execution']['code_sha256']
    provider = spec['recipe']['provider']
    assert provider in {'portable_mujoco', 'maniskill_native_port_mujoco'}
    portable = provider == 'portable_mujoco'
    episodes = []
    for metadata, arrays in iter_episodes(dataset, manifest):
        provenance = metadata['provenance']
        settings = provenance['scene']
        steps = metadata['T']
        if portable:
            from local_platform.generation.portable.task import HOME, Kinematics, model_xml, retarget_targets, script_targets
            start = script_targets(settings)[0]
            if spec['recipe']['method'] == 'DEMO_AUGMENT':
                source = spec['source']
                source_manifest = read_manifest(source['directory'])
                assert source_manifest['sha256'] == source['manifest']['sha256']
                entry = next(item for item in source_manifest['episodes']
                             if item['sha256'] == provenance['source_episode_sha256'])
                original, source_arrays = read_episode(source['directory'], entry['path'])
                assert metadata['split'] == original['split']
                assert metadata['source_family_id'] == original['source_family_id']
                start = retarget_targets(source_arrays['state__tcp_position_m'][:1],
                                         original['provenance']['scene'], settings)[0]
                expected_targets = retarget_targets(source_arrays['command__ee_target_world_m'],
                                                   original['provenance']['scene'], settings)
                np.testing.assert_allclose(arrays['command__ee_target_world_m'], expected_targets, atol=1e-7, rtol=0)
            initial_q = Kinematics(settings).solve(start, HOME, iterations=250)
            model = mujoco.MjModel.from_xml_string(model_xml(settings))
            nq, substeps, settling, dt = 7, 12, 120, 1/240
            q_key, v_key = 'obs__joint_position_rad', 'obs__joint_velocity_rad_s'
            tcp_key, rgb_key = 'state__tcp_position_m', 'obs__rgb_overview'
            drives = arrays['command__joint_position_target_rad']
            assert drives.dtype == np.float64 and arrays[q_key].dtype == np.float64
            replay_tolerance = fk_tolerance = 1e-10
        else:
            from local_platform.generation.native_ports.task import model_xml
            execution = spec['execution']
            model = mujoco.MjModel.from_xml_string(model_xml(execution['native_port_asset_root'], settings,
                                                           execution['native_port_asset_sha256']))
            initial_q = np.asarray(settings['initial_qpos'])
            nq, substeps, settling, dt = 9, 5, 0, .01
            q_key, v_key = 'obs__qpos', 'obs__qvel'
            tcp_key, rgb_key = 'state__tcp_position_world_m', 'obs__rgb_base_camera'
            drives = arrays['command__joint_drive_target']
            raw = arrays['command__environment_action']
            fingers = (np.clip(raw[:, 7], -1, 1)+1)*.025-.01
            np.testing.assert_array_equal(drives, np.c_[raw[:, :7], fingers, fingers])
            replay_tolerance = fk_tolerance = 1e-10
        data, fk = mujoco.MjData(model), mujoco.MjData(model)
        data.qpos[:nq], data.ctrl[:] = initial_q, initial_q
        mujoco.mj_forward(model, data)
        for _ in range(settling):
            mujoco.mj_step(model, data)
        mujoco.mj_forward(model, data)
        origin = data.time
        cube = model.body('cube').id
        tcp = model.site('tcp').id if portable else model.body('panda_hand_tcp').id
        cube_q = model.jnt_qposadr[model.body_jntadr[cube]]
        maxima = {'tcp_fk_m': 0., 'qpos_replay': 0., 'qvel_replay': 0., 'cube_pose_replay': 0., 'cube_velocity_replay': 0.}
        assert len(drives) == steps and provenance['physics_steps'] == steps*substeps
        assert provenance['render_physics_steps'] == 0
        np.testing.assert_array_equal(arrays['sim_time_ns'], np.arange(steps+1)*50_000_000)
        for index in range(steps+1):
            if index:
                data.ctrl[:] = drives[index-1]
                for _ in range(substeps):
                    mujoco.mj_step(model, data)
                mujoco.mj_forward(model, data)
            assert abs(data.time-origin-index*.05) < 1e-9
            # FK uses the saved measured joint state, not the replayed state.
            fk.qpos[:nq] = arrays[q_key][index]
            mujoco.mj_forward(model, fk)
            tcp_position = fk.site_xpos[tcp] if portable else fk.xpos[tcp]
            cube_pose = (np.r_[arrays['state__cube_position_m'][index], arrays['state__cube_quaternion_wxyz'][index]]
                         if portable else arrays['state__cube_pose_world_wxyz'][index])
            recorded_velocity = arrays['state__cube_velocity_m_s' if portable else 'state__cube_velocity'][index]
            pairs = {'tcp_fk_m': (arrays[tcp_key][index], tcp_position),
                     'qpos_replay': (arrays[q_key][index], data.qpos[:nq]),
                     'qvel_replay': (arrays[v_key][index], data.qvel[:nq]),
                     'cube_pose_replay': (cube_pose, data.qpos[cube_q:cube_q+7]),
                     'cube_velocity_replay': (recorded_velocity, data.qvel[nq:nq+(3 if portable else 6)])}
            for name, (actual, expected) in pairs.items():
                error = float(np.max(np.abs(actual-expected)))
                maxima[name] = max(maxima[name], error)
                tolerance = fk_tolerance if name == 'tcp_fk_m' else replay_tolerance
                assert error <= tolerance, f'{metadata["candidate_id"]} frame {index} {name}: {error} > {tolerance}'
        assert 'llvmpipe' in provenance['render_device'].lower()
        rgb = arrays[rgb_key]
        resolution = (120, 160) if portable else (128, 128)
        assert rgb.dtype == np.uint8 and rgb.shape == (steps+1, *resolution, 3)
        assert all(frame.std() > 1 for frame in rgb) and not np.array_equal(rgb[0], rgb[-1])
        cubes = arrays['state__cube_position_m'] if portable else arrays['state__cube_pose_world_wxyz'][:, :3]
        distance = np.linalg.norm(cubes[:, :2]-np.asarray(settings['goal_position_m'])[:2], axis=1)
        np.testing.assert_allclose(arrays['rewards'], -distance[1:], atol=2e-7, rtol=0)
        if portable:
            succeeded = (distance[-1] <= .035 and np.linalg.norm(cubes[-1, :2]-cubes[0, :2]) >= .09
                         and abs(cubes[-1, 2]-.025) <= .025
                         and np.linalg.norm(arrays['state__cube_velocity_m_s'][-1]) < .12)
        else:
            success = (distance < .1) & (cubes[:, 2] < .025)
            assert not success[:-1].any()
            succeeded = success[-1]
        assert succeeded and metadata['quality']['native_success']
        assert arrays['terminated'][-1] and not arrays['terminated'][:-1].any() and not arrays['truncated'].any()
        episodes.append({'episode_sha256': metadata['sha256'], 'steps': steps, 'physics_steps': steps*substeps,
                         'rgb_frames': len(rgb), 'maximum_errors': maxima, 'native_predicate': 'passed',
                         'renderer': provenance['render_device']})
    return {'status': 'passed', 'audit_code_sha256': hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
            'report_sha256': hashlib.sha256(report_path.read_bytes()).hexdigest(),
            'dataset_sha256': manifest['sha256'], 'recipe_sha256': report['identity_sha256'],
            'provider_sha256': report['execution']['code_sha256'], 'worker_sha256': report['worker_code_sha256'],
            'accepted_episodes': len(episodes), 'commands': sum(item['steps'] for item in episodes),
            'physics_steps': sum(item['physics_steps'] for item in episodes),
            'rgb_frames': sum(item['rgb_frames'] for item in episodes), 'episodes': episodes,
            'method': 'Independent measured-joint FK and direct mj_step command replay with post-step mj_forward; no engine frame/state methods or renderer',
            'limitations': ['Model specification and installed MuJoCo are shared with the generator.',
                            'Both MuJoCo bindings retain native float64 commands/states; independent FK and command replay use a 1e-10 bound.',
                            'RGB pixels are read back and checked, not independently rerendered.']}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--report', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    if args.output.exists():
        parser.error('Use a new audit output; historical evidence is immutable')
    try:
        result = audit(args.report)
    except Exception as exc:
        result = {'status': 'failed', 'report': str(args.report), 'error': f'{type(exc).__name__}: {exc}'}
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(result, indent=2, sort_keys=True)+'\n')
    print(json.dumps({k: v for k, v in result.items() if k != 'episodes'}), flush=True)
    return 0 if result['status'] == 'passed' else 1


if __name__ == '__main__':
    raise SystemExit(main())
