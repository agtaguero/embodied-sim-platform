"""Run the simulator-side qualification capture under the active attempt."""
from pathlib import Path
import subprocess
import time

from local_platform.cluster_execution.artifacts import ordinary
from local_platform.cluster_execution.pod import child_environment
from local_platform.installation_paths import NATIVE_BINDING_PATHS, installation_fields
from local_platform.native.supervised_process import SupervisedProcess


def paired_binding(context, settings, raw):
    """Resolve image paths exactly as the policy does, keeping data on the frozen mount."""
    binding = installation_fields(raw, NATIVE_BINDING_PATHS, context.runtime_root)
    mount = getattr(context, "model_mount", None)
    if not mount or binding.get("python") != settings["model_python"]:
        raise ValueError("Paired qualification requires its frozen model and policy interpreter")
    # The source and interpreter live in the peer image, not necessarily in this container.
    source = binding.get("source_root")
    if not source or not Path(source).is_relative_to(context.runtime_root):
        raise ValueError("Paired policy source must belong to the policy image")
    root = Path(mount["mount_root"])
    for field in ("model_root", "tokenizer_path", "checkpoint_root"):
        if field == "checkpoint_root" and field not in binding:
            continue
        if not binding.get(field):
            raise ValueError(f"Missing paired model path: {field}")
        name = Path(binding[field]).relative_to(root).as_posix()
        path = ordinary(root, name)
        if not (path.is_file() if field == "tokenizer_path" else path.is_dir()):
            raise ValueError(f"Invalid paired model path: {field}")
    return binding


def capture(context, args, folder, parent_pid_env, deadline):
    def check():
        context.check()
        if time.monotonic() >= deadline:
            raise TimeoutError("Native qualification capture exceeded validation_timeout")

    with (folder / "native.log").open("xb") as log:
        check()
        process = SupervisedProcess(
            args, receipt_path=folder / "capture-cleanup.json", cwd=context.runtime_root,
            env=child_environment(context.environment), stdin=subprocess.DEVNULL, stdout=log,
            stderr=subprocess.STDOUT, parent_pid_env=parent_pid_env,
        )
        try:
            while True:
                check()
                try:
                    returncode = process.wait(timeout=.5)
                    break
                except subprocess.TimeoutExpired:
                    continue
            if returncode:
                raise RuntimeError(f"Native qualification capture exited with status {returncode}")
        finally:
            process.stop_and_reap()
