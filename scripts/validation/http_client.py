"""Authenticated HTTP access for platform acceptance scripts, including bytes."""
from __future__ import annotations

import json
import os
from pathlib import Path
import urllib.request


ROOT = Path(__file__).resolve().parents[2]


def access_token(token_file=None):
    """Explicit file, deployment environment, or the selected instance's token."""
    token = os.environ.get("SIM_PLATFORM_AUTH_TOKEN") if token_file is None else None
    if token is None:
        path = Path(token_file) if token_file is not None else (
            Path(os.environ.get("SIM_PLATFORM_DATA", ROOT / ".local-data/platform")) / "auth-token")
        try:
            with path.open(encoding="utf-8") as stream:
                raw = stream.read(4098)
        except OSError as exc:
            raise ValueError("Cannot read the platform access token; set SIM_PLATFORM_AUTH_TOKEN "
                             "or use --auth-token-file for the target instance") from exc
        if len(raw) > 4097:
            raise ValueError("Platform access token file exceeds 4097 characters")
        token = raw.strip()
    if not 32 <= len(token) <= 4096 or not all(33 <= ord(value) <= 126 for value in token):
        raise ValueError("Platform access token must contain 32–4096 non-space ASCII characters")
    return token


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, request, file, code, message, headers, new_url):
        # These API paths are exact. Never forward their bearer token elsewhere.
        return None


class PlatformHTTP:
    def __init__(self, base_url, token_file=None):
        self.base_url = base_url.rstrip("/")
        self._token = access_token(token_file)
        self._opener = urllib.request.build_opener(NoRedirect())

    def open(self, path, *, body=None, headers=None, method=None, timeout=30):
        content = None if body is None else json.dumps(body).encode()
        request = urllib.request.Request(self.base_url + path, data=content, method=method,
            headers={"Content-Type": "application/json", **(headers or {}), "Authorization": "Bearer " + self._token})
        return self._opener.open(request, timeout=timeout)
