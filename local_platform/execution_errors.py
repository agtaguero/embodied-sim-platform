"""Execution conflicts shared by persistence and cluster coordination."""

class ClusterExecutionError(RuntimeError):
    """A remote attempt could not satisfy its execution contract."""


class AttemptConflict(ClusterExecutionError):
    """An attempt or immutable execution identity conflicts with existing work."""


class AttemptFenced(AttemptConflict):
    """The caller is not the current, authenticated worker of this attempt."""
