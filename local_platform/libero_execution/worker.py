"""Run the serial LIBERO suite through a private policy socket."""
import argparse
import hashlib
import json
import os
from pathlib import Path

from local_platform.native.policy_rpc import Client
from .suite import evaluate_suite

from .native import prepare


class RemotePolicy:
    def __init__(self, client):
        self.client = client

    def select_task(self, task_id):
        self.client.call('select_task', task_id)

    def reset(self):
        self.client.call('reset')

    def get_action(self, observation):
        return self.client.call('get_action', observation)


def run(config, socket_path, policy_identity, output):
    from local_platform.native.allocated_resources import configure_worker
    software_device = None
    if os.environ.get("SIM_PLATFORM_LIBERO_RENDERER") == "mesa":
        from local_platform.native.software_egl_driver import software_environment
        if any(os.environ.get(k) != v for k, v in software_environment().items()):
            raise ValueError("LIBERO CPU renderer lacks its measured Mesa configuration")
        from local_platform.generation.software_egl import configure_device
        software_device = configure_device()
        configure_worker()
    else:
        configure_worker('egl')
    output = Path(output).resolve(strict=True)
    path = output / 'native-result.json'
    if path.exists() or any(output.glob('task-*')):
        raise FileExistsError('Use a fresh LIBERO invocation output directory')
    tasks = prepare(config, output)
    client = Client(socket_path, policy_identity)
    try:
        result = evaluate_suite(config, tasks, RemotePolicy(client), output, software_device=software_device)
        policy_summary = client.call('summary')
    finally:
        client.close()
    result.update(schema='libero-vla-result.v1', configuration=config, policy_identity=policy_identity,
                  policy_summary=policy_summary, validation_status='NATIVE_RESULT_NOT_QUALIFIED')
    with path.open('x') as stream:
        json.dump(result, stream, indent=2, allow_nan=False)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--config', type=Path, required=True)
    parser.add_argument('--identity', required=True)
    parser.add_argument('--socket', type=Path, required=True)
    parser.add_argument('--policy-identity', required=True)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    with args.config.open('rb') as stream:
        raw = stream.read(4 * 1024**2 + 1)
    if len(raw) > 4 * 1024**2 or hashlib.sha256(raw).hexdigest() != args.identity:
        raise ValueError('LIBERO native request changed or exceeds its budget')
    run(json.loads(raw), args.socket, args.policy_identity, args.output)


if __name__ == '__main__':
    import multiprocessing
    multiprocessing.set_start_method('spawn')
    main()
