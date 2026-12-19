"""Serve verified training exports without retaining a second copy in API state."""

import re

from fastapi import HTTPException
from fastapi.responses import FileResponse

from local_platform.downloads import close_transfer
from local_platform.native.content import safe_path

from .retained import RetainedFile


class CachedExportResponse(FileResponse):
    def __init__(self, path, handle, **kwargs):
        self.handle = handle
        super().__init__(path, **kwargs)

    async def __call__(self, scope, receive, send):
        try:
            await super().__call__(scope, receive, send)
        finally:
            await close_transfer(self.handle)


def _headers(metadata):
    archive = metadata["format"] == "lerobot_v3"
    extension = ".zip" if archive else ".hdf5"
    return {
        "media_type": "application/zip" if archive else "application/x-hdf5",
        "filename": metadata["dataset_id"] + "." + metadata["format"] + extension,
    }


def _published(service, files, export_id):
    if not re.fullmatch("export-[0-9a-f]{32}", export_id):
        raise HTTPException(404, "导出不存在")
    directory = service.root / "exports"
    index = safe_path(directory, export_id + ".json")
    if service.records.database is not None and service.records.exists(index):
        metadata = service.records.read(index)
    else:
        metadata = RetainedFile.lookup(files, index).small_json()
    if (not isinstance(metadata, dict) or metadata["id"] != export_id
            or metadata["format"] not in {"native_hdf5", "robomimic_hdf5", "lerobot_v3"}
            or not re.fullmatch("[a-zA-Z0-9][a-zA-Z0-9_.-]{0,127}", metadata["dataset_id"])
            or type(metadata["size_bytes"]) is not int or metadata["size_bytes"] < 1):
        raise ValueError("Invalid export record")
    extension = ".zip" if metadata["format"] == "lerobot_v3" else ".hdf5"
    if metadata.get("extension", extension) != extension:
        raise ValueError("Invalid export format")
    # dataset_sha256 describes the source dataset. The export checksum comes
    # from the committed member bound to this path, never from the caller.
    item = RetainedFile.lookup(files, safe_path(directory, export_id + extension))
    if item.entry["size_bytes"] != metadata["size_bytes"]:
        raise ValueError("Export length differs from the retained file")
    path, handle = item.pin()
    try:
        return CachedExportResponse(path, handle, **_headers(metadata), headers={
            "ETag": '"' + item.entry["sha256"] + '"', "Cache-Control": "no-store",
            "X-Content-Type-Options": "nosniff",
        })
    except BaseException:
        handle.close()
        raise


def export_response(service, export_id):
    files = getattr(service, "domain_files", None)
    if files is None:
        path, metadata = service.training_export(export_id)
        return FileResponse(path, **_headers(metadata))
    try:
        return _published(service, files, export_id)
    except (KeyError, TypeError, ValueError) as exc:
        raise HTTPException(409, "导出索引、文件版本或校验值不一致，请核对导出记录") from exc
    except OSError as exc:
        raise HTTPException(503, "暂时无法读取导出文件，请稍后重试") from exc
