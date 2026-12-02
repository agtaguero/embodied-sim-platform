"""Copy and retire content-addressed manifests within one OCI Distribution registry."""

import hashlib
import json
import re
from urllib.error import HTTPError
from urllib.parse import urlencode, urljoin, urlsplit
from urllib.request import Request, urlopen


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


class Registry:
    def __init__(self, url):
        addr = urlsplit(url)
        if (addr.scheme not in {"http", "https"} or not addr.hostname or addr.username is not None
                or addr.path not in {"", "/"} or addr.query or addr.fragment):
            raise ValueError("Expected the origin of the private registry writer")
        self.url = url.rstrip("/")

    def request(self, method, path, data=None, content_type=None, missing=False):
        headers = {"Accept": ", ".join((*INDEX, *MANIFEST))}
        if content_type:
            headers["Content-Type"] = content_type
        req = Request(self.url + path, data=data, headers=headers, method=method)
        try:
            with urlopen(req, timeout=30) as response:
                return response.status, response.headers, response.read()
        except HTTPError as exc:
            if missing and exc.code == 404:
                return 404, exc.headers, b""
            raise

    def tags(self, repo):
        path = f"/v2/{repo}/tags/list?n=100"
        seen = set()
        tags = set()
        while path:
            if path in seen:
                raise ValueError(f"Registry repeated a page of tags for {repo}")
            seen.add(path)
            status, headers, data = self.request("GET", path, missing=True)
            if status == 404 and len(seen) == 1:
                return set()
            if status != 200:
                raise ValueError(f"Incomplete tag list for {repo}")
            page = json.loads(data)
            if page["name"] != repo:
                raise ValueError(f"Unexpected tag list for {repo}")
            tags.update(page["tags"] or [])
            link = headers.get("Link")
            if not link:
                break
            match = re.fullmatch(r'<([^>]+)>;\s*rel="next"', link)
            if not match:
                raise ValueError("Invalid registry pagination link")
            next_url = urlsplit(urljoin(self.url + path, match[1]))
            if next_url.netloc != urlsplit(self.url).netloc or next_url.path != f"/v2/{repo}/tags/list":
                raise ValueError("Unexpected registry pagination URL")
            path = next_url.path + "?" + next_url.query
        return tags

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

    def copy(self, source, digest, dest, tag):
        identity, mime, raw = self.manifest(source, digest)
        old = self.manifest(dest, tag, missing=True)
        if old and old[0] != identity:
            raise ValueError(f"Immutable release tag changed: {dest}:{tag}")
        doc = json.loads(raw)
        if mime in INDEX:
            for child in doc["manifests"]:
                self.copy(source, child["digest"], dest, child["digest"])
        else:
            for blob in [doc["config"], *doc["layers"]]:
                ident = blob["digest"]
                if not DIGEST.fullmatch(ident):
                    raise ValueError("Unexpected blob digest")
                link = f"/v2/{dest}/blobs/{ident}"
                status, headers, _ = self.request("HEAD", link, missing=True)
                if status == 404:
                    query = urlencode({"from": source, "mount": ident})
                    status, _, _ = self.request("POST", f"/v2/{dest}/blobs/uploads/?{query}", b"")
                    if status != 201:
                        raise ValueError(f"Registry could not mount {source}@{ident} in {dest}")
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
