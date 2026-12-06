"""Run the simulator-side qualification capture under the active attempt."""
import subprocess
import time

from local_platform.cluster_execution.pod import child_environment
from local_platform.native.supervised_process import SupervisedProcess


def capture(context, args, folder, parent_pid_env, deadline):
    with (folder / "native.log").open("xb") as log:
        process = SupervisedProcess(
            args, receipt_path=folder / "capture-cleanup.json", cwd=context.runtime_root,
            env=child_environment(context.environment), stdin=subprocess.DEVNULL, stdout=log,
            stderr=subprocess.STDOUT, parent_pid_env=parent_pid_env,
        )
        try:
            while True:
                context.check()
                if time.monotonic() >= deadline:
                    raise TimeoutError("Native qualification capture exceeded validation_timeout")
                try:
                    returncode = process.wait(timeout=.5)
                    break
                except subprocess.TimeoutExpired:
                    continue
            if returncode:
                raise RuntimeError(f"Native qualification capture exited with status {returncode}")
        finally:
            process.stop_and_reap()
