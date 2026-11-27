"""Immutable, bounded comparison snapshots; no model/runtime dependency.

Export v2 retains summary fields and replaces each execution's cases with
``case_refs``. ``nodes`` maps canonical SHA256 to typed-json.v1 values: scalars
are literal, ["d", {...}] is a dict, ["l", [...]] a list, and ["r", sha] a
reference. Every literal container is tagged, so even reference-shaped source
data roundtrips unambiguously, including int/float and negative zero.
"""
from __future__ import annotations

from collections import OrderedDict
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
import errno
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import stat
import tempfile
import time

from fastapi import HTTPException


SCHEMA = "protocol-comparison-snapshot.v1"
REPORT_SCHEMA = "protocol-execution-comparison.v2"
NODE_CODEC = "typed-json.v1"
_ID = re.compile(r"pcr-[0-9a-f]{64}\Z")
_HASH = re.compile(r"[0-9a-f]{64}\Z")
_ENCODER = json.JSONEncoder(sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)
_CHUNK = 1024 * 1024
_META_LIMIT = 16 * 1024 * 1024


@dataclass(frozen=True)
class ComparisonReportLimits:
    # Per-report limit includes its export, index and metadata on disk.
    max_report_bytes: int = 512 * 1024 * 1024
    max_cache_bytes: int = 2 * 1024 * 1024 * 1024
    max_reports: int = 16
    ttl_seconds: int = 24 * 60 * 60
    max_depth: int = 128


def _json(value):
    return _ENCODER.encode(value).encode("utf-8")


def _digest(data):
    return hashlib.sha256(data).hexdigest()


def _utc(timestamp):
    return datetime.fromtimestamp(timestamp, timezone.utc).isoformat().replace("+00:00", "Z")


def _fingerprint(file):
    value = os.fstat(file.fileno())
    if not stat.S_ISREG(value.st_mode):
        raise ValueError("报告文件不是普通文件")
    return (value.st_dev, value.st_ino, value.st_size, value.st_mtime_ns, value.st_ctime_ns)


def _file_hash(file):
    value = hashlib.sha256()
    file.seek(0)
    while chunk := file.read(_CHUNK):
        value.update(chunk)
    file.seek(0)
    return value.hexdigest()


class _NodeWriter:
    def __init__(self, db, max_depth):
        self.db, self.max_depth = db, max_depth
        self.recent = OrderedDict()

    def encode(self, value):
        memo = {}

        def visit(item, depth=0, force=False):
            if depth > self.max_depth:
                raise ValueError("案例嵌套深度超过报告边界")
            if not isinstance(item, (dict, list)):
                if item is not None and type(item) not in (str, bool, int, float):
                    raise ValueError("案例含不支持的 JSON 类型")
                return item
            if id(item) in memo:
                return memo[id(item)]
            if isinstance(item, dict):
                if any(not isinstance(key, str) for key in item):
                    raise ValueError("案例 JSON 对象键必须是字符串")
                encoded = ["d", {key: visit(child, depth + 1) for key, child in item.items()}]
            else:
                encoded = ["l", [visit(child, depth + 1) for child in item]]
            raw = _json(encoded)
            if force or len(raw) >= 128:
                identity = _digest(raw)
                if identity not in self.recent:
                    self.db.execute("INSERT OR IGNORE INTO nodes VALUES (?, ?)", (identity, raw))
                    self.recent[identity] = None
                    if len(self.recent) > 8192:
                        self.recent.popitem(last=False)
                else:
                    self.recent.move_to_end(identity)
                encoded = ["r", identity]
            memo[id(item)] = encoded
            return encoded

        return visit(value, force=True)[1]


class _NodeReader:
    def __init__(self, db, max_depth):
        self.db, self.max_depth = db, max_depth
        # Cache encoded nodes, never expanded trees: a repeated result remains
        # an independent JSON value and cannot alias another returned case.
        self.cache = OrderedDict()
        self.expanded = 0

    def decode(self, identity):
        def visit(value, depth, active):
            self.expanded += 1
            if depth > self.max_depth or self.expanded > 2_000_000:
                raise ValueError("报告节点展开超过边界")
            if not isinstance(value, list):
                if value is not None and type(value) not in (str, int, float, bool):
                    raise ValueError("报告标量类型无效")
                return value
            if len(value) != 2:
                raise ValueError("报告节点格式无效")
            kind, payload = value
            if kind == "r":
                if not isinstance(payload, str) or not _HASH.fullmatch(payload) or payload in active:
                    raise ValueError("报告节点引用无效或存在循环")
                if payload in self.cache:
                    node = self.cache[payload]
                    self.cache.move_to_end(payload)
                else:
                    row = self.db.execute("SELECT data FROM nodes WHERE sha256=?", (payload,)).fetchone()
                    if row is None or _digest(row[0]) != payload:
                        raise ValueError("报告节点缺失或摘要不匹配")
                    node = json.loads(row[0])
                    if _json(node) != row[0] or not isinstance(node, list) or node[0] not in {"d", "l"}:
                        raise ValueError("报告节点编码无效")
                    self.cache[payload] = node
                    if len(self.cache) > 4096:
                        self.cache.popitem(last=False)
                return visit(node, depth, active | {payload})
            if kind == "d" and isinstance(payload, dict):
                return {key: visit(child, depth + 1, active) for key, child in payload.items()}
            if kind == "l" and isinstance(payload, list):
                return [visit(child, depth + 1, active) for child in payload]
            raise ValueError("报告节点类型无效")

        self.expanded = 0
        return visit(["r", identity], 0, set())


class ComparisonReportStore:
    def __init__(self, core, directory, limits=None, *, shared=None):
        self.core, self.directory = core, Path(directory).absolute()
        self.shared = shared
        self.legacy_directory = self.directory
        self.limits = ComparisonReportLimits(**limits) if isinstance(limits, dict) else limits or ComparisonReportLimits()
        if any(type(value) is not int or value <= 0 for value in vars(self.limits).values()):
            raise ValueError("报告配额必须是正整数")
        self.directory.mkdir(parents=True, exist_ok=True)
        if self.directory.is_symlink() or not self.directory.is_dir():
            raise ValueError("报告缓存目录无效")
        if self.shared is not None:
            self.directory = self.directory / ".replica"
            self.directory.mkdir(mode=0o700, exist_ok=True)
            if self.directory.is_symlink() or not self.directory.is_dir():
                raise ValueError("报告副本缓存目录无效")
        self._verified = OrderedDict()

    @contextmanager
    def _create_lock(self):
        try:
            fd = os.open(self.directory / ".create.lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
        except OSError as exc:
            raise HTTPException(409, "报告缓存锁不可用") from exc
        try:
            if not stat.S_ISREG(os.fstat(fd).st_mode):
                raise HTTPException(409, "报告缓存锁无效")
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as exc:
                raise HTTPException(503, "报告正在生成，请稍后重试", headers={"Retry-After": "2"}) from exc
            yield
        finally:
            os.close(fd)

    @contextmanager
    def _publication_lock(self, *, exclusive=False):
        # SQLite reopens its filename even when given /proc/self/fd. Keep the
        # directory alive until a page has finished; export only holds this lock
        # while opening/duplicating its FD, never for the download itself.
        try:
            fd = os.open(self.directory / ".publish.lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
        except OSError as exc:
            raise HTTPException(409, "报告发布锁不可用") from exc
        try:
            if not stat.S_ISREG(os.fstat(fd).st_mode):
                raise HTTPException(409, "报告发布锁无效")
            fcntl.flock(fd, fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH)
            yield
        finally:
            os.close(fd)

    @staticmethod
    def _owned_directory(path, *, allow_empty=False):
        try:
            if not stat.S_ISDIR(path.lstat().st_mode):
                return False
            children = list(path.iterdir())
            return (bool(children) or allow_empty) and all(
                child.name in {"index.sqlite3", "report.json", "metadata.json"}
                and stat.S_ISREG(child.lstat().st_mode) for child in children)
        except OSError:
            return False

    def _remove(self, path):
        # A matching directory name is not enough to claim unrelated contents.
        if not self._owned_directory(path, allow_empty=path.name.startswith((".staging-", ".fetch-"))):
            return False
        shutil.rmtree(path)
        self._verified.pop(path.name, None)
        return True

    def _entries(self, *, clean_staging=True):
        entries = []
        for path in self.directory.iterdir():
            if path.is_symlink():
                continue
            if (self.shared is not None and re.fullmatch(r"\.fetch-[a-z0-9_]{8}", path.name)
                    or clean_staging and re.fullmatch(r"\.staging-[a-z0-9_]{8}", path.name)):
                self._remove(path)
            elif _ID.fullmatch(path.name) and self._owned_directory(path):
                try:
                    with self._open_unlocked(path.name) as (meta, _, __):
                        entries.append((meta["created_timestamp"], path, meta["storage_bytes"]))
                except HTTPException:
                    self._remove(path)
        return sorted(entries)

    def _make_room(self, entries, size):
        while entries and (len(entries) >= self.limits.max_reports
                or sum(entry[2] for entry in entries) + size > self.limits.max_cache_bytes):
            _, path, __ = entries.pop(0)
            if not self._remove(path):
                raise HTTPException(409, "报告目录出现未知内容，未执行淘汰")

    def create(self, execution_ids):
        """Consume exactly one core snapshot and atomically publish its files."""
        with self._create_lock():
            with self._publication_lock(exclusive=True):
                entries = self._entries()
            staging = Path(tempfile.mkdtemp(prefix=".staging-", dir=self.directory))
            try:
                return self._create(execution_ids, staging, entries)
            except HTTPException:
                raise
            except (ValueError, TypeError, KeyError, RecursionError, sqlite3.DatabaseError) as exc:
                raise HTTPException(409, "报告物化完整性校验失败：" + str(exc)) from exc
            except OSError as exc:
                if exc.errno in {errno.ENOSPC, errno.EDQUOT}:
                    raise HTTPException(507, "报告缓存空间不足") from exc
                raise
            finally:
                if staging.exists():
                    self._remove(staging)

    def _create(self, execution_ids, staging, entries):
        db = sqlite3.connect(staging / "index.sqlite3")
        try:
            db.executescript("""PRAGMA journal_mode=OFF; PRAGMA synchronous=OFF;
                CREATE TABLE nodes (sha256 TEXT PRIMARY KEY, data BLOB NOT NULL);
                CREATE TABLE cases (execution_id TEXT, ordinal INTEGER, node_sha256 TEXT NOT NULL,
                    PRIMARY KEY(execution_id, ordinal)) WITHOUT ROWID;""")
            writer = _NodeWriter(db, self.limits.max_depth)
            counts = {}

            def sink(execution_id, ordinal, case):
                if ordinal != counts.get(execution_id, 0):
                    raise ValueError("报告案例顺序不连续")
                identity = writer.encode(case)
                db.execute("INSERT INTO cases VALUES (?, ?, ?)", (execution_id, ordinal, identity))
                counts[execution_id] = ordinal + 1
                if ordinal % 32 == 0:
                    size = db.execute("PRAGMA page_count").fetchone()[0] * db.execute("PRAGMA page_size").fetchone()[0]
                    self._check_size(size)

            summary = self.core.compare(execution_ids, case_sink=sink)
            summary = {key: value for key, value in summary.items() if key not in {"sha256", "schema_version"}}
            if counts != {item["id"]: item["case_count"] for item in summary["executions"]}:
                raise ValueError("报告案例计数不匹配")
            db.commit()
            index_size = (staging / "index.sqlite3").stat().st_size
            report_sha, report_size, report_file_sha = self._write_export(staging / "report.json", db, summary, index_size)
        finally:
            db.close()
        report_id = "pcr-" + report_sha
        destination = self.directory / report_id
        now = time.time()
        snapshot = {**summary, "schema_version": SCHEMA, "report_schema_version": REPORT_SCHEMA,
            "id": report_id, "sha256": report_sha, "created_at": _utc(now),
            "expires_at": _utc(now + self.limits.ttl_seconds), "bytes": report_size,
            "download_url": f"/api/protocol-comparisons/{report_id}/export"}
        files = {}
        for name in ("index.sqlite3", "report.json"):
            with (staging / name).open("rb") as file:
                os.fsync(file.fileno())
                files[name] = {"bytes": os.fstat(file.fileno()).st_size,
                    "sha256": report_file_sha if name == "report.json" else _file_hash(file)}
        meta = {"snapshot": snapshot, "files": files, "created_timestamp": now,
            "expires_timestamp": now + self.limits.ttl_seconds, "storage_bytes": index_size + report_size}
        # Include metadata itself in quota accounting; stabilize its decimal size.
        while True:
            data = _json({**meta, "sha256": _digest(_json(meta))})
            size = index_size + report_size + len(data)
            if size == meta["storage_bytes"]:
                break
            meta["storage_bytes"] = size
        self._check_size(size)
        if len(data) > _META_LIMIT:
            raise HTTPException(413, "报告元数据过大")
        if size > self.limits.max_cache_bytes:
            raise HTTPException(507, "报告超过缓存总容量")
        with (staging / "metadata.json").open("xb") as file:
            file.write(data)
            file.flush()
            os.fsync(file.fileno())
        for path in staging.iterdir():
            path.chmod(0o400)
        self._sync_directory(staging)
        if self.shared is not None:
            return self.shared.publish(report_id, staging, self.limits)
        with self._publication_lock(exclusive=True):
            if destination.exists():
                with self._open_unlocked(report_id) as (existing, _, __):
                    return existing["snapshot"]
            self._make_room(entries, size)
            os.rename(staging, destination)
            self._sync_directory(self.directory)
        return snapshot

    def _check_size(self, size):
        if size > self.limits.max_report_bytes:
            raise HTTPException(413, "报告超过单份缓存容量上限")

    @staticmethod
    def _sync_directory(path):
        fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)

    def _write_export(self, path, db, summary, index_size):
        body = hashlib.sha256()
        with path.open("xb") as file:
            def write(raw):
                file.write(raw)
                body.update(raw)
                self._check_size(index_size + file.tell())

            def value(item):
                for chunk in _ENCODER.iterencode(item):
                    write(chunk.encode("utf-8"))

            def fields(item, special=None):
                write(b"{")
                for index, key in enumerate(sorted(item)):
                    if index:
                        write(b",")
                    value(key)
                    write(b":")
                    if special and key in special:
                        special[key]()
                    else:
                        value(item[key])
                write(b"}")

            def executions():
                write(b"[")
                for index, item in enumerate(summary["executions"]):
                    if index:
                        write(b",")

                    def refs():
                        write(b"[")
                        for ordinal, row in enumerate(db.execute(
                                "SELECT node_sha256 FROM cases WHERE execution_id=? ORDER BY ordinal", (item["id"],))):
                            if ordinal:
                                write(b",")
                            value(row[0])
                        write(b"]")

                    fields({**item, "case_refs": None}, {"case_refs": refs})
                write(b"]")

            def nodes():
                write(b"{")
                for index, (identity, data) in enumerate(db.execute("SELECT sha256, data FROM nodes ORDER BY sha256")):
                    if index:
                        write(b",")
                    value(identity)
                    write(b":")
                    write(data)
                write(b"}")

            fields({**summary, "schema_version": REPORT_SCHEMA, "node_codec": NODE_CODEC, "nodes": None},
                {"executions": executions, "nodes": nodes})
            identity = body.hexdigest()
            # The hash is canonical JSON without its sha256 field. Appending the
            # field avoids buffering the report; the final file need not be sorted.
            file.seek(-1, os.SEEK_CUR)
            file.write(b',"sha256":' + _json(identity) + b"}")
            self._check_size(index_size + file.tell())
            size = file.tell()
            file.flush()
            os.fsync(file.fileno())
        with path.open("rb") as file:
            file_sha = _file_hash(file)
        return identity, size, file_sha

    @contextmanager
    def _open(self, report_id):
        if not isinstance(report_id, str) or not _ID.fullmatch(report_id):
            raise HTTPException(422, "报告 ID 无效")
        if self.shared is not None:
            expected = self.shared.identity(report_id)
            destination = self.directory / report_id
            with self._publication_lock():
                if (expected and self._verified.get(report_id, (None,))[0] == expected
                        and destination.is_dir()):
                    with self._open_unlocked(report_id, expected=expected) as opened:
                        yield opened
                    return
            with self._publication_lock(exclusive=True):
                self._restore_shared(report_id, destination)
                with self._open_unlocked(report_id) as opened:
                    yield opened
            return
        with self._publication_lock():
            with self._open_unlocked(report_id) as opened:
                yield opened

    def _restore_shared(self, report_id, destination):
        expected = self.shared.identity(report_id)
        if expected is None:
            # Adopt still-valid snapshots from the pre-upgrade directory, including
            # retained migration files, only after verifying the complete snapshot.
            legacy = self.legacy_directory / report_id
            files = getattr(getattr(self.core, "manager", None), "domain_files", None)
            if files is not None and not legacy.exists():
                files.hydrate(legacy, tree=True, max_bytes=self.limits.max_report_bytes)
            with self._open_unlocked(report_id, path=legacy) as (meta, _, __):
                self._check_size(meta["storage_bytes"])
                if meta["storage_bytes"] > self.limits.max_cache_bytes:
                    raise HTTPException(507, "报告超过缓存总容量")
                self.shared.publish(report_id, legacy, self.limits, adopt=True)
            # The complete verified copy is now held by the shared store.
            self._remove(legacy)
            expected = self.shared.identity(report_id)
        entries = self._entries(clean_staging=False)
        if expected and destination.exists() and self._verified.get(report_id, (None,))[0] == expected:
            return
        staging = Path(tempfile.mkdtemp(prefix=".fetch-", dir=self.directory))
        try:
            limit = min(self.limits.max_report_bytes, self.limits.max_cache_bytes)
            size, checksum = self.shared.restore(report_id, staging, limit)
            with self._open_unlocked(report_id, path=staging, expected=checksum):
                pass
            if destination.exists() and not self._remove(destination):
                raise HTTPException(409, "报告缓存目录无效")
            self._make_room([entry for entry in entries if entry[1] != destination], size)
            os.rename(staging, destination)
        except OSError as exc:
            if exc.errno in {errno.ENOSPC, errno.EDQUOT}:
                raise HTTPException(507, "报告缓存空间不足") from exc
            raise
        finally:
            if staging.exists():
                self._remove(staging)

    @contextmanager
    def _open_unlocked(self, report_id, *, path=None, expected=None):
        if not isinstance(report_id, str) or not _ID.fullmatch(report_id):
            raise HTTPException(422, "报告 ID 无效")
        files, directory = [], None
        try:
            directory = os.open(path or self.directory / report_id, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)

            def open_file(name):
                fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
                file = os.fdopen(fd, "rb")
                files.append(file)
                _fingerprint(file)
                return file

            metadata = open_file("metadata.json")
            if os.fstat(metadata.fileno()).st_size > _META_LIMIT:
                raise ValueError("报告元数据过大")
            raw_metadata = metadata.read(_META_LIMIT + 1)
            if len(raw_metadata) > _META_LIMIT:
                raise ValueError("报告元数据过大")
            meta = json.loads(raw_metadata)
            checksum = meta.pop("sha256")
            if _digest(_json(meta)) != checksum or expected is not None and expected != checksum:
                raise ValueError("报告元数据摘要不匹配")
            snapshot = meta["snapshot"]
            if (snapshot["id"] != report_id or snapshot["sha256"] != report_id[4:]
                    or snapshot["schema_version"] != SCHEMA or snapshot["report_schema_version"] != REPORT_SCHEMA
                    or snapshot["bytes"] != meta["files"]["report.json"]["bytes"]):
                raise ValueError("报告元数据身份不匹配")
            if meta["expires_timestamp"] <= time.time():
                raise HTTPException(410, "报告已过期，请重新生成")
            index, report = open_file("index.sqlite3"), open_file("report.json")
            signature = tuple(_fingerprint(file) for file in files)
            if meta["storage_bytes"] != sum(os.fstat(file.fileno()).st_size for file in files):
                raise ValueError("报告文件总大小与登记信息不一致")
            # Same-tick writes can preserve every stat field, even after file
            # permissions are restored. Verify bytes on every read; only reuse
            # the canonical export check for these exact verified contents.
            content_hashes = []
            for name, file in (("index.sqlite3", index), ("report.json", report)):
                if os.fstat(file.fileno()).st_size != meta["files"][name]["bytes"]:
                    raise ValueError("报告文件摘要不匹配")
                content_hash = _file_hash(file)
                if content_hash != meta["files"][name]["sha256"]:
                    raise ValueError("报告文件摘要不匹配")
                content_hashes.append(content_hash)
            verified = (checksum, *content_hashes)
            if self._verified.get(report_id) != verified:
                self._verify_export(report, snapshot["sha256"])
            if tuple(_fingerprint(file) for file in files) != signature:
                raise ValueError("报告校验期间发生变化")
            self._verified[report_id] = verified
            if len(self._verified) > self.limits.max_reports:
                self._verified.popitem(last=False)
            yield meta, index, report
        except FileNotFoundError as exc:
            raise HTTPException(410, "报告不存在或已被清理，请重新生成") from exc
        except HTTPException:
            raise
        except (OSError, ValueError, TypeError, KeyError, IndexError, RecursionError, sqlite3.DatabaseError) as exc:
            raise HTTPException(409, "报告缓存完整性校验失败：" + str(exc)) from exc
        finally:
            for file in files:
                file.close()
            if directory is not None:
                os.close(directory)

    @staticmethod
    def _verify_export(file, identity):
        suffix = b',"sha256":' + _json(identity) + b"}"
        length = os.fstat(file.fileno()).st_size - len(suffix)
        if length < 1:
            raise ValueError("报告导出长度无效")
        file.seek(0)
        checksum = hashlib.sha256()
        remaining = length
        while remaining:
            chunk = file.read(min(_CHUNK, remaining))
            if not chunk:
                raise ValueError("报告导出被截断")
            checksum.update(chunk)
            remaining -= len(chunk)
        checksum.update(b"}")
        if checksum.hexdigest() != identity or file.read(len(suffix) + 1) != suffix:
            raise ValueError("报告导出身份摘要不匹配")
        file.seek(0)

    def get(self, report_id):
        with self._open(report_id) as (meta, _, __):
            return meta["snapshot"]

    def cases(self, report_id, execution_id, offset=0, limit=20):
        if type(offset) is not int or offset < 0 or type(limit) is not int or not 1 <= limit <= 100:
            raise HTTPException(422, "案例分页范围无效（每页 1–100）")
        with self._open(report_id) as (meta, index, _):
            execution = next((item for item in meta["snapshot"]["executions"] if item["id"] == execution_id), None)
            if execution is None:
                raise HTTPException(404, "执行不属于此报告")
            # Keep the already-open immutable inode; never resolve a user path.
            db = sqlite3.connect(f"file:/proc/self/fd/{index.fileno()}?mode=ro&immutable=1", uri=True)
            try:
                if db.execute("SELECT count(*) FROM cases WHERE execution_id=?", (execution_id,)).fetchone()[0] != execution["case_count"]:
                    raise ValueError("报告案例索引计数不匹配")
                reader = _NodeReader(db, self.limits.max_depth)
                rows = db.execute("SELECT ordinal, node_sha256 FROM cases WHERE execution_id=? AND ordinal>=? ORDER BY ordinal LIMIT ?",
                    (execution_id, offset, limit)).fetchall()
                if any(row[0] != offset + position for position, row in enumerate(rows)):
                    raise ValueError("报告案例索引顺序不连续")
                items = [reader.decode(row[1]) for row in rows]
                return {"items": items, "total": execution["case_count"], "offset": offset, "limit": limit}
            finally:
                db.close()

    def open_export(self, report_id):
        """Return an owned open FD: callers must close it even after disconnect."""
        with self._open(report_id) as (meta, _, report):
            owned = os.fdopen(os.dup(report.fileno()), "rb")
            snapshot = meta["snapshot"]
            return owned, {"Content-Length": str(snapshot["bytes"]),
                "Content-Disposition": f'attachment; filename="{report_id}.json"',
                "ETag": '"' + snapshot["sha256"] + '"', "X-Report-SHA256": snapshot["sha256"],
                "Cache-Control": "private, no-store"}
