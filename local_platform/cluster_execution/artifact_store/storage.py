"""Fixed-version S3 operations. Keys are minted by the upload repository."""

from __future__ import annotations

from contextlib import closing, contextmanager
import hashlib
import json
from pathlib import Path
from urllib.parse import urlsplit

from local_platform.cluster_execution.artifacts import relative
from local_platform.execution_errors import VersionReadUnavailable

MIB = 1024**2
MAX_PARTS = 10000


class ObjectVersionMissing(ValueError):
    """The storage response confirmed that the exact version is gone."""


def version_identity(value):
    if (
        not isinstance(value, str)
        or not value
        or value == "null"
        or len(value) > 1024
        or any(ord(c) < 32 for c in value)
    ):
        raise ValueError("Object storage did not supply an immutable version")
    return value


def file_plan(files, maximum):
    from local_platform.cluster_execution.artifacts import MAX_FILES
    import re

    if not isinstance(files, list) or len(files) > MAX_FILES:
        raise ValueError("File inventory exceeds the artifact limit")
    result, paths, directories, total = [], set(), set(), 0
    for item in files:
        if not isinstance(item, dict) or set(item) != {"path", "size_bytes", "sha256"}:
            raise ValueError("An artifact file needs its path, size and SHA256")
        name, size, checksum = relative(item["path"]), item["size_bytes"], item["sha256"]
        parts = name.split("/")
        if (
            len(name.encode()) > 1024
            or any(len(p.encode()) > 255 for p in parts)
            or name in paths
            or name in directories
            or type(size) is not int
            or not 0 <= size <= 5 * 1024**4
            or not isinstance(checksum, str)
            or not re.fullmatch(r"[0-9a-f]{64}", checksum)
        ):
            raise ValueError("Invalid or conflicting file in artifact inventory")
        prefixes = {"/".join(parts[:i]) for i in range(1, len(parts))}
        if prefixes & paths:
            raise ValueError("An artifact path traverses a file")
        paths.add(name)
        directories.update(prefixes)
        total += size
        if total > maximum:
            raise ValueError("Declared artifact exceeds its byte budget")
        result.append(dict(item))
    return sorted(result, key=lambda r: r["path"])


def _endpoint(value, allow_http):
    parsed = urlsplit(value)
    if (
        parsed.scheme not in ({"https", "http"} if allow_http else {"https"})
        or not parsed.hostname
        or parsed.username
        or parsed.password
        or parsed.query
        or parsed.fragment
        or parsed.path not in {"", "/"}
    ):
        raise ValueError("Invalid administrator object storage endpoint")
    return value.rstrip("/")


class S3Versions:
    def __init__(self, file, *, allow_http=False):
        import boto3
        from botocore.config import Config

        config = json.loads(Path(file).read_bytes())
        endpoint = _endpoint(config["endpoint_url"], allow_http)
        settings = dict(
            region_name=config["region"],
            aws_access_key_id=config["access_key_id"],
            aws_secret_access_key=config["secret_access_key"],
            config=Config(
                signature_version="s3v4",
                s3={"addressing_style": "path"},
                retries={"total_max_attempts": 1},
                connect_timeout=5,
                read_timeout=60,
            ),
        )
        if config.get("session_token"):
            settings["aws_session_token"] = config["session_token"]
        self.bucket = config["bucket"]
        self.client = boto3.client("s3", endpoint_url=endpoint, **settings)
        signing = _endpoint(config.get("signing_endpoint_url", endpoint), allow_http)
        self.signer = self.client if signing == endpoint else boto3.client("s3", endpoint_url=signing, **settings)
        worker_endpoint = _endpoint(config.get("worker_endpoint_url", signing), allow_http)
        if worker_endpoint == signing:
            self.worker_signer = self.signer
        elif worker_endpoint == endpoint:
            self.worker_signer = self.client
        else:
            self.worker_signer = boto3.client("s3", endpoint_url=worker_endpoint, **settings)
        if self.client.get_bucket_versioning(Bucket=self.bucket).get("Status") != "Enabled":
            self.close()
            raise ValueError("Artifact storage requires enabled bucket versioning")

    def close(self):
        if self.worker_signer is not self.client and self.worker_signer is not self.signer:
            self.worker_signer.close()
        self.client.close()
        if self.signer is not self.client:
            self.signer.close()

    def exact(self, key, version, size, sha256, *, output=None):
        with closing(self.chunks(key, version, size, sha256)) as stream:
            for block in stream:
                if output is not None:
                    output.write(block)
        return size

    @contextmanager
    def _version_errors(self):
        from botocore.exceptions import ClientError, ConnectionError as S3ConnectionError, HTTPClientError, IncompleteReadError

        try:
            yield
        except ClientError as exc:
            code = exc.response.get("Error", {}).get("Code")
            metadata = exc.response.get("ResponseMetadata", {})
            status = metadata.get("HTTPStatusCode", 0)
            marker = metadata.get("HTTPHeaders", {}).get("x-amz-delete-marker") == "true"
            if exc.operation_name in {"GetObject", "HeadObject"} and (code in {"NoSuchKey", "NoSuchVersion", "NotFound"}
                                                      or status == 405 and marker):
                raise ObjectVersionMissing("The registered object version is missing") from exc
            timed_out = status == 400 and code in {"RequestTimeout", "RequestTimeoutException"}
            if timed_out or status in {408, 429} or 500 <= status < 600:
                raise VersionReadUnavailable("The versioned object could not be read temporarily") from exc
            raise
        except (S3ConnectionError, HTTPClientError, IncompleteReadError) as exc:
            raise VersionReadUnavailable("The versioned object read was interrupted") from exc

    def _version_response(self, operation, key, version, **parameters):
        from botocore.exceptions import ClientError

        try:
            return operation(Bucket=self.bucket, Key=key, VersionId=version_identity(version), **parameters)
        except ClientError as exc:
            if (exc.response.get("Error", {}).get("Code") != "404"
                    or exc.response.get("ResponseMetadata", {}).get("HTTPStatusCode") != 404):
                raise
            # Distinguish an absent version from an inaccessible or missing bucket.
            self.client.head_bucket(Bucket=self.bucket)
            raise ObjectVersionMissing("The registered object version is missing") from exc

    def confirm_version(self, key, version, size):
        """The exact retained version was fully hashed when published. Admission only needs its identity."""
        with self._version_errors():
            response = self._version_response(self.client.head_object, key, version)
            if response.get("VersionId") != version or response["ContentLength"] != size:
                raise ValueError("Stored artifact version or length differs")

    def read_member(self, key, version, object_size, offset, size, sha256):
        """Read a digest-bound member of an immutable, uncompressed object."""
        raw = self.read_range(key, version, object_size, offset, size)
        if hashlib.sha256(raw).hexdigest() != sha256:
            raise ValueError("Stored member checksum or length differs")
        return raw

    def read_range(self, key, version, object_size, offset, size):
        if not 0 <= offset <= offset + size <= object_size:
            raise ValueError("Member is outside the sealed object")
        with self._version_errors():
            if size:
                end = offset + size - 1
                response = self._version_response(self.client.get_object, key, version, Range=f"bytes={offset}-{end}")
                with closing(response["Body"]) as stream:
                    if (response.get("VersionId") != version or response.get("ContentLength") != size
                            or response.get("ContentRange") != f"bytes {offset}-{end}/{object_size}"):
                        raise ValueError("Stored member range or version differs")
                    raw = stream.read(size + 1)
            else:
                self.confirm_version(key, version, object_size)
                raw = b""
        if len(raw) != size:
            raise ValueError("Stored member checksum or length differs")
        return raw

    def chunks(self, key, version, size, sha256):
        with self._version_errors():
            yield from self._read_chunks(key, version, size, sha256)

    def _read_chunks(self, key, version, size, sha256):
        response = self._version_response(self.client.get_object, key, version)
        with closing(response["Body"]) as stream:
            if response.get("VersionId") != version or response["ContentLength"] != size:
                raise ValueError("Stored artifact version or length differs")
            digest, seen = hashlib.sha256(), 0
            last = None
            for block in iter(lambda: stream.read(MIB), b""):
                seen += len(block)
                if seen > size:
                    raise ValueError("Stored artifact exceeds declared size")
                digest.update(block)
                # A client can accept the download as soon as Content-Length bytes arrive.
                # Hold at most the final block until both EOF and the digest are verified.
                if seen == size:
                    last = block
                else:
                    yield block
            if seen != size or digest.hexdigest() != sha256:
                raise ValueError("Stored artifact checksum differs")
        if last is not None:
            yield last

    def ticket(self, method, key, ttl, *, audience="public", **fields):
        signer = {"public": self.signer, "worker": self.worker_signer, "controller": self.client}[audience]
        return signer.generate_presigned_url(
            method, Params={"Bucket": self.bucket, "Key": key, **fields}, ExpiresIn=ttl
        )

    def versions(self, key):
        pages = self.client.get_paginator("list_object_versions").paginate(Bucket=self.bucket, Prefix=key)
        return [version_identity(v["VersionId"]) for page in pages for v in page.get("Versions", []) if v["Key"] == key]

    def multipart(self, key):
        pages = self.client.get_paginator("list_multipart_uploads").paginate(Bucket=self.bucket, Prefix=key)
        return [u["UploadId"] for page in pages for u in page.get("Uploads", []) if u["Key"] == key]

    def parts(self, key, upload_id):
        pages = self.client.get_paginator("list_parts").paginate(Bucket=self.bucket, Key=key, UploadId=upload_id)
        return [p for page in pages for p in page.get("Parts", [])]
