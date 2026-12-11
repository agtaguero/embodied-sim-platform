"""Read published manifests for the control plane and managed file checks."""
from . import dataset


def read_manifest(directory):
    """Keep shape failures in the same error path as checksum failures.

    The reader shared with native execution assumes a JSON object. Translate
    only its failed lookup on a JSON scalar or array, without a second read.
    """
    try:
        return dataset.read_manifest(directory)
    except AttributeError as exc:
        if exc.name != "get" or type(exc.obj) not in (list, str, int, float, bool, type(None)):
            raise
        raise ValueError("Dataset manifest must be a JSON object") from exc
