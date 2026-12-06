"""Immutable control and warmup scripts mounted beside the registered OpenPI policy."""
from hashlib import sha256
from pathlib import Path

from .artifacts import digest
from .models import AttemptFenced

_SOURCE = Path(__file__).resolve().parent
_FILES = {"robotwin_peer.py": _SOURCE / "paired_peer.py",
          "prewarm_policy.py": _SOURCE.parent / "cluster_pod" / "prewarm_policy.py"}


def transport_sha256():
    return digest({name: path.read_text() for name, path in _FILES.items()})


def peer_sources(expected, stored=None):
    """Recover an existing immutable request using the digest in its own envelope."""
    scripts = {name: path.read_text() for name, path in _FILES.items()} if stored is None else stored
    if set(scripts) == set(_FILES) and all(isinstance(value, str) for value in scripts.values()):
        actual = digest(scripts)
    elif stored is not None and set(scripts) == {"robotwin_peer.py"} and isinstance(scripts["robotwin_peer.py"], str):
        # Earlier requests carried a single script and its raw SHA-256.
        actual = sha256(scripts["robotwin_peer.py"].encode()).hexdigest()
    else:
        raise AttemptFenced("Unexpected OpenPI peer transport files")
    if actual != expected:
        raise AttemptFenced("OpenPI peer transport differs from its frozen profile")
    return scripts
