"""Run the existing genuine policy loop with an independent rollout recorder."""
import signal

from local_platform.policy_client import PolicyClient
from local_platform.resource_evaluation import worker as evaluation
from .contract import implementation_identity, validate_request
from .recorder import RolloutRecorder


def execute(request, *, client_factory=PolicyClient):
    validate_request(request['model_generation'])
    recorder = RolloutRecorder(request)
    try:
        result = evaluation.execute(request, client_factory=client_factory, recorder=recorder)
        if implementation_identity() != request['model_generation']['implementation_sha256']:
            raise ValueError('Model rollout implementation changed during execution')
        result['model_rollout'] = recorder.finish(result)
        return result
    finally:
        recorder.close()


def main(argv=None):
    def cancelled(*_):
        raise RuntimeError('Model rollout cancelled; partial data is diagnostic only')
    signal.signal(signal.SIGTERM, cancelled)
    return evaluation.main(argv, executor=execute)


if __name__ == '__main__':
    raise SystemExit(main())
