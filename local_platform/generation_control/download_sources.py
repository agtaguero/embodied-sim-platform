"""Select exact retained versions for remote downloads and training exports."""

from contextlib import closing, contextmanager
import errno
from functools import lru_cache, partial
import io
from pathlib import Path
from tempfile import TemporaryDirectory

from fastapi import HTTPException

from local_platform.cluster_execution.artifact_store.bundles import input_manifest
from local_platform.cluster_execution.artifact_store.materialize import StreamInput
from local_platform.cluster_execution.artifact_store.repository import artifact_ref
from local_platform.cluster_execution.artifact_store.storage import MIB, version_identity
from local_platform.cluster_execution.artifacts import MAX_FILES, MAX_MANIFEST_BYTES, relative
from local_platform.data_assets.dataset import EPISODE_SCHEMA, MAX_BYTES, MAX_JSON, read_json
from local_platform.data_assets.manifest import read_manifest
from local_platform.native.content import digest


def _running(stop):
    if stop.is_set():
        raise HTTPException(503, "数据集准备已取消")


class _VersionReader(io.RawIOBase):
    """Adapt exact-version chunks to the uploader's bounded read(n) calls."""

    def __init__(self, chunks, stop):
        self.chunks = chunks
        self.stop = stop
        self.block = memoryview(b"")

    def readable(self):
        return True

    def readinto(self, target):
        _running(self.stop)
        if not self.block:
            try:
                self.block = memoryview(next(self.chunks, b""))
            except (KeyError, TypeError, ValueError) as exc:
                raise HTTPException(409, "数据集文件与发布版本不一致") from exc
        count = min(len(target), len(self.block))
        target[:count] = self.block[:count]
        self.block = self.block[count:]
        return count


def _prepare(files, directory, root, stop, storage_mib, *, download):
    prefix = files.name(directory)
    if not prefix:
        raise HTTPException(404, "数据集不存在")

    def bindings():
        return {row["path"]: row for row in files.lookup(prefix, tree=True)}

    # New publications share one revision with the whole worker output.
    # Migrated files may each have their own revision. Index only the last one.
    @lru_cache(maxsize=1)
    def members(ref):
        revision = files.store.resolve("default", ref)
        if artifact_ref(revision["project_id"], revision["artifact_id"], revision["revision"]) != ref:
            raise ValueError("Retained dataset points to a different revision")
        index = {entry["path"]: entry for entry in revision["files"]}
        if len(index) != len(revision["files"]):
            raise ValueError("Duplicate member in a retained revision")
        return index

    rows = bindings()
    selected = set()
    inputs = {}
    inline = MAX_JSON

    def check_bindings():
        _running(stop)
        current = bindings()
        if any(current.get(key) != rows[key] for key in selected):
            raise HTTPException(409, "数据集发布记录已改变")
        return manifest["sha256"]

    @contextmanager
    def read(entry):
        chunks = files.store.objects.chunks(entry["object_key"], entry["version_id"], entry["size_bytes"], entry["sha256"])
        with closing(chunks), io.BufferedReader(_VersionReader(chunks, stop), MIB) as stream:
            yield stream

    def select(name, *, document=False):
        nonlocal inline
        _running(stop)
        key = files.name(directory / relative(name))
        if key is None or key in selected:
            raise ValueError("Dataset contains a private or duplicate path")
        selected.add(key)
        row = rows[key]
        entry = members(artifact_ref("default", row["artifact_id"], row["revision"]))[row["file_path"]]
        size = entry["size_bytes"]
        if (type(size) is not int or size < 0 or size != row["size_bytes"] or entry["sha256"] != row["sha256"]
                or not isinstance(entry["object_key"], str) or not entry["object_key"]):
            raise ValueError("Dataset file differs from its retained revision")
        version_identity(entry["version_id"])
        if size > (MAX_JSON if document else MAX_BYTES):
            raise HTTPException(413, "数据集单个文件超过工作节点读取上限")
        reader = partial(read, entry)
        if document:
            # Keep one JSON scratch file for the native readers. Excess index
            # bytes can be re-opened from the same version during freezing.
            output = io.BytesIO()
            files.store.objects.exact(entry["object_key"], entry["version_id"], size, entry["sha256"], output=output)
            path = root / "manifest.json"
            raw = output.getvalue()
            path.write_bytes(raw)
            value = read_manifest(root) if name == "manifest.json" else read_json(path)
            if size <= inline:
                reader = partial(io.BytesIO, raw)
                inline -= size
        inputs["dataset/" + name] = StreamInput(size, entry["sha256"], reader, check_bindings)
        return value if document else entry

    if prefix + "/manifest.json" not in rows:
        raise HTTPException(404, "数据集不存在")
    manifest = select("manifest.json", document=True)
    if manifest["id"] != directory.name:
        raise ValueError("Dataset identity differs from its retained directory")
    if 2 + 2 * len(manifest["episodes"]) > MAX_FILES:  # Includes input-manifest.json.
        raise HTTPException(413, "数据集文件数量超过工作节点上限")
    for episode in manifest["episodes"]:
        index = select(episode["path"], document=True)
        if (not isinstance(index, dict) or index["schema_version"] != EPISODE_SCHEMA
                or index["candidate_id"] != episode["candidate_id"] or index["sha256"] != episode["sha256"]
                or index["sha256"] != digest({k: v for k, v in index.items() if k != "sha256"})):
            raise ValueError("Episode does not match the dataset manifest")
        entry = select(index["array_file"])
        if (entry["size_bytes"], entry["sha256"]) != (index["size_bytes"], index["array_sha256"]):
            raise ValueError("Array does not match the episode index")

    # ZIP_STORED contains every original byte. Check the lower bound before
    # array GETs; normal admission still accounts for actual worker outputs.
    _, descriptor, size = input_manifest(inputs)
    frozen = size + len(descriptor)
    archive = 0
    if download:
        archive = size + 22 + sum(76 + 2 * len(name.removeprefix("dataset/").encode()) for name in inputs)
    if (len(descriptor) > MAX_MANIFEST_BYTES or max(frozen, archive) > files.store.max_bytes
            or frozen + archive > storage_mib * MIB):
        raise HTTPException(413, "数据集输入及 ZIP 超过工作节点或对象存储预算" if download else "导出输入超过工作节点或对象存储预算")
    _running(stop)
    return inputs, check_bindings


@contextmanager
def worker_source(service, dataset_id, *, download):
    """Hold the dataset lease through freezing and dispatch, never hydrate the API root."""
    directory = service._dataset_path(dataset_id)
    handler, route = (("cli.dataset_transfer", "dataset_download") if download else
                      ("cli.dataset_export", "dataset_export"))
    profile = service.manager.cluster_execution.profile_for(handler, route=route)
    with service.records.database.dataset_access(dataset_id, exclusive=False):
        try:
            with TemporaryDirectory(prefix="dataset-download-") as root:
                source = _prepare(service.domain_files, directory, Path(root), service.stop,
                                  profile.resources.ephemeral_storage_mib, download=download)
        except (KeyError, TypeError, ValueError) as exc:
            raise HTTPException(409, "数据集与发布记录不一致") from exc
        except OSError as exc:
            if exc.errno in (errno.ENOSPC, errno.EDQUOT):
                raise HTTPException(507, "数据集暂存空间不足，请稍后重试") from exc
            raise
        yield source
