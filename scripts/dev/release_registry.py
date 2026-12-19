"""Copy and retire content-addressed manifests between OCI Distribution registries."""

import base64
from contextlib import contextmanager
import hashlib
import json
import re
import ssl
import time
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import urlencode, urljoin, urlsplit
from urllib.request import HTTPRedirectHandler, HTTPSHandler, Request, build_opener


DIGEST = re.compile(r"sha256:[0-9a-f]{64}\Z")
REPO = re.compile(r"[a-z0-9]+(?:[._-][a-z0-9]+)*(?:/[a-z0-9]+(?:[._-][a-z0-9]+)*)*\Z")
MANIFEST = ("application/vnd.oci.image.manifest.v1+json",
            "application/vnd.docker.distribution.manifest.v2+json")
INDEX = ("application/vnd.oci.image.index.v1+json",
         "application/vnd.docker.distribution.manifest.list.v2+json")


def split_ref(ref):
    repo, sep, digest = ref.partition("@")
    if not sep or not REPO.fullmatch(repo) or not DIGEST.fullmatch(digest):
        raise ValueError(f"Expected a registry-relative repository@sha256 reference: {ref}")
    return repo, digest


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


class Registry:
    def __init__(self, url, credentials=None, ca=None, upload_mibps=None):
        addr = urlsplit(url)
        if (addr.scheme not in {"http", "https"} or not addr.hostname or addr.username is not None
                or addr.path not in {"", "/"} or addr.query or addr.fragment):
            raise ValueError("Expected the origin of the private registry writer")
        self.url = url.rstrip("/")
        self.upload_limit = None if upload_mibps is None else float(upload_mibps) * 1024**2
        if self.upload_limit is not None and self.upload_limit <= 0:
            raise ValueError("Upload bandwidth must be positive")

        self.headers = {"Accept": ", ".join((*INDEX, *MANIFEST))}
        self.context = ssl.create_default_context(cafile=str(ca)) if ca else None
        if credentials:
            if addr.scheme == "http" and addr.hostname not in {"localhost", "127.0.0.1", "::1"}:
                raise ValueError("Credentials require TLS or a loopback writer")
            path = Path(credentials)
            if path.stat().st_mode & 0o077:
                raise ValueError("Registry credential file must be private")
            auth = json.loads(path.read_bytes())
            pair = (auth["username"] + ":" + auth["password"]).encode()
            self.headers["Authorization"] = "Basic " + base64.b64encode(pair).decode()

    def open(self, method, path, data=None, content_type=None, size=None):
        headers = dict(self.headers)
        if content_type:
            headers["Content-Type"] = content_type
        if size is not None:
            headers["Content-Length"] = str(size)
        request = Request(self.url + path, data=data, headers=headers, method=method)
        # A credential belongs to this origin only. Our private filesystem backends
        # serve blobs directly and never require redirects to object storage.
        opener = build_opener(NoRedirect(), HTTPSHandler(context=self.context))
        return opener.open(request, timeout=120)

    def request(self, method, path, data=None, content_type=None, missing=False):
        try:
            with self.open(method, path, data, content_type) as response:
                return response.status, response.headers, response.read()
        except HTTPError as exc:
            if missing and exc.code == 404:
                return 404, exc.headers, b""
            raise

    def listing(self, resource, field, repo=None):
        path = resource + "?n=100"
        seen, entries = set(), set()
        while path:
            if path in seen:
                raise ValueError(f"Registry repeated a page for {resource}")
            seen.add(path)
            status, headers, data = self.request("GET", path, missing=repo is not None)
            if status == 404 and len(seen) == 1:
                return set()
            page = json.loads(data)
            if status != 200 or (repo is not None and page.get("name") != repo):
                raise ValueError(f"Incomplete registry listing for {resource}")
            entries.update(page[field] or [])
            link = headers.get("Link")
            if not link:
                break
            match = re.fullmatch(r'<([^>]+)>;\s*rel="next"', link)
            if not match:
                raise ValueError("Invalid registry pagination link")
            next_url = urlsplit(urljoin(self.url + path, match[1]))
            if (next_url.scheme, next_url.netloc, next_url.path) != (
                urlsplit(self.url).scheme, urlsplit(self.url).netloc, resource
            ):
                raise ValueError("Unexpected registry pagination URL")
            path = next_url.path + "?" + next_url.query
        return entries

    def tags(self, repo):
        return self.listing(f"/v2/{repo}/tags/list", "tags", repo)

    def repositories(self):
        repos = self.listing("/v2/_catalog", "repositories")
        if any(not REPO.fullmatch(repo) for repo in repos):
            raise ValueError("Invalid repository name in registry catalog")
        return repos

    def manifest(self, repo, ref, missing=False):
        status, headers, body = self.request("GET", f"/v2/{repo}/manifests/{ref}", missing=missing)
        if status == 404:
            return None
        digest = "sha256:" + hashlib.sha256(body).hexdigest()
        mime = headers.get_content_type()
        if (status != 200 or mime not in (*MANIFEST, *INDEX) or digest != headers.get("Docker-Content-Digest")
                or (DIGEST.fullmatch(ref) and digest != ref)):
            raise ValueError(f"Manifest identity mismatch: {repo}@{ref}")
        return digest, mime, body

    def closure(self, repo, ref):
        digest, mime, raw = self.manifest(repo, ref)
        found = {digest}
        if mime in INDEX:
            for child in json.loads(raw)["manifests"]:
                found.update(self.closure(repo, child["digest"]))
        return found

    def retirement_order(self, repo, digest):
        # Remove obsolete index children first. Their parent's tag permits discovery on retry.
        manifest = self.manifest(repo, digest, missing=True)
        if manifest:
            _, mime, body = manifest
            if mime in INDEX:
                for child in json.loads(body)["manifests"]:
                    yield from self.retirement_order(repo, child["digest"])
            yield digest

    @contextmanager
    def open_blob(self, repo, digest, size):
        with self.open("GET", f"/v2/{repo}/blobs/{digest}") as stream:
            if stream.headers.get("Docker-Content-Digest") != digest or int(stream.headers["Content-Length"]) != size:
                raise ValueError(f"Source blob differs: {repo}@{digest}")
            yield stream

    def upload_blob(self, origin, source, dest, blob):
        sha, size = blob["digest"], blob["size"]
        status, headers, _ = self.request("POST", f"/v2/{dest}/blobs/uploads/", b"")
        where = urlsplit(urljoin(self.url, headers["Location"]))
        endpoint = urlsplit(self.url)
        if (status != 202 or (where.scheme, where.netloc) != (endpoint.scheme, endpoint.netloc)
                or not where.path.startswith(f"/v2/{dest}/blobs/uploads/")):
            raise ValueError("Invalid registry upload location")
        path = where.path + "?" + (where.query + "&" if where.query else "") + urlencode({"digest": sha})
        with origin.open_blob(source, sha, size) as stream:
            # The local archive may have changed since the approval inventory. Check while streaming.
            def blocks():
                start, sent = time.monotonic(), 0
                hasher = hashlib.sha256()
                for block in iter(lambda: stream.read(256 * 1024), b""):
                    sent += len(block)
                    hasher.update(block)
                    if sent > size or (sent == size and "sha256:" + hasher.hexdigest() != sha):
                        raise ValueError(f"Source blob digest changed: {source}@{sha}")
                    if self.upload_limit:
                        time.sleep(max(0, sent / self.upload_limit - (time.monotonic() - start)))
                    yield block
                if sent != size or (not sent and "sha256:" + hasher.hexdigest() != sha):
                    raise ValueError(f"Incomplete source blob: {source}@{sha}")
            with self.open("PUT", path, blocks(), "application/octet-stream", size) as result:
                if result.status != 201:
                    raise ValueError(f"Registry rejected {dest}@{sha}")

    def copy(self, source, digest, dest, tag, *, origin=None):
        origin = origin or self
        identity, mime, raw = origin.manifest(source, digest)
        old = self.manifest(dest, tag, missing=True)
        if old and old[0] != identity:
            raise ValueError(f"Immutable release tag changed: {dest}:{tag}")
        doc = json.loads(raw)
        if mime in INDEX:
            for child in doc["manifests"]:
                self.copy(source, child["digest"], dest, child["digest"], origin=origin)
        else:
            for blob in [doc["config"], *doc["layers"]]:
                ident = blob["digest"]
                if not DIGEST.fullmatch(ident):
                    raise ValueError("Unexpected blob digest")
                link = f"/v2/{dest}/blobs/{ident}"
                status, headers, _ = self.request("HEAD", link, missing=True)
                if status == 404:
                    if origin.url == self.url:
                        query = urlencode({"from": source, "mount": ident})
                        status, _, _ = self.request("POST", f"/v2/{dest}/blobs/uploads/?{query}", b"")
                        if status != 201:
                            raise ValueError(f"Registry could not mount {source}@{ident} in {dest}")
                    else:
                        self.upload_blob(origin, source, dest, blob)
                    _, headers, _ = self.request("HEAD", link)
                if int(headers["Content-Length"]) != blob["size"] or headers.get("Docker-Content-Digest") != ident:
                    raise ValueError(f"Blob readback differs: {dest}@{ident}")
        if old is None:
            status, _, _ = self.request("PUT", f"/v2/{dest}/manifests/{tag}", raw, mime)
            if status != 201:
                raise ValueError(f"Manifest publication failed: {dest}:{tag}")
        if self.manifest(dest, tag)[0] != digest or self.manifest(dest, digest)[0] != digest:
            raise ValueError(f"Published digest differs: {dest}:{tag}")

    def retire(self, repo, digest):
        if not REPO.fullmatch(repo) or not DIGEST.fullmatch(digest):
            raise ValueError("A deletion needs an exact repository and manifest digest")
        status, _, _ = self.request("DELETE", f"/v2/{repo}/manifests/{digest}", missing=True)
        if status not in {202, 404} or self.manifest(repo, digest, missing=True) is not None:
            raise ValueError(f"Manifest still available: {repo}@{digest}")
