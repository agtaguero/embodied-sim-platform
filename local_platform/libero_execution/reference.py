"""Load the complete locked LIBERO metric module without extracting its loop.

Callers configure LIBERO paths and freeze the native runtime before loading.
The returned module retains native preprocessing, vector environments, reset,
initial-state selection, warmup, termination and success aggregation.
"""
import hashlib
import importlib.util
from pathlib import Path
import sys

REFERENCE_SOURCE_FILES = {
    "libero/lifelong/main.py": "90bf55a80edaf13856615d5483cbb6ad6f4973bce4dc2ca8915a956bf52841b2",
    "libero/lifelong/evaluate.py": "84dea8f168406884e460acd5df9d2dcab5802e297b9a7b4333a5c17fcb24b50f",
    "libero/lifelong/metric.py": "4fe37407f23cd9c1ceb4c93670f308d2fed6d34b2c2139d86123702c849cabcb",
    "libero/configs/eval/default.yaml": "e9775e56a15317666ee8248f7e9d59072b9469c0f7346dc3ed496484657c6bcd",
    "libero/configs/data/default.yaml": "6420503737cc6bff439f43dec5120c73fa285b9307cc58f27ba7b5c643184fef",
    "libero/libero/envs/venv.py": "a970353a592190152f313424738b05457f8e10cbafc7303c756b85aa9425d1e7",
}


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
