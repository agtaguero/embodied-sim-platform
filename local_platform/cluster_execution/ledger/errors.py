from local_platform.cluster_execution.models import AttemptConflict


class QueueFull(AttemptConflict):
    """A project or global queue has no remaining admission capacity."""
    http_status = 429


class AdmissionPaused(AttemptConflict):
    """The selected project is unavailable for admission."""
    http_status = 503


class UploadTooLarge(AttemptConflict):
    """A request exceeds the enrolled project's upload budget."""
    http_status = 413
