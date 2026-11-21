#!/usr/bin/env python3
"""Independent Portable capture protocol, saved-frame and direct MuJoCo audit.

No CaptureSession/MujocoEngine/state accessor or renderer is used. The reviewed
model XML and initial IK are shared inputs; dynamics and FK are recomputed from
raw MjData. This is automated protocol evidence, not hardware acceptance.
"""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path

import numpy as np

from local_platform.data_assets.dataset import atomic_json, iter_episodes, read_json, read_manifest, source_fingerprint
from local_platform.native.content import digest
from local_platform.generation.acceptance import MIN_FORMAL_EPISODES, admission_evidence_fields, validation_scope


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def require(condition, message):
    if not condition:
        raise ValueError(message)


def exact(actual, expected, name):
    actual, expected = np.asarray(actual), np.asarray(expected)
    require(actual.dtype == expected.dtype and actual.shape == expected.shape
            and actual.tobytes() == expected.tobytes(), name + ' changed numeric bytes')


def validate_batch_shape(batch, expected_count, *, allow_partial=False):
    require(expected_count in (2, 10, 20), 'Expected an independent 2, 10 or historical 20 episode batch')
    if allow_partial:
        require(expected_count >= MIN_FORMAL_EPISODES, 'Partial admission requires a formal target')
        require(batch.get('status') in {'passed', 'failed', 'partial', 'stopped_at_candidate_boundary',
                'wall_budget_before_next_candidate', 'byte_budget_before_next_candidate'}, 'Batch is not terminal')
        seeds, candidates = batch.get('seeds', []), batch.get('candidates', [])
        require(batch.get('target_episodes') == expected_count and len(seeds) == len(set(seeds)) == expected_count,
                'Batch target or planned seeds differ')
        require(len(candidates) <= expected_count and [c.get('seed') for c in candidates] == seeds[:len(candidates)],
                'Candidate seed order differs')
        selected = [c for c in candidates if c.get('dataset_path')]
        require(selected and len(selected) == batch.get('accepted_episodes'), 'Missing qualified successful candidates')
        require(all(c.get('passed') is True and c.get('returncode') == 0 for c in selected),
                'Qualified candidate did not pass')
        return selected
    require(batch.get('passed') is True and batch.get('status') == 'passed', 'Batch did not pass')
    require(batch.get('accepted_episodes') == batch.get('target_episodes') == expected_count,
            'Batch accepted/target counts differ')
    seeds, candidates = batch.get('seeds', []), batch.get('candidates', [])
    require(len(seeds) == len(candidates) == expected_count and len(set(seeds)) == expected_count,
            'Batch seeds/candidates are empty, duplicated or incomplete')
    require([c.get('seed') for c in candidates] == seeds, 'Candidate seed order differs')
    require(all(c.get('passed') is True and c.get('returncode') == 0 for c in candidates),
            'Batch includes a failed candidate')
    return candidates


def audit_transcript(report, arrays, initial_target):
    """Bind every serialized external request/response to its saved transition."""
    count = len(arrays['command__device_sequence'])
    require(count == 120, 'Portable capture requires 120 complete transitions')
    trace = report.get('input_trace', [])
    require(len(trace) == count + 1, 'Input transcript is incomplete')
    expected_fields = {'joint_position_rad', 'joint_velocity_rad_s', 'tcp_position_m',
                       'cube_position_m', 'cube_quaternion_wxyz', 'cube_velocity_m_s'}
    def check_view(view, index, target):
        require(view.get('steps') == view.get('sequence') == index, 'Response repeated or skipped physics')
        exact(np.asarray(view['target_m'], dtype=np.float64), target, 'HTTP target')
        require(set(view['state']) == expected_fields, 'HTTP state fields differ')
        for key, value in view['state'].items():
            name = ('obs__' if key.startswith('joint_') else 'state__') + key
            exact(np.asarray(value, dtype=np.float64), arrays[name][index], 'HTTP ' + key)
    previous = np.asarray(initial_target, dtype=np.float64)
    check_view(report['initial_view'], 0, previous)
    index, duplicates, last = 0, 0, None
    for entry in trace:
        packet = entry['packet']
        require(type(entry.get('duplicate')) is bool, 'Duplicate accounting must be boolean')
        if entry['duplicate']:
            require(index == 1 and last is not None and packet == last['packet']
                    and entry['response'] == last['response'], 'Duplicate advanced or changed input/state')
            duplicates += 1
            continue
        require(entry.get('duplicate') is False, 'Missing duplicate accounting')
        require(packet.get('protocol') == 'local-capture-input.v1' and packet.get('deadman') is True
                and packet.get('sequence') == index + 1, 'Input protocol/sequence differs')
        velocity = np.asarray(packet['velocity_m_s'], dtype=np.float64)
        require(velocity.shape == (3,) and np.isfinite(velocity).all()
                and np.max(abs(velocity)) <= .1 and np.linalg.norm(velocity) <= .15, 'Unbounded velocity')
        exact(arrays['command__device_velocity_world_m_s'][index], velocity, 'Submitted velocity')
        previous = previous + velocity * .05
        exact(arrays['command__ee_target_world_m'][index], previous, 'Integrated target including first packet')
        require(arrays['command__device_sequence'][index] == index + 1, 'Stored sequence differs')
        index += 1
        check_view(entry['response'], index, previous)
        last = entry
    require(index == count and duplicates == 1, 'Missing transition or duplicate evidence')
    return {'original_inputs': index, 'duplicate_inputs': duplicates,
            'http_response_states_match_saved_bytes': True, 'first_target_integrated': True}


def audit_candidate(report_path, dataset_path=None, *, expected_seed=None, expected_renderer='nvidia'):
    import mujoco
    from local_platform.portable.task import HOME, Kinematics, model_xml, script_targets, task_identity
    report_path = Path(report_path)
    report = read_json(report_path)
    require(report.get('passed') is True and report.get('accepted_episodes') == 1, 'Candidate did not pass')
    require(report.get('hardware_validated') == [], 'Unexpected hardware claim')
    seed = report['seed'] if expected_seed is None else expected_seed
    require(report['seed'] == seed, 'Requested seed differs from candidate report')
    data = Path(report['data_directory']).resolve()
    directory = data / 'datasets' / report['dataset_id']
    if dataset_path is not None:
        require(Path(dataset_path).resolve() == directory, 'Candidate dataset path differs')
    manifest = read_manifest(directory)
    require(manifest.get('accepted_episodes') == len(manifest.get('episodes', [])) == 1,
            'Candidate must publish exactly one episode')
    require(manifest['sha256'] == report['dataset_sha256'], 'Candidate dataset digest differs')
    require(manifest['status'] == 'READY' and manifest['native_success_verified'] is True
            and manifest['quality_origin'] == 'native_teleoperation', 'Invalid capture publication')
    capture_id = report['capture_id']
    spec_path = data / 'capture' / capture_id / 'spec.json'
    spec = read_json(spec_path)
    session = read_json(spec_path.parent / 'session.json')
    require(sha(spec_path) == report['capture_spec_sha256'], 'Capture spec bytes changed')
    require(spec['id'] == manifest['capture_id'] == capture_id and session['status'] == 'saved'
            and session['dataset_id'] == manifest['id'], 'Capture session/publication differs')
    require(spec['request']['seed'] == seed and spec['request']['device'] == 'external', 'Spec input differs')
    for key, value in report['request'].items():
        require(spec['request'][key] == value, 'Frozen request differs: ' + key)
    require(spec['worker_code_sha256'] == report['worker_code_sha256'], 'Frozen worker differs')
    require(spec['execution'] == report['execution'] == manifest['execution'], 'Frozen execution differs')
    require(spec['capture_code_sha256'] == report['capture_code_sha256'] == manifest['capture_code_sha256'],
            'Capture code identity differs')
    require(spec['recipe']['identity_sha256'] == report['identity_sha256'], 'Capture recipe identity differs')
    metadata, arrays = next(iter_episodes(directory, manifest))
    provenance, settings = metadata['provenance'], metadata['provenance']['scene']
    require(settings['seed'] == seed and metadata['split'] == spec['request']['split'], 'Scene/split differs')
    require(metadata['T'] == 120 and metadata['quality']['accepted'] is True
            and metadata['quality']['native_success'] is True, 'Invalid accepted trajectory')
    require(provenance['capture_id'] == capture_id and provenance['capture_code_sha256'] == report['capture_code_sha256']
            and provenance['recipe_identity_sha256'] == report['identity_sha256'], 'Episode identity differs')
    require(provenance['method'] == 'EXTERNAL_DEVICE_INPUT' and provenance['input_protocol'] == 'local-capture-input.v1',
            'Episode has different input semantics')
    require(provenance['task_spec_sha256'] == task_identity(), 'Task specification changed')
    renderer = provenance['render_device']
    require(expected_renderer in renderer.lower() and renderer == report['actual_renderer'], 'Unexpected renderer binding')
    require(provenance['engine'] == 'mujoco' and provenance['version'] == mujoco.__version__
            and provenance['physics_owner'] == 'mujoco.mj_step' and provenance['rgb_source'] == 'mujoco.Renderer',
            'Unexpected physics or image owner')
    require(provenance['physics_steps'] == metadata['quality']['physics_steps'] == 1440
            and provenance['settle_physics_steps'] == 120 and provenance['render_physics_steps'] == 0,
            'Recorded physics accounting differs')
    require(all(np.isfinite(a).all() for a in arrays.values()), 'Nonfinite stored arrays')
    for key, value in arrays.items():
        if key.startswith(('state__', 'obs__joint_', 'command__')) and key != 'command__device_sequence':
            require(value.dtype == np.float64, 'Native precision was quantized: ' + key)
    rng = np.random.default_rng(seed)
    xy = np.array([.40, 0.]) + rng.uniform([-.025, -.055], [.025, .055])
    yaw = float(rng.uniform(-.12, .12))
    np.testing.assert_allclose(settings['cube_position_m'], [*xy, .026], atol=1e-12, rtol=0)
    np.testing.assert_allclose(settings['goal_position_m'], [*(xy+.16*np.array([np.cos(yaw), np.sin(yaw)])), .025], atol=1e-12, rtol=0)
    require(abs(settings['reference_yaw_rad']-yaw) <= 1e-15
            and settings['cube_mass_kg'] == .08 and settings['friction'] == .55, 'Seeded scene physical parameters differ')
    start = script_targets(settings)[0]
    transcript = audit_transcript(report, arrays, start)
    initial_q = Kinematics(settings).solve(start, HOME, iterations=250)
    model = mujoco.MjModel.from_xml_string(model_xml(settings))
    native, fk = mujoco.MjData(model), mujoco.MjData(model)
    native.qpos[:7], native.ctrl[:] = initial_q, initial_q
    mujoco.mj_forward(model, native)
    for _ in range(120):
        mujoco.mj_step(model, native)
    mujoco.mj_forward(model, native)
    require(abs(native.time-.5) < 1e-10, 'Reset settling time differs')
    origin, tcp, cube = native.time, model.site('tcp').id, model.body('cube').id
    cube_q = model.jnt_qposadr[model.body_jntadr[cube]]
    maxima = {}
    np.testing.assert_array_equal(arrays['sim_time_ns'], np.arange(121, dtype=np.int64)*50_000_000)
    for frame in range(121):
        if frame:
            command = arrays['command__joint_position_target_rad'][frame-1]
            native.ctrl[:] = command
            exact(native.ctrl, command, 'Raw MuJoCo ctrl assignment')
            for _ in range(12):
                mujoco.mj_step(model, native)
            mujoco.mj_forward(model, native)
        require(abs(native.time-origin-frame*.05) < 1e-10, 'Replay native clock differs')
        fk.qpos[:7] = arrays['obs__joint_position_rad'][frame]
        mujoco.mj_forward(model, fk)
        pairs = {'tcp_fk': (arrays['state__tcp_position_m'][frame], fk.site_xpos[tcp]),
                 'qpos_replay': (arrays['obs__joint_position_rad'][frame], native.qpos[:7]),
                 'qvel_replay': (arrays['obs__joint_velocity_rad_s'][frame], native.qvel[:7]),
                 'cube_position_replay': (arrays['state__cube_position_m'][frame], native.qpos[cube_q:cube_q+3]),
                 'cube_quaternion_replay': (arrays['state__cube_quaternion_wxyz'][frame], native.qpos[cube_q+3:cube_q+7]),
                 'cube_velocity_replay': (arrays['state__cube_velocity_m_s'][frame], native.qvel[7:10])}
        for name, (actual, expected) in pairs.items():
            error = float(np.max(abs(actual-expected)))
            maxima[name] = max(maxima.get(name, 0.), error)
            require(error <= 1e-10, f'{name} frame {frame} differs by {error}')
    cubes, velocity = arrays['state__cube_position_m'], arrays['state__cube_velocity_m_s']
    distance = np.linalg.norm(cubes[:, :2]-np.asarray(settings['goal_position_m'])[:2], axis=1)
    displacement = np.linalg.norm(cubes[:, :2]-cubes[0, :2], axis=1)
    success = ((distance <= .035) & (displacement >= .09) & (abs(cubes[:, 2]-.025) <= .025)
               & (np.linalg.norm(velocity, axis=1) < .12))
    require(not success[0] and success[-1], 'Initial/final independent native predicate differs')
    np.testing.assert_allclose(arrays['rewards'], -distance[1:], atol=1e-7, rtol=0)
    require(arrays['terminated'][-1] and not arrays['terminated'][:-1].any()
            and not arrays['truncated'].any(), 'Operator-finish terminal flags differ')
    rgb = arrays['obs__rgb_overview']
    require(rgb.dtype == np.uint8 and rgb.shape == (121, 120, 160, 3)
            and all(frame.std() > 1 for frame in rgb) and not np.array_equal(rgb[0], rgb[-1]), 'Invalid T+1 RGB')
    # Historical campaigns also froze a now-retired augmentation plan.
    if report['recipe_id'] != 'portable.panda_push_cube.mujoco.capture.v1' or 'source_augmentation_plan_id' in report:
        plan = read_json(data / 'generation/plans' / (report['source_augmentation_plan_id'] + '.json'))
        require(plan['sha256'] == digest({k: v for k, v in plan.items() if k != 'sha256'})
                and plan['sha256'] == report['source_augmentation_plan_sha256'] and plan['status'] == 'READY'
                and plan['source']['dataset_id'] == manifest['id']
                and plan['source']['manifest']['sha256'] == manifest['sha256']
                and Path(plan['source']['directory']).resolve() == directory, 'Augmentation readiness source binding differs')
    cancelled = read_json(data / 'capture' / report['cancelled_capture_id'] / 'session.json')
    require(cancelled['status'] == 'cancelled' and not (data / 'capture' / report['cancelled_capture_id'] / 'output').exists(),
            'Cancellation did not clean its unpublished output')
    family = metadata['source_family_id']
    require(read_json(data / 'generation/source-families.json')[family] == metadata['split'], 'Family split changed')
    require(read_json(data / 'generation/source-family-aliases.json')[source_fingerprint(metadata, arrays)] == family,
            'Recorded source fingerprint alias changed')
    return {'passed': True, 'dataset_sha256': manifest['sha256'], 'report_sha256': sha(report_path),
            'worker_code_sha256': report['worker_code_sha256'], 'capture_code_sha256': report['capture_code_sha256'],
            'identity_sha256': report['identity_sha256'], 'hardware_validated': [],
            'audit_code_sha256': sha(__file__), 'episodes': [{'episode_sha256': metadata['sha256'],
                'source_family_id': family, 'seed': seed, 'transitions': 120, 'physics_steps': 1440,
                'settle_physics_steps': 120, 'rgb_frames': 121, 'renderer': renderer,
                'maximum_errors': maxima, 'transcript': transcript, 'native_predicate_recomputed': True}],
            'limitations': ['Model XML and reset IK are shared reviewed inputs; no production engine state/step methods used.',
                            'Stored clock and actual replay clock checked; capture per-frame physical time is enforced by frozen runtime guards, not separately sampled in the dataset.',
                            'RGB is decoded and checked, not independently rerendered.',
                            'Capture uses automated external inputs; physical input devices require separate qualification.']}


def audit_batch(directory, expected_count, *, allow_partial=False):
    directory = Path(directory)
    batch = read_json(directory / 'report.json')
    candidates = validate_batch_shape(batch, expected_count, allow_partial=allow_partial)
    rows, families, placements = [], set(), set()
    for candidate in candidates:
        report_path = directory / f"seed-{candidate['seed']}.json"
        require(Path(candidate['report_path']).resolve() == report_path.resolve(), 'Batch child path differs')
        child = read_json(report_path)
        require(all(batch['policy_files'].get(name) == value for name, value in child['policy_files'].items()),
                'Child validation policy differs from frozen batch')
        result = audit_candidate(report_path, candidate['dataset_path'], expected_seed=candidate['seed'])
        require(result['identity_sha256'] == batch['identity_sha256']
                and result['capture_code_sha256'] == batch['capture_code_sha256'], 'Batch frozen identity differs')
        require(result['dataset_sha256'] == candidate['dataset_sha256'], 'Batch published digest differs')
        row = result['episodes'][0]
        require(row['source_family_id'] not in families, 'Independent scene family repeated')
        metadata, arrays = next(iter_episodes(candidate['dataset_path']))
        placement = hashlib.sha256(arrays['state__cube_position_m'][0].tobytes()).hexdigest()
        require(placement not in placements, 'Initial placement repeated')
        families.add(row['source_family_id']);placements.add(placement);rows.append(row)
    require(len(rows) == batch['accepted_episodes'], 'Missing audited candidates')
    policy = admission_evidence_fields(len(rows), expected_count,
        shortfall_reason=batch.get('error') or batch['status']) if expected_count >= MIN_FORMAL_EPISODES else {}
    return {'schema_version': 'independent-portable-capture-audit.v2', 'passed': True,
            'validation_scope': validation_scope(expected_count), **policy,
            'count': len(rows), 'accepted_episodes': len(rows), 'original_batch_status': batch['status'],
            'batch_sha256': sha(directory / 'report.json'), 'audit_code_sha256': sha(__file__),
            'capture_code_sha256': batch['capture_code_sha256'], 'identity_sha256': batch['identity_sha256'],
            'episodes': rows, 'hardware_validated': [], 'scope': 'Protocol transcript, current saved-frame FK, independent raw MuJoCo replay, final success and publication chain; no renderer or hardware.',
            'limitations': result['limitations']}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--batch', type=Path, required=True)
    parser.add_argument('--report', type=Path, required=True)
    parser.add_argument('--count', type=int, choices=(2, 10, 20), required=True)
    parser.add_argument('--allow-partial', action='store_true', help='Audit all qualified successes from an incomplete formal batch without rewriting it')
    args = parser.parse_args()
    if args.report.exists():
        parser.error('Use a new output; historical evidence is immutable')
    try:
        result = audit_batch(args.batch, args.count, allow_partial=args.allow_partial)
    except Exception as exc:
        result = {'passed': False, 'error': f'{type(exc).__name__}: {exc}'}
    atomic_json(args.report, result)
    print(json.dumps({'passed': result['passed'], 'report': str(args.report)}), flush=True)
    return 0 if result['passed'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
