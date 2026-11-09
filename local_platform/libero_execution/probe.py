"""Inspect a LIBERO task sequence without constructing environments or policies."""
import argparse
from contextlib import redirect_stdout
import json
import sys
import tempfile

from .native import inspect_inputs


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--task', action='append', required=True)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix='libero-native-probe-') as workspace:
        with redirect_stdout(sys.stderr):
            inputs = inspect_inputs(args.task, workspace)
    print(json.dumps(inputs, allow_nan=False))


if __name__ == '__main__':
    main()
