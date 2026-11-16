"""Run the original LIBERO task sequence through a private policy socket."""
import argparse
import hashlib
import json
from pathlib import Path

from local_platform.native.policy_rpc import Client
from .metric_evidence import evaluate_sequence
from .reference import MetricAlgorithm
from .native import prepare


def run(config, socket_path, policy_identity, output):
    from local_platform.native.allocated_resources import configure_worker
    configure_worker('egl')
    output = Path(output).resolve(strict=True)
    path = output / 'native-result.json'
    if path.exists() or any(output.glob('task-*')):
        raise FileExistsError('Use a fresh LIBERO invocation output directory')
    cfg, selections = prepare(config, output)
    client = Client(socket_path, policy_identity)
    try:
        result = evaluate_sequence(config['inputs']['source']['source_path'], cfg, MetricAlgorithm(client),
                                   selections, output, seed=config['seed'], run_id=config['run_id'],
                                   capture=config['capture_video'])
        policy_summary = client.call('summary')
    finally:
        client.close()
    result.update(schema='libero-native-result.v1', configuration=config, policy_identity=policy_identity,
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
