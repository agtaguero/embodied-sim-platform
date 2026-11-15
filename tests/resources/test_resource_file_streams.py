"""Interrupted downloads release the verified handle at response completion."""
import asyncio
from contextlib import contextmanager
import hashlib

from fastapi import FastAPI
import pytest
from starlette.requests import ClientDisconnect

from local_platform.resource_files.api import mount_resource_files_api
from local_platform.resource_files.service import CHUNK_BYTES


@pytest.fixture
def download(tmp_path):
    data = b"x" * (CHUNK_BYTES + 1)
    blob = tmp_path / "blob"
    blob.write_bytes(data)

    class Service:
        stream = None
        leased = False

        @property
        def gc(self):
            return self

        @contextmanager
        def lease(self):
            self.leased = True
            try:
                yield
            finally:
                self.leased = False

        def declaration(self, resource_id, version_id, path):
            return {"path": path, "size_bytes": len(data), "sha256": hashlib.sha256(data).hexdigest()}

        @contextmanager
        def open_verified(self, file):
            with blob.open("rb") as stream:
                self.stream = stream
                yield stream

    service = Service()
    app = FastAPI()
    router = mount_resource_files_api(app, service)
    endpoint = next(route.endpoint for route in router.routes
                    if route.path.endswith("/content") and "GET" in route.methods)
    response = endpoint("res_test", "ver_test", "blob.bin")
    assert service.stream is not None and not service.stream.closed
    return response, service


@pytest.mark.parametrize("failure_stage", ["start", "body"])
def test_download_closes_verified_handle_on_send_error(download, failure_stage):
    response, service = download

    async def run():
        async def receive():
            return {"type": "http.disconnect"}

        async def send(message):
            if message["type"] == "http.response." + failure_stage:
                raise OSError("connection closed")

        with pytest.raises(ClientDisconnect):
            await response({"type": "http", "asgi": {"spec_version": "2.4"}}, receive, send)
        # Keep the response alive: resource release must not depend on garbage collection.
        assert service.stream.closed
        assert not service.leased

    asyncio.run(run())


@pytest.mark.parametrize("disconnect_stage", ["before_body", "after_first_chunk"])
def test_download_closes_verified_handle_on_disconnect(download, disconnect_stage):
    response, service = download

    async def run():
        sent_body = asyncio.Event()

        async def receive():
            if disconnect_stage == "after_first_chunk":
                await sent_body.wait()
            return {"type": "http.disconnect"}

        async def send(message):
            if message["type"] == "http.response.body":
                sent_body.set()
                await asyncio.sleep(0)

        await response({"type": "http", "asgi": {"spec_version": "2.0"}}, receive, send)
        assert service.stream.closed
        assert not service.leased

    asyncio.run(run())
