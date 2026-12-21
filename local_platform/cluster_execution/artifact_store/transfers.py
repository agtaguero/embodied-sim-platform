"""Resumable transfers with server-assigned keys and exact S3 version receipts."""

from __future__ import annotations

from math import ceil
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from local_platform.cluster_execution.models import AttemptConflict
from .storage import version_identity


def send_part(url, data):
    request = Request(url, data=data, method="PUT", headers={"Content-Length": str(len(data))})
    try:
        with urlopen(request, timeout=120) as response:
            return {"etag": response.headers.get("ETag"), "version_id": response.headers.get("x-amz-version-id")}
    except (HTTPError, URLError, TimeoutError) as exc:
        # A signed URL is a credential. Do not send its query string to application logs.
        raise OSError(f"Object transfer failed with status {getattr(exc, 'code', 'unavailable')}") from None


def uncertain(error):
    from botocore.exceptions import BotoCoreError, ClientError

    if isinstance(error, ClientError):
        return error.response["ResponseMetadata"]["HTTPStatusCode"] >= 500
    return isinstance(error, BotoCoreError)


def creation_rejected(error):
    """Only a definitive refusal of a single request permits another create."""
    from botocore.exceptions import ClientError

    if not isinstance(error, ClientError):
        return False
    meta = error.response.get("ResponseMetadata", {})
    return (meta.get("RetryAttempts") == 0
            and meta.get("HTTPStatusCode") in {403, 429})


class Transfers:
    def __init__(self, store, *, controller=False):
        self.audience = "controller" if controller else "public"
        self.store, self.db, self.objects = store, store.db, store.objects

    def _multipart(self, upload, project, actor, path, worker):
        storage = self.objects
        with self.store._transaction(worker=worker):
            self.store._session(upload, project, actor, worker=worker, lock=True)
            row = self.store._file(upload, path)
            if row["multipart_id"]:
                return row["multipart_id"]
            issue = row["multipart_state"] == "NONE"
            if issue:
                self.db.execute(
                    "UPDATE artifact_upload_files SET multipart_state='CREATING' WHERE upload_id=%s AND path=%s",
                    (upload, path),
                )
        key = row["object_key"]

        def adopted():
            ids = storage.multipart(key)
            if len(ids) != 1:
                raise AttemptConflict("MULTIPART_CREATION_UNCONFIRMED")
            return ids[0]

        if issue:
            try:
                multipart = storage.client.create_multipart_upload(Bucket=storage.bucket, Key=key)["UploadId"]
            except Exception as exc:
                if creation_rejected(exc):
                    with self.store._transaction(worker=worker):
                        self.store._session(upload, project, actor, worker=worker, lock=True)
                        self.db.execute(
                            """UPDATE artifact_upload_files SET multipart_state='NONE'
                            WHERE upload_id=%s AND path=%s AND multipart_state='CREATING'
                              AND multipart_id IS NULL AND version_id IS NULL""",
                            (upload, path),
                        )
                    raise
                if not uncertain(exc):
                    raise
                multipart = adopted()
        else:
            multipart = adopted()
        with self.store._transaction(worker=worker):
            self.store._session(upload, project, actor, worker=worker, lock=True)
            saved = self.store._file(upload, path)
            if saved["multipart_id"] not in {None, multipart}:
                raise AttemptConflict("MULTIPART_ID_CONFLICT")
            if saved["multipart_state"] == "CREATING":
                self.db.execute(
                    "UPDATE artifact_upload_files SET multipart_state='OPEN',multipart_id=%s WHERE upload_id=%s AND path=%s",
                    (multipart, upload, path),
                )
        return multipart

    def ticket(self, upload, project, actor, path, *, part=None, worker=None):
        row, ttl = self.store.file(upload, project, actor, path, worker=worker)
        size = row["size_bytes"]
        if row["version_id"]:
            return {"version_id": row["version_id"], "path": path}
        if size <= row["part_size"]:
            if part is not None:
                raise ValueError("Single-part upload has no numbered part")
            return {
                "method": "PUT",
                "url": self.objects.ticket(
                    "put_object",
                    row["object_key"],
                    ttl,
                    audience="worker" if worker else self.audience,
                    ContentLength=size,
                ),
                "size_bytes": size,
                "part_size": row["part_size"],
            }
        count = ceil(size / row["part_size"])
        if part is None:
            return {"multipart": True, "part_size": row["part_size"], "parts": count}
        if type(part) is not int or not 1 <= part <= count:
            raise ValueError("Part number is outside the frozen file plan")
        multipart = self._multipart(upload, project, actor, path, worker)
        row, ttl = self.store.file(upload, project, actor, path, worker=worker)
        if row["multipart_state"] != "OPEN":
            raise AttemptConflict("MULTIPART_CLOSED")
        size = min(row["part_size"], row["size_bytes"] - (part - 1) * row["part_size"])
        return {
            "method": "PUT",
            "url": self.objects.ticket(
                "upload_part",
                row["object_key"],
                ttl,
                audience="worker" if worker else self.audience,
                UploadId=multipart,
                PartNumber=part,
                ContentLength=size,
            ),
            "size_bytes": size,
            "part": part,
        }

    def progress(self, upload, project, actor, path, *, worker=None):
        row, _ = self.store.file(upload, project, actor, path, worker=worker)
        if not row["multipart_id"] or row["version_id"] or row["multipart_state"] == "COMPLETING":
            return {"parts": [], "version_id": row["version_id"], "state": row["multipart_state"]}
        parts = self.objects.parts(row["object_key"], row["multipart_id"])
        return {
            "parts": [{"part": p["PartNumber"], "etag": p["ETag"], "size_bytes": p["Size"]} for p in parts],
            "version_id": None,
            "state": row["multipart_state"],
        }

    def _completed_version(self, row):
        versions = self.objects.versions(row["object_key"])
        if not versions:
            return None
        if len(versions) != 1:
            raise AttemptConflict("MULTIPART_COMPLETION_UNCONFIRMED")
        self.objects.exact(row["object_key"], versions[0], row["size_bytes"], row["sha256"])
        return versions[0]

    def _freeze_parts(self, upload, project, actor, path, row, worker):
        parts = self.objects.parts(row["object_key"], row["multipart_id"])
        count = ceil(row["size_bytes"] / row["part_size"])
        if len(parts) != count or any(
            p["PartNumber"] != i or p["Size"] != min(row["part_size"], row["size_bytes"] - (i - 1) * row["part_size"])
            for i, p in enumerate(parts, 1)
        ):
            raise AttemptConflict("MULTIPART_INCOMPLETE")
        with self.store._transaction(worker=worker):
            self.store._session(upload, project, actor, worker=worker, lock=True)
            saved = self.store._file(upload, path)
            if saved["multipart_state"] != "OPEN":
                return
            for part in parts:
                self.db.execute(
                    """INSERT INTO artifact_upload_parts(upload_id,path,part_number,etag,size_bytes)
                    VALUES(%s,%s,%s,%s,%s)""",
                    (upload, path, part["PartNumber"], part["ETag"], part["Size"]),
                )
            self.db.execute(
                "UPDATE artifact_upload_files SET multipart_state='COMPLETING' WHERE upload_id=%s AND path=%s",
                (upload, path),
            )

    def complete(self, upload, project, actor, path, *, worker=None):
        row, _ = self.store.file(upload, project, actor, path, worker=worker)
        if row["version_id"]:
            return {"path": path, "version_id": row["version_id"]}
        if not row["multipart_id"]:
            raise AttemptConflict("NO_MULTIPART_UPLOAD")
        if row["multipart_state"] == "OPEN":
            self._freeze_parts(upload, project, actor, path, row, worker)
        with self.store._transaction(read=True, worker=worker):
            self.store._session(upload, project, actor, worker=worker)
            row = self.store._file(upload, path)
            if row["version_id"]:
                return {"path": path, "version_id": row["version_id"]}
            if row["multipart_state"] != "COMPLETING":
                raise AttemptConflict("MULTIPART_COMPLETION_UNCONFIRMED")
            parts = self.db.execute(
                """SELECT part_number,etag FROM artifact_upload_parts
                WHERE upload_id=%s AND path=%s ORDER BY part_number""",
                (upload, path),
            ).fetchall()
        storage = self.objects
        version = self._completed_version(row)
        if version is None:
            try:
                receipt = storage.client.complete_multipart_upload(
                    Bucket=storage.bucket,
                    Key=row["object_key"],
                    UploadId=row["multipart_id"],
                    MultipartUpload={"Parts": [{"ETag": p["etag"], "PartNumber": p["part_number"]} for p in parts]},
                )
            except Exception as exc:
                if not uncertain(exc) and not isinstance(exc, storage.client.exceptions.NoSuchUpload):
                    raise
                version = self._completed_version(row)
                if version is None:
                    raise AttemptConflict("MULTIPART_COMPLETION_UNCONFIRMED") from None
            else:
                version = version_identity(receipt.get("VersionId"))
        with self.store._transaction(worker=worker):
            self.store._session(upload, project, actor, worker=worker, lock=True)
            updated = self.db.execute(
                """UPDATE artifact_upload_files SET version_id=%s,multipart_state='COMPLETE'
                WHERE upload_id=%s AND path=%s AND (version_id IS NULL OR version_id=%s) RETURNING path""",
                (version, upload, path, version),
            ).fetchone()
            if updated is None:
                raise AttemptConflict("FILE_VERSION_ALREADY_BOUND")
        return {"path": path, "version_id": version}

    def put_stream(self, upload, project, actor, path, stream, *, worker=None):
        first = self.ticket(upload, project, actor, path, worker=worker)
        if first.get("version_id"):
            return first
        if not first.get("multipart"):
            data = stream.read(first["size_bytes"] + 1)
            if len(data) != first["size_bytes"]:
                raise ValueError("Input changed length before upload")
            response = send_part(first["url"], data)
            return self.store.confirm(upload, project, actor, path, response["version_id"], worker=worker)
        progress = self.progress(upload, project, actor, path, worker=worker)
        if progress["state"] == "COMPLETING":
            return self.complete(upload, project, actor, path, worker=worker)
        done = {p["part"]: p["size_bytes"] for p in progress["parts"]}
        for n in range(1, first["parts"] + 1):
            data = stream.read(first["part_size"])
            if n in done and done[n] == len(data):
                continue
            signed = self.ticket(upload, project, actor, path, part=n, worker=worker)
            if len(data) != signed["size_bytes"]:
                raise ValueError("Input changed length during multipart upload")
            send_part(signed["url"], data)
        if stream.read(1):
            raise ValueError("Input grew during multipart upload")
        return self.complete(upload, project, actor, path, worker=worker)
