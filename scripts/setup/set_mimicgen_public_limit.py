#!/usr/bin/env python3
"""Set one task's optional public source pool size for subsequent plans."""
import argparse
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from local_platform.data_assets.dataset import atomic_json
from local_platform.generation.robocasa_mimicgen_public.binding import check_limit, limit_path, task_settings


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('task')
    parser.add_argument('source_limit', type=int)
    parser.add_argument('--runtime-root', type=Path, default=ROOT)
    args = parser.parse_args()
    task_settings(args.task)
    limit = check_limit(args.source_limit)
    path = limit_path(args.runtime_root.resolve(), args.task)
    atomic_json(path, {'source_limit': limit})
    print(f'{args.task}: {limit} public source demonstrations')


if __name__ == '__main__':
    main()
