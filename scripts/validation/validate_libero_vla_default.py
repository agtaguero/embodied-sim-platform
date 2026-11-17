"""Compare real LIBERO serial rollouts with an independent direct reference.

Uses a resource lease and fixed actions, not trained-model scores. Every default
suite visits two tasks and two official initial states, with fresh seeds per
suite; native observations, action ordering, termination and videos are checked.
"""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))


def write(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + '\n')


def native(args):
    import random
    import numpy as np
    import torch
    from local_platform.native.allocated_resources import configure_worker
    configure_worker('egl')
    from local_platform.libero_execution.native import inspect_inputs, prepare, SCHEMA, SUITE_LIMITS
    from local_platform.libero_execution.suite import evaluate_suite
    from local_platform.runners.libero import TASK_ENTRIES
    report = {'passed': False, 'scope': __doc__, 'suites': []}
    for suite in SUITE_LIMITS:
        output = args.output / suite
        output.mkdir()
        ids = [r['id'] for r in TASK_ENTRIES if r['suite'] == suite][:2]
        inputs = inspect_inputs(ids, output)
        config = {'schema': SCHEMA, 'inputs': inputs, 'seed': 7, 'environment_seed': 0,
                  'episodes_per_task': 2, 'episodes': 4, 'max_steps': 3, 'capture_video': True, 'run_id': suite}
        tasks = prepare(config, output)
        action = np.array([.1, 0, 0, 0, 0, 0, -1], dtype=np.float32)
        trace = []
        def fingerprint(obs):
            # Independent encoding of raw camera bytes and declared float32 state.
            return {key: hashlib.sha256(np.asarray(obs[key], dtype=np.uint8 if key.endswith('image') else np.float32)
                        .tobytes()).hexdigest() for key in ('agentview_image', 'robot0_eye_in_hand_image',
                            'robot0_eef_pos', 'robot0_eef_quat', 'robot0_gripper_qpos')}
        class Policy:
            def select_task(self, task_id): self.task = task_id
            def reset(self): trace.append(('reset', self.task))
            def get_action(self, obs): trace.append(('obs', fingerprint(obs))); return action.copy()
        actual = evaluate_suite(config, tasks, Policy(), output)
        # An independent explicit VLA loop, using the same pinned native API.
        from libero.libero.envs import OffScreenRenderEnv
        random.seed(7); np.random.seed(0); torch.manual_seed(7)
        expected_trace, expected = [], []
        for ti, task in enumerate(tasks):
            env = OffScreenRenderEnv(bddl_file_name=task['bddl'], robots=['Panda'], controller='OSC_POSE',
                control_freq=20, initialization_noise=None, camera_names=['agentview', 'robot0_eye_in_hand'],
                camera_heights=256, camera_widths=256, horizon=14)
            try:
                if ti == 0: env.seed(0)
                for index in range(2):
                    env.reset(); obs = env.set_init_state(task['states'][index].copy())
                    expected_trace.append(('reset', task['entry']['id']))
                    for _ in range(10): obs, _, _, _ = env.step([0.,0.,0.,0.,0.,0.,-1.])
                    for step in range(1, 4):
                        expected_trace.append(('obs', fingerprint(obs)))
                        obs, _, _, _ = env.step(action.copy())
                        success = bool(env.check_success())
                        if success: break
                    expected.append((index, success, step))
            finally:
                env.close()
        assert trace == expected_trace, f'{suite}: observation/reset order differs from direct native reference'
        cases = [row for task in actual['tasks'] for row in task['cases']]
        assert [(r['init_state_index'],r['success'],r['steps']) for r in cases] == expected
        videos = []
        for row in cases:
            media = row['media']
            assert media['status'] == 'complete' and not media['partial'], media
            path = Path(media['manifest']['path'])
            manifest = json.loads(path.read_text())
            assert manifest['width'] == manifest['height'] == 256
            assert manifest['frame_count'] == row['steps'] + 1
            videos.append(str(path.parent / 'episode-0001.mp4'))
        write(output / 'native-reference.json', {'configuration': config, 'actual': actual, 'trace': trace,
                                                'reference_cases': expected, 'matched': True})
        report['suites'].append({'suite': suite, 'cases': len(cases), 'matched_observations': sum(x[0]=='obs' for x in trace),
                                  'videos': videos})
        print(json.dumps(report['suites'][-1]), flush=True)
    report['passed'] = True
    write(args.output / 'native-reference.json', report)


def run(args):
    from local_platform.native.environment import allowed_environment
    from local_platform.native.supervised_process import SupervisedProcess
    from local_platform.native.leases import execution_pass_fds
    from scripts.validation.resource_pool import diagnostic_pool
    args.output.mkdir(parents=True, exist_ok=False)
    with diagnostic_pool(args.output / 'capacity', gpu=args.gpu) as pool:
        with pool.claim('offline_validation', 'libero-vla-reference', mode='gpu', workload='execution') as lease:
            with (args.output / 'native.log').open('w') as log:
                child = SupervisedProcess([str(ROOT / '.runtimes/envs/libero/bin/python'), str(Path(__file__).resolve()),
                        '--worker', '--output', str(args.output)], receipt_path=args.output / 'cleanup.json',
                    cwd=ROOT, stdout=log, stderr=subprocess.STDOUT, pass_fds=execution_pass_fds(pool, lease),
                    env=lease.child_environment(allowed_environment(PYTHONPATH=str(ROOT), PYTHONDONTWRITEBYTECODE='1',
                         SIM_PLATFORM_FFMPEG=str(ROOT / '.runtimes/tools/bin/ffmpeg'))))
                try:
                    code = child.wait(timeout=1800)
                    if code: raise RuntimeError('Native reference failed; see ' + str(args.output / 'native.log'))
                finally:
                    child.stop_and_reap(timeout=30)
    report = json.loads((args.output / 'native-reference.json').read_text())
    ffmpeg = ROOT / '.runtimes/tools/bin/ffmpeg'
    for suite in report['suites']:
        for video in suite['videos']:
            subprocess.run([str(ffmpeg), '-v', 'error', '-threads', '1', '-i', video, '-f', 'null', '-'],
                           check=True, timeout=60, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
    report['all_videos_decoded'] = True
    report['cleanup_confirmed'] = True
    write(args.output / 'native-reference.json', report)
    print(json.dumps(report, ensure_ascii=False))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--gpu', help='Optional deployment GPU selector; otherwise use the resource pool')
    parser.add_argument('--worker', action='store_true', help=argparse.SUPPRESS)
    args = parser.parse_args()
    args.output = args.output.resolve()
    (native if args.worker else run)(args)


if __name__ == '__main__':
    main()
