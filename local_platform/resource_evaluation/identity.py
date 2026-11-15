"""The saved-instance evaluator's source identity, without control-plane imports."""
from pathlib import Path

from ..native.worker_identity import worker_sources, worker_code_identity

ROOT = Path(__file__).resolve().parents[2]
WORKER_MODULE = 'local_platform.resource_evaluation.worker'


def implementation_sources():
    return worker_sources(WORKER_MODULE, ROOT)


def implementation_identity():
    return worker_code_identity(WORKER_MODULE, ROOT)
