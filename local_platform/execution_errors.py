"""Execution conflicts shared by persistence and cluster coordination."""

class VersionReadUnavailable(OSError):
    """A fixed object version could not be checked because its store is unavailable."""


class ReplicaCacheStateError(ValueError):
    """The local replica cannot safely materialize a verified object revision."""


class QualificationRegistrationConflict(ValueError):
    """The selected model registration cannot accept another qualification."""


class QualificationProfileError(ValueError):
    """The trusted execution profile cannot qualify the requested model."""


class ClusterExecutionError(RuntimeError):
    """A remote attempt could not satisfy its execution contract."""


class AttemptConflict(ClusterExecutionError):
    """An attempt or immutable execution identity conflicts with existing work."""


class AttemptFenced(AttemptConflict):
    """The caller is not the current, authenticated worker of this attempt."""


class QueueFull(AttemptConflict):
    """A project or global queue has no remaining admission capacity."""
    http_status = 429


class AdmissionPaused(AttemptConflict):
    """The selected project is unavailable for admission."""
    http_status = 503


class UploadTooLarge(AttemptConflict):
    """A request exceeds the enrolled project's upload budget."""
    http_status = 413
