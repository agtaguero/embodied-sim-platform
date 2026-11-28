"""Load the fixed transport used with the registered OpenPI image."""
from hashlib import sha256
from pathlib import Path

SOURCE = Path(__file__).with_name("paired_peer.py")


def transport_sha256():
    return sha256(SOURCE.read_bytes()).hexdigest()


def peer_source(expected):
    raw = SOURCE.read_bytes()
    if sha256(raw).hexdigest() != expected:
        raise ValueError("OpenPI peer transport changed after profile admission")
    return raw.decode()
