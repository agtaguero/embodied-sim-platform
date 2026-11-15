"""Observe original LIBERO vector calls without owning their rollout loop."""
import hashlib
import multiprocessing
from pathlib import Path

import numpy as np

from local_platform.native.episode_media import EpisodeMedia
from .reference import load_metric


class VectorEvidence:
    def __init__(self, environment, lanes, requested, output, *, capture, width, height, run_id):
        self.environment, self.lanes, self.requested = environment, lanes, requested
        self.output, self.capture, self.width, self.height = Path(output), capture, width, height
        self.run_id = run_id
        self.batch_index, self.transitions, self.closed = -1, 0, False
        self.batch, self.cases, self.excluded = [], [], []

    def __getattr__(self, name):
        return getattr(self.environment, name)

    def _finish_batch(self, *, complete=True):
        for row, recorder in self.batch:
            row['media'] = recorder.finish(complete=complete)
            (self.cases if row['episode_index'] < self.requested else self.excluded).append(row)
        self.batch = []

    def reset(self):
        self._finish_batch()
        self.batch_index += 1
        self.transitions = 0
        return self.environment.reset()

    def set_init_state(self, states):
        if len(states) != self.lanes:
            raise ValueError("Native initial-state batch does not match vector lanes")
        observation = self.environment.set_init_state(states)
        for lane, state in enumerate(states):
            index = self.batch_index * self.lanes + lane
            row = {'episode_index': index, 'success': False, 'steps': 0, 'first_success_step': None,
                   'initial_state_sha256': hashlib.sha256(np.asarray(state, dtype='<f8').tobytes()).hexdigest()}
            recorder = EpisodeMedia(self.output / f'episode-{index:04d}', enabled=self.capture and index < self.requested,
                camera='agentview', outer_run_id=self.run_id, width=self.width, height=self.height, fps=20,
                simulation_origin=0.)
            self.batch.append((row, recorder))
        return observation

    def step(self, actions):
        transition = self.environment.step(actions)
        observations, _, dones, _ = transition
        if len(observations) != self.lanes or len(dones) != self.lanes or len(self.batch) != self.lanes:
            raise ValueError("Native transition does not cover all vector lanes")
        self.transitions += 1
        # These are observer offsets for the unchanged metric.py five-step
        # warmup. No step, reset, success query or rerender is inserted here.
        scored = self.transitions - 5
        if scored >= 0:
            for (row, recorder), observation, done in zip(self.batch, observations, dones):
                if scored:
                    row['steps'] = scored
                    row['success'] = row['success'] or bool(done)
                    if done and row['first_success_step'] is None:
                        row['first_success_step'] = scored
                if self.capture and row['episode_index'] < self.requested:
                    recorder.capture(observation['agentview_image'][::-1].copy(), step=scored,
                                     simulation_time=scored / 20.)
        return transition

    def close(self, *, complete=True):
        if not self.closed:
            try:
                self.environment.close()
            finally:
                self.closed = True
                self._finish_batch(complete=complete)


def _check_start_method(cfg):
    if cfg.eval.use_mp and multiprocessing.get_start_method(allow_none=True) != "spawn":
        raise ValueError("Native LIBERO parallel evaluation requires the upstream spawn start method")


def _record_task(metric, evaluate, cfg, algorithm, task, task_id, task_embedding, output,
                 *, run_id, capture, sim_states=None, task_str=""):
    owned = []
    original_dummy, original_subproc = metric.DummyVectorEnv, metric.SubprocVectorEnv

    def observing(factory):
        def construct(factories):
            environment = factory(factories)
            recorded = VectorEvidence(environment, len(factories), cfg.eval.n_eval, output,
                                      capture=capture, width=cfg.data.img_w, height=cfg.data.img_h, run_id=run_id)
            owned.append(recorded)
            return recorded
        return construct

    metric.DummyVectorEnv = observing(metric.DummyVectorEnv)
    metric.SubprocVectorEnv = observing(metric.SubprocVectorEnv)
    completed, failure = False, None
    try:
        success_rate = evaluate(cfg, algorithm, task, task_embedding, task_id,
                                sim_states=sim_states, task_str=task_str)
        completed = True
    except BaseException as error:
        failure = error
        raise
    finally:
        metric.DummyVectorEnv, metric.SubprocVectorEnv = original_dummy, original_subproc
        for environment in owned:
            try:
                environment.close(complete=completed)
            except Exception as cleanup:
                if failure is not None:
                    raise failure from cleanup
                raise
    if len(owned) != 1:
        raise ValueError('Native LIBERO evaluation did not yield one complete vector environment')
    cases, excluded = owned[0].cases, owned[0].excluded
    if ([row['episode_index'] for row in cases] != list(range(cfg.eval.n_eval))
            or sum(row['success'] for row in cases) / cfg.eval.n_eval != success_rate):
        raise ValueError('Observed native cases differ from the evaluator success aggregate')
    return {'status': 'completed', 'cases': cases, 'excluded_lanes': excluded,
            'requested_cases': cfg.eval.n_eval, 'completed_cases': len(cases),
            'metrics': {'success': float(success_rate)}, 'execution_errors': 0,
            'reference_pipeline_conformance': 'NOT_VERIFIED', 'official_score_comparable': False,
            'evaluator': 'libero/lifelong/metric.py:evaluate_one_task_success',
            'use_mp': cfg.eval.use_mp, 'num_procs': cfg.eval.num_procs}


def evaluate_metric(source, cfg, algorithm, task, task_id, task_embedding, output, *, run_id, capture=True):
    """Observe a single unchanged native task; admission belongs to the caller."""
    _check_start_method(cfg)
    metric = load_metric(source)
    return _record_task(metric, metric.evaluate_one_task_success, cfg, algorithm, task, task_id,
                        task_embedding, output, run_id=run_id, capture=capture)


def evaluate_sequence(source, cfg, algorithm, selections, output, *, seed, run_id, capture=True):
    """Call original evaluate_success in frozen suite/task order with one policy.

    Each selection supplies its native benchmark, task_ids and canonical
    task_keys. The task-entry hook only selects the frozen language and records
    evidence. Original reset, vector batching and task_str/state reads remain
    intact. No checkpoint, algorithm or native RNG is recreated between tasks.
    """
    _check_start_method(cfg)
    metric = load_metric(source)
    evaluate = metric.evaluate_one_task_success
    results, suites = [], []
    metric.control_seed(seed)
    try:
        for selection in selections:
            task_ids, task_keys = selection['task_ids'], selection['task_keys']

            def record(cfg, algo, task, task_emb, task_id, sim_states=None, task_str=""):
                key = task_keys[task_id]
                algo.select_task(key)
                result = _record_task(metric, evaluate, cfg, algo, task, task_id, task_emb,
                                      Path(output) / f'task-{len(results):04d}', run_id=run_id,
                                      capture=capture, sim_states=sim_states, task_str=task_str)
                results.append({**result, 'task_id': key, 'native_task_id': task_id,
                                'suite': selection['suite']})
                return result['metrics']['success']

            metric.evaluate_one_task_success = record
            rates = metric.evaluate_success(cfg, algorithm, selection['benchmark'], task_ids)
            suites.append({'suite': selection['suite'], 'task_ids': [task_keys[i] for i in task_ids],
                           'success_rates': rates.tolist()})
    finally:
        metric.evaluate_one_task_success = evaluate
    return {'status': 'completed', 'tasks': results, 'suites': suites,
            'requested_cases': sum(row['requested_cases'] for row in results),
            'completed_cases': sum(row['completed_cases'] for row in results), 'execution_errors': 0,
            'seed': seed, 'retry_scope': 'whole_task_sequence',
            'evaluator': 'libero/lifelong/metric.py:evaluate_success',
            'reference_pipeline_conformance': 'NOT_VERIFIED', 'official_score_comparable': False}
