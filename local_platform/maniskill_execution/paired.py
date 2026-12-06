"""Control the attempt's CPU PPO companion and its single inference stream."""
import json
import subprocess
import tempfile
import time

from local_platform.cluster_execution.worker import bootstrap
from local_platform.execution_capacity.gpu import child_environment
from local_platform.libero_execution.paired import CONTROL, Simulator, channel_identity, main
from local_platform.native.environment import allowed_environment
from local_platform.runtime_paths import runtime_python
from .paired_policy import SOCKET


class Policy(Simulator):
    def __init__(self, envelope, pod_uid, project, output_root):
        super().__init__(envelope, pod_uid, project, output_root)
        self.channel = channel_identity(envelope, pod_uid)
        self.inspected = None

    def attest(self):
        evidence = bootstrap(self.topology["policy_resources"], CONTROL.parent)
        return {**evidence, "image_digest": self.topology["policy_image"]}

    def command(self, operation, checkpoint_id):
        if checkpoint_id != self.topology["checkpoint_id"]:
            raise ValueError("ManiSkill plan differs from the checkpoint fixed by this profile")
        module = ("local_platform.maniskill_execution.paired_visual_policy"
                  if self.topology["adapter"] == "maniskill-rgb-sac"
                  else "local_platform.maniskill_execution.paired_policy")
        return [str(runtime_python(self.project, "maniskill")), "-u", "-m", module, operation, checkpoint_id]

    def environment(self):
        slots = self.topology["policy_resources"]["cpu_slots"]
        return child_environment(None, allowed_environment(), cpu_slots=slots)

    def inspect(self, checkpoint_id):
        with tempfile.TemporaryFile() as errors:
            result = subprocess.run(self.command("inspect", checkpoint_id), env=self.environment(), stderr=errors,
                                    stdout=subprocess.PIPE, timeout=self.envelope["deadline_seconds"])
            if result.returncode:
                errors.seek(max(0, errors.tell() - 2048))
                raise RuntimeError("ManiSkill checkpoint inspection failed: " + errors.read().decode(errors="replace"))
        self.inspected = json.loads(result.stdout)
        return self.inspected

    def start(self, checkpoint_id):
        if self.envelope["handler"] != "service.native" or self.child or (self.inspected or {}).get("checkpoint_id") != checkpoint_id:
            raise ValueError("Start one inspected ManiSkill policy per native run")
        wall = self.envelope["deadline_seconds"]
        self.log = tempfile.TemporaryFile()
        self.child = subprocess.Popen([*self.command("serve", checkpoint_id), self.channel, str(wall)],
                                      env=self.environment(), stderr=self.log, start_new_session=True)
        deadline = time.monotonic() + self.envelope["profile_snapshot"]["budgets"]["startup_seconds"]
        while self.child.poll() is None and time.monotonic() < deadline:
            if SOCKET.is_socket():
                return self.channel
            time.sleep(.05)
        self.log.seek(max(0, self.log.tell() - 2048))
        raise RuntimeError("ManiSkill policy failed to open its socket: " + self.log.read(2048).decode(errors="replace"))

    def stop(self):
        try:
            return super().stop()
        finally:
            if getattr(self, "log", None):
                self.log.close()


if __name__ == "__main__":
    main(Policy)
