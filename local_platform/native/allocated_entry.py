"""Run a frozen upstream entrypoint after binding the worker's allocated device."""
import argparse
import os
from pathlib import Path
import runpy
import sys

from .allocated_resources import configure_worker, configure_isaaclab


def entry_argv(python, script, renderer):
    return [str(python), "-u", "-m", "local_platform.native.allocated_entry",
            "--renderer", renderer, str(script)]


def _bind_reexec(script, renderer):
    """Keep upstream self-restarts inside the same resource boundary."""
    original = os.execv
    target = Path(script).resolve()

    def execute(path, arguments):
        if (Path(path).resolve() == Path(sys.executable).resolve() and len(arguments) > 1
                and Path(arguments[1]).resolve() == target):
            arguments = [arguments[0], "-m", "local_platform.native.allocated_entry",
                         "--renderer", renderer, *arguments[1:]]
        return original(path, arguments)

    os.execv = execute


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--renderer", choices=("sapien", "egl", "kit"), required=True)
    parser.add_argument("script")
    parser.add_argument("arguments", nargs=argparse.REMAINDER)
    args = parser.parse_args()
    if args.renderer == "kit":
        configure_isaaclab()
    else:
        configure_worker(args.renderer)
    _bind_reexec(args.script, args.renderer)
    sys.argv = [args.script, *args.arguments]
    runpy.run_path(args.script, run_name="__main__")


if __name__ == "__main__":
    main()
