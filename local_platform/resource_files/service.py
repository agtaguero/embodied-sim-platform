"""Immutable, content-addressed resource bytes and independent inspection evidence."""
from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import stat
import sys
import pyexpat
import uuid

from fastapi import HTTPException

from local_platform.persistence.domain import local_statement
from ..resources.service import reference
from .inspect import inspect_document
from .gc import ResourceByteGC
from functools import wraps


def storage_operation(method):
    @wraps(method)
    def wrapped(self, *args, **kwargs):
        with self.gc.lease():
            return method(self, *args, **kwargs)
    return wrapped

FILE_BYTES = 256 * 1024**2
TOTAL_BYTES = 1024**3
CHUNK_BYTES = 1024**2


def checker_identity():
    code = hashlib.sha256()
    code.update(sys.version.encode())
    code.update(pyexpat.EXPAT_VERSION.encode())
    for name in ('service.py', 'inspect.py'):
        code.update(name.encode()); code.update(Path(__file__).with_name(name).read_bytes())
    return code.hexdigest()


# Bind reports to loaded code, not a later deployment's on-disk source.
LOADED_CHECKER_SHA256 = checker_identity()


class ResourceFileService:
    def __init__(self, resources, data_dir, *, blob_root=None, domain_files=None):
        self.domain_files = domain_files
        self.resources = resources
        self.repository = resources.repository
        self.root = Path(blob_root or Path(data_dir) / "resources" / "blobs").absolute()
        self.root.mkdir(parents=True, exist_ok=True)
        if self.root.is_symlink() or not self.root.is_dir():
            raise ValueError("Resource blob root must be a regular directory")
        if domain_files is None:
            self.gc = ResourceByteGC(self, data_dir)
        else:
            if self.root != domain_files.root / "resources" / "blobs":
                raise ValueError("Object-backed resources use the replica's private cache")
            from .object_cache import ResourceObjectCache
            self.gc = ResourceObjectCache(self)
        with self.repository.transaction():
            local_statement(self.repository.db, """CREATE TABLE IF NOT EXISTS resource_file_checks (
                id TEXT PRIMARY KEY, version_id TEXT NOT NULL REFERENCES versions(id) ON DELETE CASCADE,
                created_at TEXT NOT NULL, document TEXT NOT NULL
            )""")
            local_statement(self.repository.db, "CREATE INDEX IF NOT EXISTS resource_file_checks_version ON resource_file_checks(version_id,created_at)")

    def record(self, resource_id, version_id):
        record = self.resources._get(resource_id, version_id)
        if record['kind'] not in {'asset', 'adaptation'}:
            raise HTTPException(422, "只有资产和引擎适配版本可以保存文件")
        return record

    def declaration(self, resource_id, version_id, path):
        record = self.record(resource_id, version_id)
        file = next((item for item in record['data']['files'] if item['path'] == path), None)
        if file is None:
            raise HTTPException(404, "此精确版本未声明该文件")
        return file

    def check_limits(self, record):
        files = record['data']['files']
        if any(item['size_bytes'] > FILE_BYTES for item in files) or sum(item['size_bytes'] for item in files) > TOTAL_BYTES:
            raise HTTPException(413, "本地资源文件上限：单文件256 MiB、单版本1 GiB")

    @contextmanager
    def open_verified(self, file):
        with self.gc.lease(), self._open_verified(file) as stream:
            yield stream

    @contextmanager
    def _open_verified(self, file):
        """Hash the same open descriptor subsequently handed to a consumer."""
        if file['size_bytes'] > FILE_BYTES:
            raise HTTPException(413, "文件超过256 MiB读回上限")
        if self.domain_files is not None and not self.domain_files.hydrate(self.root / file["sha256"]):
            raise HTTPException(409, "资源文件尚未上传")
        try:
            fd = os.open(self.root / file['sha256'], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        except FileNotFoundError as exc:
            raise HTTPException(409, "资源文件尚未上传") from exc
        except OSError as exc:
            raise HTTPException(409, "资源文件无法安全读取") from exc
        try:
            info = os.fstat(fd)
        except OSError as exc:
            os.close(fd)
            raise HTTPException(409, "资源文件状态无法读取") from exc
        if not stat.S_ISREG(info.st_mode) or info.st_size != file['size_bytes']:
            os.close(fd)
            raise HTTPException(409, "资源文件类型或长度与声明不一致")
        with os.fdopen(fd, 'rb') as stream:
            digest = hashlib.sha256()
            for chunk in iter(lambda: stream.read(CHUNK_BYTES), b''):
                digest.update(chunk)
            if digest.hexdigest() != file['sha256']:
                raise HTTPException(409, "资源文件SHA-256与声明不一致")
            stream.seek(0)
            yield stream

    @storage_operation
    def status(self, resource_id, version_id):
        record = self.record(resource_id, version_id)
        self.check_limits(record)
        files = []
        for file in record['data']['files']:
            item = {**file, 'status': 'available'}
            try:
                with self.open_verified(file):
                    pass
            except HTTPException as exc:
                item.update(status='missing' if not os.path.lexists(self.root / file['sha256']) else 'corrupt', reason=exc.detail)
            files.append(item)
        return {'resource': reference(record), 'entrypoint': record['data']['entrypoint'], 'files': files,
                'complete': bool(files) and all(item['status'] == 'available' for item in files),
                'limits': {'file_bytes': FILE_BYTES, 'total_bytes': TOTAL_BYTES}}

    def begin_upload(self, resource_id, version_id, path):
        record = self.record(resource_id, version_id)
        self.check_limits(record)
        file = self.declaration(resource_id, version_id, path)
        # Named staging files only live for one request; never visible as blobs.
        return file, self.gc.temporary_file('.upload-')

    def _bind_staged_blob(self, digest, ref):
        from ..cluster_execution.artifact_store.repository import parse_ref
        artifact, revision = parse_ref(ref, "default")
        self.repository.db.execute(
            "SELECT sim_platform.bind_domain_artifact('default',?,?,?,'content',?,NULL,NULL)",
            ("resources/blobs/" + digest, artifact, revision, digest),
        )

    def prepare_publication(self, directory, files):
        """Stage immutable bytes first. Bind them inside the caller's resource transaction."""
        if self.domain_files is not None:
            refs = [(file["sha256"], self.domain_files.stage_blob(directory / file["sha256"], file["sha256"], file["size_bytes"]))
                    for file in files]

            def bind():
                for checksum, ref in sorted(refs):
                    self._bind_staged_blob(checksum, ref)

            return bind
        for file in files:
            self.gc.reserve_blob(directory / file['sha256'], file['sha256'])

        def publish():
            for file in files:
                try:
                    os.link(directory / file['sha256'], self.root / file['sha256'])
                except FileExistsError:
                    with self.open_verified(file):
                        pass
            descriptor = os.open(self.root, os.O_RDONLY | os.O_DIRECTORY)
            try:
                os.fsync(descriptor)
            finally:
                os.close(descriptor)

        return publish

    def finish_upload(self, resource_id, version_id, file, temporary, size, digest):
        if size != file['size_bytes'] or digest != file['sha256']:
            raise HTTPException(422, "上传字节数或SHA-256与固定版本的文件声明不符")
        temporary.flush()
        os.fsync(temporary.fileno())
        if self.domain_files is not None:
            ref = self.domain_files.stage_blob(temporary.name, digest, size)
            with self.repository.transaction():
                if self.declaration(resource_id, version_id, file["path"]) != file:
                    raise HTTPException(409, "文件声明发生变化")
                self._bind_staged_blob(digest, ref)
            return {**file, "status": "available"}
        self.gc.reserve_blob(temporary.name, file['sha256'])
        # Serialize with metadata deletion and recheck declaration before publication.
        with self.repository.transaction():
            if self.declaration(resource_id, version_id, file['path']) != file:
                raise HTTPException(409, "文件声明发生变化")
            try:
                os.link(temporary.name, self.root / file['sha256'])
            except FileExistsError:
                with self.open_verified(file):
                    pass
            directory = os.open(self.root, os.O_RDONLY | os.O_DIRECTORY)
            try:
                os.fsync(directory)
            finally:
                os.close(directory)
        return {**file, 'status': 'available'}

    @storage_operation
    def check(self, resource_id, version_id):
        if checker_identity() != LOADED_CHECKER_SHA256:
            raise HTTPException(409, '文件检查器代码已变化，请重启服务后重新检查')
        record = self.record(resource_id, version_id)
        current = self.status(resource_id, version_id)
        data = record['data']
        format = data.get('format')
        if record['kind'] == 'adaptation':
            suffix = Path(data['entrypoint'] or '').suffix.lower()
            format = 'mjcf' if data['engine'] == 'mujoco' and suffix == '.xml' else 'urdf' if suffix == '.urdf' else 'glb' if suffix == '.glb' else 'other'
        result = {'id': 'rfc-' + uuid.uuid4().hex, 'resource': reference(record),
                  'created_at': datetime.now(timezone.utc).isoformat(), 'checker_sha256': LOADED_CHECKER_SHA256,
                  'status': 'failed', 'format': format, 'integrity': 'passed' if current['complete'] else 'failed',
                  'native_execution': False}
        if not current['complete']:
            result['error'] = '未声明文件，或存在缺失/损坏文件；请补齐后重新检查'
        else:
            files = {item['path']: item for item in data['files']}
            try:
                result['inspection'] = inspect_document(format, data['entrypoint'], files, lambda name: self.open_verified(files[name]))
                result['status'] = 'passed'
            except NotImplementedError as exc:
                result.update(status='unsupported', error=str(exc)[:1000])
            except (ValueError, KeyError, TypeError, AttributeError, RecursionError, HTTPException) as exc:
                result['error'] = str(exc.detail if isinstance(exc, HTTPException) else exc)[:1000]
        with self.repository.transaction():
            self.record(resource_id, version_id)
            self.repository.db.execute("INSERT INTO resource_file_checks VALUES(?,?,?,?)",
                                       (result['id'], version_id, result['created_at'], json.dumps(result, ensure_ascii=False, allow_nan=False)))
            # Keep bounded recent evidence; old native execution evidence is unaffected.
            self.repository.db.execute("DELETE FROM resource_file_checks WHERE version_id=? AND id NOT IN (SELECT id FROM resource_file_checks WHERE version_id=? ORDER BY created_at DESC,id DESC LIMIT 20)", (version_id, version_id))
        return result

    def checks(self, resource_id, version_id):
        self.record(resource_id, version_id)
        with self.repository.lock:
            return {'items': [json.loads(row[0]) for row in self.repository.db.execute(
                "SELECT document FROM resource_file_checks WHERE version_id=? ORDER BY created_at DESC,id DESC LIMIT 20", (version_id,))]}
