"""Read only the committed object selected by a server-side domain path."""

from dataclasses import dataclass
import errno
from io import BytesIO
import json

from fastapi import HTTPException

from local_platform.cluster_execution.artifact_store.cache import cache_root, pin_revision
from local_platform.cluster_execution.artifact_store.domain_files import DomainFiles
from local_platform.cluster_execution.artifact_store.repository import artifact_ref
from local_platform.cluster_execution.artifact_store.storage import version_identity
from local_platform.cluster_execution.artifacts import ordinary
from local_platform.data_assets.dataset import MAX_JSON
from local_platform.native.content import canonical


@dataclass(frozen=True)
class RetainedFile:
    files: DomainFiles
    ref: str
    manifest: dict
    entry: dict

    @classmethod
    def lookup(cls, files, path):
        name = files.name(path)
        rows = files.lookup(name) if name else []
        if not rows:
            raise HTTPException(404, "文件不存在")
        row, = rows
        ref = artifact_ref("default", row["artifact_id"], row["revision"])
        manifest = files.store.resolve("default", ref)
        entry, = (item for item in manifest["files"] if item["path"] == row["file_path"])
        if (row["path"] != name or artifact_ref(manifest["project_id"], manifest["artifact_id"],
                                               manifest["revision"]) != ref
                or (entry["sha256"], entry["size_bytes"]) != (row["sha256"], row["size_bytes"])
                or type(entry["size_bytes"]) is not int or entry["size_bytes"] < 0):
            raise ValueError("Retained path differs from the published artifact")
        version_identity(entry["version_id"])
        return cls(files, ref, manifest, entry)

    def small_payload(self):
        """Bound imported indexes before transfer, even when the same revision has large files."""
        entry = self.entry
        if entry["size_bytes"] > MAX_JSON:
            raise HTTPException(413, "文件索引超过读取上限")
        data = BytesIO()
        self.files.store.objects.exact(entry["object_key"], entry["version_id"], entry["size_bytes"],
                                       entry["sha256"], output=data)
        return data.getvalue()

    def small_json(self):
        value = json.loads(self.small_payload())
        canonical(value)
        return value

    def pin(self):
        entry = self.entry
        store = self.files.store
        # A local cache hit must not hide a missing retained provider version.
        store.objects.confirm_version(entry["object_key"], entry["version_id"], entry["size_bytes"])
        try:
            directory, handle = pin_revision(store, cache_root(self.files.root), "default", self.ref, self.manifest)
        except OSError as exc:
            if exc.errno == errno.ENOSPC:
                raise HTTPException(507, "当前对象缓存空间不足，请稍后重试或调整缓存容量") from exc
            raise
        try:
            return ordinary(directory, entry["path"]), handle
        except BaseException:
            handle.close()
            raise
