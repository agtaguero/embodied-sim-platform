"""Pinned local reads for native evidence which can change while a worker runs."""
import json
import os
import stat
from contextlib import contextmanager

from starlette.responses import FileResponse

_DIR = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
_READ = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK


@contextmanager
def _directories(parts, parent=None):
    """Pin each directory component; workers can create and replace files while we read."""
    fd = os.open(parts[0], _DIR, dir_fd=parent)
    try:
        for part in parts[1:]:
            child = os.open(part, _DIR, dir_fd=fd)
            os.close(fd)
            fd = child
        yield fd
    finally:
        os.close(fd)


def _read_record(directory, name, limit):
    with os.fdopen(os.open(name, _READ, dir_fd=directory), "rb") as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or not 0 < info.st_size <= limit:
            raise ValueError("Invalid native evidence file")
        data = stream.read(info.st_size + 1)
        if len(data) != info.st_size:
            raise ValueError("Native evidence changed while being read")
        return json.loads(data)


def _finalized_mp4(fd):
    # The pinned evaluator calls imageio.mimwrite after each rollout. Its ffmpeg
    # muxer finalizes the mdat length and appends moov on close. Never read mdat.
    info = os.fstat(fd)
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        return False
    offset, has_media = 0, False
    for _ in range(32):
        header = os.pread(fd, 24, offset)
        if len(header) < 8:
            return False
        length, kind = int.from_bytes(header[:4], "big"), header[4:8]
        prefix = 8
        if length == 1:
            length, prefix = int.from_bytes(header[8:16], "big"), 16
        if length < prefix or offset + length > info.st_size or (offset == 0 and kind != b"ftyp"):
            return False
        if kind == b"mdat" and length > prefix:
            has_media = True
        if kind == b"moov":
            return (has_media and length >= prefix + 8 and header[prefix + 4:prefix + 8] == b"mvhd"
                    and offset + length == info.st_size)
        offset += length
    return False


class _PinnedVideo(FileResponse):
    def __init__(self, clip, filename):
        self.clip = os.fdopen(os.dup(clip.fileno()), "rb")
        super().__init__(f"/proc/self/fd/{self.clip.fileno()}", media_type="video/mp4",
                         filename=filename, content_disposition_type="inline",
                         headers={"Cache-Control": "private, no-store"})

    async def __call__(self, scope, receive, send):
        try:
            # Stream in this process; an ASGI server must not reopen this descriptor path elsewhere.
            extensions = dict(scope.get("extensions", {}))
            extensions.pop("http.response.pathsend", None)
            await super().__call__({**scope, "extensions": extensions}, receive, send)
        finally:
            self.clip.close()
