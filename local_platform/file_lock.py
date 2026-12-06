"""Local cross-process locks with a distinct inode for each in-flight key."""
from contextlib import contextmanager
import fcntl
import os
import stat


@contextmanager
def keyed_file_lock(path, *, blocking=True):
    """A waiter that opened a retired inode rejoins the current queue for the key."""
    while True:
        fd = os.open(path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
        try:
            inode = os.fstat(fd)
            if not stat.S_ISREG(inode.st_mode):
                raise ValueError("Invalid lock file")
            try:
                fcntl.flock(fd, fcntl.LOCK_EX if blocking else fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                yield False
                return
            try:
                current = path.lstat()
            except FileNotFoundError:
                continue
            if not os.path.samestat(inode, current):
                continue
            try:
                yield True
            finally:
                path.unlink()
            return
        finally:
            os.close(fd)
