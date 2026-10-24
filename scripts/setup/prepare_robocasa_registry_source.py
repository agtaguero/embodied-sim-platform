#!/usr/bin/env python3
"""Prepare one reviewed RoboCasa archive with the source runtime's PyArrow/NumPy."""
import argparse
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from local_platform.generation.robocasa_registry_sources import prepare


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source-id', required=True)
    parser.add_argument('--archive', type=Path, required=True)
    parser.add_argument('--runtime-root', type=Path, default=ROOT)
    args = parser.parse_args()
    result = prepare(args.source_id, args.runtime_root, args.archive)
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
