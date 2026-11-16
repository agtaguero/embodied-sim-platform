"""Clients for the assembled application, which requires the access token."""
from fastapi.testclient import TestClient

TEST_TOKEN = "test-access-token-" + "0" * 32


def authenticated_client(app, **kwargs):
    headers = {"Authorization": "Bearer " + TEST_TOKEN, **kwargs.pop("headers", {})}
    return TestClient(app, headers=headers, **kwargs)
