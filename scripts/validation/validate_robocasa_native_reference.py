"""Bounded development execution of the unchanged official RoboCasa evaluator.

Run with the isolated RoboCasa interpreter. This does not grant qualification
or replace a frontend-created full evaluation. Output must be a new directory.
"""
import argparse
import hashlib
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.dont_write_bytecode = True

from local_platform.native_processes import OwnedProcesses
from local_platform.robocasa_execution import reference
from local_platform.robocasa_execution.policy import binding_identity
from local_platform.robocasa_execution.process import JsonPolicyProcess


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source', type=Path, required=True)
    parser.add_argument('--binding', type=Path, required=True)
    parser.add_argument('--task', action='append', required=True)
    parser.add_argument('--split', choices=('pretrain', 'target'), default='pretrain')
    parser.add_argument('--episodes', type=int, default=1)
    parser.add_argument('--seed', type=int, default=7)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    binding = json.loads(args.binding.read_text())
    args.output.mkdir(parents=True, exist_ok=False)
    output = args.output.resolve()
    # Fail on missing native imports before paying for model initialization.
    reference.load_evaluator(binding['source_root'])
    command = [binding['python'], '-u', '-m', 'local_platform.robocasa_execution.policy',
               'worker', '--binding', str(args.binding.resolve())]
    with OwnedProcesses(output / 'policy-processes.json') as owner:
        with JsonPolicyProcess(command, binding_identity(binding), startup_timeout=300, timeout=120,
                               stderr_path=output / 'policy.log', process_starting=owner.starting,
                               process_started=owner.started, bind_parent=True) as policy:
            result = reference.evaluate(args.source, binding['source_root'],
                [{'task_id': task, 'episodes': args.episodes} for task in args.task], policy, output,
                split=args.split, seed=args.seed)
            result['final_policy_state'] = policy.export_state()
    result.update(bridge_sha256=hashlib.sha256(Path(reference.__file__).read_bytes()).hexdigest(),
                  model_binding_sha256=binding_identity(binding), scope='development_native_reference')
    with (output / 'result.json').open('x') as stream:
        json.dump(result, stream, indent=2, allow_nan=False)
        stream.write('\n')
    print(json.dumps({key: result[key] for key in ('completed_episodes', 'successes', 'scope')}))


if __name__ == '__main__':
    main()
