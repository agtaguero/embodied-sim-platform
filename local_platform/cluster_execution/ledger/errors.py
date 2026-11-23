from local_platform.cluster_execution.models import AttemptConflict


class QueueFull(AttemptConflict):
    """A project or global queue has no remaining admission capacity."""


class AdmissionPaused(AttemptConflict):
    """The selected project is unavailable for admission."""
