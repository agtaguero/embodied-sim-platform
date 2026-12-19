"""HTTP download helpers shared by the streaming file endpoints."""
from urllib.parse import quote

from anyio import CancelScope
from starlette.concurrency import run_in_threadpool


def attachment(name: str) -> str:
    """A Content-Disposition value safe for any file name (RFC 6266 / RFC 5987)."""
    return "attachment; filename*=UTF-8''" + quote(name.rsplit("/", 1)[-1], safe="")


async def close_transfer(handle):
    # Disconnects can cancel the request while its storage reservation still needs releasing.
    with CancelScope(shield=True):
        await run_in_threadpool(handle.close)
