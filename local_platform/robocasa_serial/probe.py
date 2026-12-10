"""Inspect native source/runtime metadata without constructing environments."""
import argparse
import json
import os
from pathlib import Path

from ..robocasa_execution.reference import inspect_sequence


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source', type=Path, required=True)
    parser.add_argument('--split', choices=('pretrain', 'target'), required=True)
    parser.add_argument('--task', action='append', required=True)
    parser.add_argument('--seed', type=int, action='append', required=True)
    parser.add_argument('--manifest-only', action='store_true')
    args = parser.parse_args()
    os.environ.setdefault('MUJOCO_GL', 'egl')
    _, identity = inspect_sequence(args.source, args.task, args.split, args.seed[0], verify_assets=not args.manifest_only)
    if any(not 0 <= seed < 2**32 for seed in args.seed):
        raise ValueError('Native seed must be uint32')
    identities = {str(seed): {**identity, 'gym_kwargs': {'split': args.split, 'seed': seed}}
                  for seed in args.seed}
    print(json.dumps(identities, allow_nan=False))


if __name__ == '__main__':
    main()
