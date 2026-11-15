"""Observe task robot/gripper identity after the official single reset."""
from .mimicgen import RecordingEnv
from ..robocasa_mimicgen_tasks_runtime import resolved_gripper_binding


class TaskRecordingEnv(RecordingEnv):
    """Inspect lazy robot instances after the generator's own single reset."""
    def __init__(self, env, *, expected_gripper, diagnostics, **kwargs):
        super().__init__(env, **kwargs)
        self.expected_gripper = expected_gripper
        self.diagnostics = diagnostics
        self.gripper_binding = None

    def reset(self, *args, **kwargs):
        result = super().reset(*args, **kwargs)
        self.gripper_binding = resolved_gripper_binding(self.env)
        self.diagnostics['resolved_gripper_binding'] = self.gripper_binding
        if self.gripper_binding != self.expected_gripper:
            raise ValueError('Resolved official gripper differs from the frozen task binding')
        return result
