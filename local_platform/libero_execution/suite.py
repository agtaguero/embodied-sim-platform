"""Agreed 40x50 VLA rollout: one independently seeded, serial suite per worker."""
from contextlib import contextmanager
import hashlib
from pathlib import Path
import random

import numpy as np

from local_platform.native.episode_media import EpisodeMedia
from local_platform.native.live_progress import EpisodeProgress
from local_platform.vla.libero_suite import observation_input

WARMUP_ACTION = [0., 0., 0., 0., 0., 0., -1.]
WARMUP_STEPS = 10


class EnvironmentRNG:
    """LIBERO env.seed uses NumPy's global RNG; isolate it from global seed 7.

    One state is carried across environment construction, tasks and episodes.
    No concurrent calls occur inside a suite worker.
    """
    def __init__(self, seed):
        self.state = np.random.RandomState(seed).get_state()

    @contextmanager
    def active(self):
        previous = np.random.get_state()
        np.random.set_state(self.state)
        try:
            yield
        finally:
            self.state = np.random.get_state()
            np.random.set_state(previous)

    def call(self, function, *args, **kwargs):
        with self.active():
            return function(*args, **kwargs)


def evaluate_suite(config, tasks, policy, output, *, environment_factory=None, software_device=None):
    if environment_factory is None:
        from libero.libero.envs import OffScreenRenderEnv
        environment_factory = OffScreenRenderEnv
    random.seed(config['seed'])
    np.random.seed(config['seed'])
    import torch
    torch.manual_seed(config['seed'])
    rng = EnvironmentRNG(config['environment_seed'])
    results = []
    from local_platform.native.evaluation_warmup import NativeActionGate
    gate = NativeActionGate.from_environment()
    Path(output).mkdir(parents=True, exist_ok=True)
    progress = EpisodeProgress(output, config["run_id"])
    renderer = None
    for task_index, task in enumerate(tasks):
        entry = task['entry']
        policy.select_task(entry['id'])
        env = rng.call(environment_factory, bddl_file_name=task['bddl'], robots=['Panda'],
                       controller='OSC_POSE', control_freq=20, initialization_noise=None,
                       camera_names=['agentview', 'robot0_eye_in_hand'], camera_heights=256, camera_widths=256,
                       horizon=config['max_steps'] + WARMUP_STEPS + 1)
        cases = []
        try:
            if task_index == 0:
                rng.call(env.seed, config['environment_seed'])
            for index in range(config['episodes_per_task']):
                progress.step(entry['id'], index, 0)
                print(f"{entry['id']} · 开始回合 {index + 1}/{config['episodes_per_task']}", flush=True)
                state = np.asarray(task['states'][index], dtype='<f8')
                if state.ndim != 1 or not np.isfinite(state).all():
                    raise ValueError('Invalid official LIBERO initial state')
                recorder = EpisodeMedia(Path(output) / f'task-{task_index:04d}' / f'episode-{index:04d}',
                    enabled=config['capture_video'], camera='agentview', outer_run_id=config['run_id'],
                    width=256, height=256, fps=20, simulation_origin=0.)
                complete = False
                try:
                    rng.call(env.reset)
                    if software_device is not None and renderer is None:
                        from local_platform.generation.libero_software_renderer import inspect_current
                        renderer = inspect_current(env, software_device)
                    obs = rng.call(env.set_init_state, state.copy())
                    policy.reset()
                    for _ in range(WARMUP_STEPS):
                        obs, _, _, _ = rng.call(env.step, WARMUP_ACTION.copy())
                    recorder.capture(obs['agentview_image'][::-1].copy(), step=0, simulation_time=0.)
                    success = False
                    action_digest = hashlib.sha256()
                    first_action = None
                    for step in range(1, config['max_steps'] + 1):
                        if gate and not gate.activated:
                            gate.before_inference()
                        action = np.asarray(policy.get_action(observation_input(obs)))
                        if action.shape != (7,) or not np.isfinite(action).all() or np.any(np.abs(action) > 1.000001):
                            raise ValueError('LIBERO policy returned an invalid 7D action')
                        action_digest.update(np.asarray(action, dtype='<f8').tobytes())
                        if first_action is None:
                            first_action = action.tolist()
                        obs, _, _, _ = rng.call(env.step, action)
                        if gate and not gate.recorded:
                            gate.after_step(action)
                        success = bool(rng.call(env.check_success))
                        recorder.capture(obs['agentview_image'][::-1].copy(), step=step, simulation_time=step / 20.)
                        progress.step(entry['id'], index, step)
                        if success:
                            break
                    complete = True
                finally:
                    media = recorder.finish(complete=complete)
                cases.append({'episode_index': index, 'init_state_index': index,
                    'initial_state_sha256': hashlib.sha256(state.tobytes()).hexdigest(),
                    'first_action': first_action, 'actions_f64le_sha256': action_digest.hexdigest(),
                    'warmup_steps': WARMUP_STEPS, 'success': success, 'steps': step,
                    'first_success_step': step if success else None,
                    'termination': 'success' if success else 'horizon', 'media': media})
                video = recorder.directory / 'episode-0001.mp4' if media and media.get('manifest') else None
                progress.completed(entry['id'], index, success, video=video, camera='agentview')
        finally:
            rng.call(env.close)
        results.append({'task_id': entry['id'], 'native_task_id': entry['native_index'], 'suite': entry['suite'],
                        'status': 'completed', 'cases': cases, 'requested_cases': len(cases),
                        'completed_cases': len(cases), 'execution_errors': 0,
                        'metrics': {'success': sum(row['success'] for row in cases) / len(cases)}})
    suites = [{'suite': tasks[0]['entry']['suite'], 'task_ids': [row['task_id'] for row in results],
               'success_rates': [row['metrics']['success'] for row in results]}]
    return {**({'renderer': renderer} if renderer else {}), 'status': 'completed', 'tasks': results, 'suites': suites, 'requested_cases': config['episodes'],
            'completed_cases': sum(len(row['cases']) for row in results), 'execution_errors': 0,
            'seed': config['seed'], 'environment_seed': config['environment_seed'],
            'retry_scope': 'selected_suite', 'evaluator': 'platform_agreed_libero_vla_suite',
            'official_score_comparable': False}
