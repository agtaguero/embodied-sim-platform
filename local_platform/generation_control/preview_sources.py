"""Select one immutable episode for a remote preview without hydrating the dataset."""

from contextlib import contextmanager
import errno
from pathlib import Path
from tempfile import TemporaryDirectory

from fastapi import HTTPException

from local_platform.data_assets.dataset import read_json
from local_platform.data_assets.episode_preview import MAX_PREVIEW_BYTES
from local_platform.data_assets.manifest import read_manifest
from local_platform.native.content import safe_path
from local_platform.read_cache import file_stamp

from .retained import RetainedFile


@contextmanager
def preview_errors():
    try:
        yield
    except OSError as exc:
        if exc.errno == errno.ENOSPC:
            raise HTTPException(507, "预览临时空间不足，请稍后重试") from exc
        raise HTTPException(503, "暂时无法读取预览文件，请稍后重试") from exc
    except (KeyError, TypeError, ValueError) as exc:
        raise HTTPException(409, "轨迹文件与发布记录不一致，请核对数据集") from exc


def _document(item, manifest):
    # Reuse the native readers on the exact bytes. A cache miss writes at
    # most one bounded JSON file, removed before fetching the next member.
    raw = item.small_payload()
    with TemporaryDirectory(prefix="preview-index-") as root:
        path = Path(root) / "manifest.json"
        path.write_bytes(raw)
        return raw, read_manifest(root) if manifest else read_json(path)


@contextmanager
def array_path(source):
    if isinstance(source, Path):
        yield source
        return
    # Historical imports have one member per revision. New publications
    # can contain unrelated episodes and must never load their full tree.
    if len(source.manifest["files"]) == 1:
        with preview_errors():
            path, handle = source.pin()
        with handle:
            yield path
        return
    with preview_errors():
        staging = TemporaryDirectory(prefix="preview-array-")
    with staging as root:
        path = Path(root) / "selected.npz"
        entry = source.entry
        with preview_errors(), path.open("xb") as stream:
            source.files.store.objects.exact(entry["object_key"], entry["version_id"], entry["size_bytes"],
                                             entry["sha256"], output=stream)
        yield path


class PreviewInputs:
    """Bind small display records first. Only an uncached worker request stages array bytes."""

    def __init__(self, service, dataset_id, cache):
        self.files = getattr(service, "domain_files", None)
        self.cache = cache
        if self.files is None:
            self.directory = service.dataset_directory(dataset_id)
        else:
            if not dataset_id or Path(dataset_id).name != dataset_id or dataset_id in {".", ".."}:
                raise HTTPException(404, "数据集不存在")
            self.directory = safe_path(service.datasets, dataset_id)
        self.inputs = {}
        self.stamps = {}
        self.array = None
        self.array_name = None

    def _source(self, name):
        path = safe_path(self.directory, name)
        if self.files is None:
            return path, file_stamp(path)
        item = RetainedFile.lookup(self.files, path)
        entry = item.entry
        self.files.store.objects.confirm_version(entry["object_key"], entry["version_id"], entry["size_bytes"])
        return item, (item.ref, entry["path"], entry["version_id"], entry["size_bytes"], entry["sha256"])

    def document(self, name):
        if name in self.stamps:
            raise ValueError("Duplicate episode path")
        item, stamp = self._source(name)
        self.stamps[name] = stamp
        key = (str(self.directory), name, stamp)
        manifest = name == "manifest.json"
        if self.files is None:
            self.inputs[name] = item
            return self.cache.get(key, lambda: read_manifest(self.directory) if manifest else read_json(item))
        raw, value = self.cache.get(key, lambda: _document(item, manifest))
        self.inputs[name] = raw
        return value

    def select_array(self, index):
        name = index["array_file"]
        if name in self.stamps:
            raise ValueError("Conflicting episode file names")
        if type(index["size_bytes"]) is not int or not 0 < index["size_bytes"] <= MAX_PREVIEW_BYTES:
            raise HTTPException(413, "单条轨迹数组超过网页回放的 128 MiB 文件上限")
        self.array, self.stamps[name] = self._source(name)
        self.array_name = name
        if self.files is not None and (
            self.array.entry["sha256"] != index["array_sha256"]
            or self.array.entry["size_bytes"] != index["size_bytes"]
        ):
            raise ValueError("Array differs from the selected episode index")
        if self.files is None:
            self.assert_current()

    def assert_current(self):
        with preview_errors():
            for name, stamp in self.stamps.items():
                if self._source(name)[1] != stamp:
                    raise HTTPException(409, "预览期间文件已改变，请重试")

    @contextmanager
    def stage(self):
        with array_path(self.array) as path:
            stamp = file_stamp(path)
            yield {"dataset/" + name: src for name, src in {**self.inputs, self.array_name: path}.items()}
            if file_stamp(path) != stamp:
                raise HTTPException(409, "预览期间文件已改变，请重试")
            self.assert_current()
