"""Compare the original metric and its evidence observer in real environments.

Run with the isolated LIBERO interpreter and a frontend-created native config.
Both branches use a deterministic zero-action diagnostic policy, not a model.
The original evaluator owns every reset, initial state, warmup and scored step.
This checks observer transparency; it grants no checkpoint or score admission.
"""
import argparse
import hashlib
import json
import multiprocessing
import os
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.dont_write_bytecode = True

import numpy as np

from local_platform.libero_execution import metric_evidence, native, reference


def fingerprint(value):
    if hasattr(value, 'detach'):
        value = value.detach().cpu().numpy()
    if isinstance(value, np.ndarray):
        if value.dtype.hasobject:
            return {'shape': list(value.shape), 'dtype': str(value.dtype),
                    'items': fingerprint(value.tolist())}
        result = {'shape': list(value.shape), 'dtype': str(value.dtype),
                  'sha256': hashlib.sha256(value.tobytes()).hexdigest()}
        if value.dtype.kind == 'f' and value.size <= 512:
            result['values'] = value.tolist()
        return result
    if isinstance(value, dict):
        return {key: fingerprint(item) for key, item in sorted(value.items())}
    if isinstance(value, (list, tuple)):
        return [fingerprint(item) for item in value]
    if isinstance(value, np.generic):
        return value.item()
    return value


class TraceVector:
    """Record calls and consumed outputs; never add a native operation."""
    def __init__(self, environment, events):
        self.environment, self.events = environment, events

    def __getattr__(self, name):
        method = getattr(self.environment, name)
        if name not in {'reset', 'set_init_state', 'step', 'get_sim_state', 'close'}:
            return method

        def call(*args, **kwargs):
            result = method(*args, **kwargs)
            event = {'method': name, 'args': fingerprint(args), 'kwargs': fingerprint(kwargs)}
            # metric.py discards reset's observation before restoring saved state.
            if name != 'reset':
                event['result'] = fingerprint(result)
            self.events.append(event)
            return result
        return call


class DiagnosticPolicy:
    def __init__(self):
        self.policy, self.events = self, []

    def eval(self):
        return self

    def reset(self):
        self.events.append({'method': 'reset'})

    def select_task(self, task_id):
        pass  # No language or learned policy is used in this diagnostic.

    def get_action(self, data):
        lanes = next(iter(data['obs'].values())).shape[0]
        actions = np.zeros((lanes, 7), dtype=np.float32)
        self.events.append({'method': 'get_action', 'input': fingerprint(data),
                            'actions': fingerprint(actions)})
        return actions


def branch(config, output, *, observe):
    output.mkdir()
    cfg, selections = native.prepare(config, output)
    metric = reference.load_metric(config['inputs']['source']['source_path'])
    vectors, policy = [], DiagnosticPolicy()

    def trace_factory(factory):
        def construct(factories):
            events = []
            environment = factory(factories)
            vectors.append(events)
            return TraceVector(environment, events)
        return construct

    metric.DummyVectorEnv = trace_factory(metric.DummyVectorEnv)
    metric.SubprocVectorEnv = trace_factory(metric.SubprocVectorEnv)
    if observe:
        # Supply the same traced, complete module to the production observer.
        original_loader = metric_evidence.load_metric
        metric_evidence.load_metric = lambda source: metric
        try:
            result = metric_evidence.evaluate_sequence(
                config['inputs']['source']['source_path'], cfg, policy, selections,
                output, seed=config['seed'], run_id=config['run_id'], capture=True)
        finally:
            metric_evidence.load_metric = original_loader
        suites = result['suites']
        (output / 'observed-result.json').write_text(json.dumps(result, indent=2) + '\n')
    else:
        metric.control_seed(config['seed'])
        suites = []
        for selection in selections:
            rates = metric.evaluate_success(cfg, policy, selection['benchmark'], selection['task_ids'])
            suites.append({'suite': selection['suite'],
                           'task_ids': [selection['task_keys'][i] for i in selection['task_ids']],
                           'success_rates': rates.tolist()})
    report = {'suites': suites, 'vectors': vectors, 'policy': policy.events}
    (output / 'trace.json').write_text(json.dumps(report, indent=2, allow_nan=False) + '\n')
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--config', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--native-only', action='store_true',
                        help='Collect an independent original-metric control without the observer')
    args = parser.parse_args()
    raw = args.config.read_bytes()
    config = json.loads(raw)
    native.validate_configuration(config)
    args.output.mkdir(parents=True, exist_ok=False)
    config['run_id'] = 'metric-parity-' + args.output.name
    direct = branch(config, args.output / 'direct', observe=False)
    equal = None
    if not args.native_only:
        observed = branch(config, args.output / 'observed', observe=True)
        equal = {key: direct[key] == observed[key] for key in direct}
    status = 'native_control_recorded' if equal is None else ('passed' if all(equal.values()) else 'mismatch')
    report = {'status': status, 'equal': equal,
              'source_config_sha256': hashlib.sha256(raw).hexdigest(),
              'script_sha256': hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
              'observer_sha256': hashlib.sha256(Path(metric_evidence.__file__).read_bytes()).hexdigest(),
              'native_source': config['inputs']['source'],
              'renderer_environment': {name: os.environ.get(name) for name in
                                       ('MUJOCO_GL', 'MUJOCO_EGL_DEVICE_ID', 'CUDA_VISIBLE_DEVICES')},
              'tasks': config['inputs']['tasks'], 'episodes_per_task': config['episodes_per_task'],
              'num_procs': config['num_procs'], 'max_steps': config['max_steps'], 'seed': config['seed'],
              'policy': 'diagnostic_zero_actions', 'reset_observation_compared': False,
              'scope': 'real_native_evaluator_observer_transparency',
              'model_inference_validated': False, 'official_score_comparable': False}
    (args.output / 'summary.json').write_text(json.dumps(report, indent=2) + '\n')
    print(json.dumps(report), flush=True)
    if equal is not None and not all(equal.values()):
        raise ValueError('Native metric and observed flow differ; preserve both traces')


if __name__ == '__main__':
    multiprocessing.set_start_method('spawn')
    main()
