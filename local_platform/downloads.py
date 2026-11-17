"""HTTP download headers shared by the streaming file endpoints."""
from urllib.parse import quote


def attachment(name: str) -> str:
    """A Content-Disposition value safe for any file name (RFC 6266 / RFC 5987)."""
    return "attachment; filename*=UTF-8''" + quote(name.rsplit("/", 1)[-1], safe="")
