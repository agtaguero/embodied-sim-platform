"""Inspect native source/runtime metadata without constructing environments."""
import argparse
import json
import os
from pathlib import Path

from ..robocasa_execution.reference import inspect_configuration


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source', type=Path, required=True)
    parser.add_argument('--split', choices=('pretrain', 'target'), required=True)
    parser.add_argument('--task', action='append', required=True)
    parser.add_argument('--seed', type=int, action='append', required=True)
    args = parser.parse_args()
    os.environ.setdefault('MUJOCO_GL', 'egl')
    identities = {str(seed): {task: inspect_configuration(args.source, task, args.split, seed)[1]
                             for task in args.task} for seed in args.seed}
    print(json.dumps(identities, allow_nan=False))


if __name__ == '__main__':
    main()
