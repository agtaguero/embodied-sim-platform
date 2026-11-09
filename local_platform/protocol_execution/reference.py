"""Load the complete locked LIBERO metric module without extracting its loop.

Callers configure LIBERO paths and freeze the native runtime before loading.
The returned module retains native preprocessing, vector environments, reset,
initial-state selection, warmup, termination and success aggregation.
"""
import hashlib
import importlib.util
from pathlib import Path
import sys

from .contract import REFERENCE_SOURCE_FILES


def load_metric(source):
    source = Path(source).resolve(strict=True)
    for relative, expected in REFERENCE_SOURCE_FILES.items():
        if hashlib.sha256((source / relative).read_bytes()).hexdigest() != expected:
            raise ValueError('Locked LIBERO evaluator input changed: ' + relative)
    for name, module in tuple(sys.modules.items()):
        if name.startswith('libero.') and getattr(module, '__file__', None):
            if not Path(module.__file__).resolve().is_relative_to(source):
                raise ValueError('LIBERO module was imported from another source: ' + name)
    sys.path.insert(0, str(source))
    path = source / 'libero/lifelong/metric.py'
    spec = importlib.util.spec_from_file_location('_libero_native_metric', path)
    module = importlib.util.module_from_spec(spec)
    previous = sys.dont_write_bytecode
    sys.dont_write_bytecode = True
    try:
        spec.loader.exec_module(module)
    finally:
        sys.dont_write_bytecode = previous
    return module


class MetricAlgorithm:
    """Native metric.py's algorithm API over the independent policy process."""
    def __init__(self, client):
        self.client = client
        self.policy = self

    def eval(self):
        # Checkpoint constructors already load eval-mode models before readiness.
        return self

    def reset(self):
        self.client.call('reset')

    def select_task(self, task_id):
        self.client.call('select_task', task_id)

    def get_action(self, data):
        # Leave the original raw_obs_to_tensor_obs function untouched. Its
        # language embedding is unused by VLA checkpoints with frozen text prompts.
        observations = {name: value.detach().cpu().numpy() for name, value in data['obs'].items()}
        return self.client.call('get_action', observations)
