"""Detect writes and inode replacement across a Linux verification session."""
import ctypes
import os


_LIBC = ctypes.CDLL(None, use_errno=True)
# inotify.h: IN_MODIFY | IN_ATTRIB | IN_DELETE_SELF | IN_MOVE_SELF | IN_DONT_FOLLOW
_WATCH_MASK = 0x0002 | 0x0004 | 0x0400 | 0x0800 | 0x02000000


class FileChanges:
    """A nonblocking event queue, including changes within one filesystem clock tick."""

    def __init__(self):
        fd = _LIBC.inotify_init1(os.O_CLOEXEC | os.O_NONBLOCK)
        if fd < 0:
            err = ctypes.get_errno()
            raise OSError(err, os.strerror(err))
        self._events = os.fdopen(fd, "rb", buffering=0)
        self._changed = False

    def watch(self, path):
        if _LIBC.inotify_add_watch(self._events.fileno(), os.fsencode(path), _WATCH_MASK) < 0:
            err = ctypes.get_errno()
            raise OSError(err, os.strerror(err), path)

    def changed(self):
        # Any event invalidates the session, including queue overflow or watch removal.
        self._changed = self._changed or bool(self._events.read(4096))
        return self._changed

    def close(self):
        self._events.close()
