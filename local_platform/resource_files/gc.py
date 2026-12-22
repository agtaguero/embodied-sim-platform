"""Bounded collection of owned resource bytes; never a general disk cleaner."""
from contextlib import contextmanager
from datetime import datetime, timezone
import fcntl
import hashlib
import json
import os
from pathlib import Path
import shutil
import stat
import uuid

from fastapi import HTTPException
from local_platform.persistence.domain import local_schema

MAX_ENTRIES = 4096
MAX_BYTES = 2 * 1024**3
MAX_VERSIONS = 10000
TERMINAL_GC_STATUSES = frozenset({'completed', 'blocked'})
OBJECT_GC_SCHEMA = "resource-object-bindings.v1"


def encoded(value):
    return json.dumps(value, sort_keys=True, separators=(',', ':'), ensure_ascii=False).encode()


def now():
    return datetime.now(timezone.utc).isoformat()


def fingerprint_keys():
    return ('device', 'inode', 'size_bytes', 'mtime_ns', 'ctime_ns', 'nlink', 'mode', 'uid', 'gid')


def fingerprint(info):
    return dict(zip(fingerprint_keys(),
                    (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns,
                     info.st_nlink, info.st_mode, info.st_uid, info.st_gid)))


class OwnedTemporary:
    def __init__(self, collector, prefix, *, directory=False):
        self.gc, self.directory = collector, directory
        self.lease = collector.lease()
        self.lease.__enter__()
        self.name = str(collector.root / (prefix + uuid.uuid4().hex))
        self.stream = None
        try:
            collector._reserve(Path(self.name).name, 'directory' if directory else 'temporary')
            if directory:
                Path(self.name).mkdir(mode=0o700)
            else:
                self.stream = open(self.name, 'x+b')
            collector._bind(Path(self.name).name, Path(self.name).stat())
        except BaseException:
            self.lease.__exit__(None, None, None)
            raise

    def __getattr__(self, name):
        return getattr(self.stream, name)

    def close(self):
        if self.lease is None:
            return
        try:
            if self.stream is not None:
                self.stream.close()
            if self.directory:
                shutil.rmtree(self.name)
            else:
                Path(self.name).unlink(missing_ok=True)
            with self.gc.repo.transaction():
                self.gc.repo.db.execute('DELETE FROM resource_byte_objects WHERE name=?', (Path(self.name).name,))
        finally:
            lease, self.lease = self.lease, None
            lease.__exit__(None, None, None)

    def __enter__(self):
        return self.name if self.directory else self

    def __exit__(self, *args):
        self.close()


class ResourceByteGC:
    def __init__(self, files, data_dir):
        self.files, self.repo, self.root = files, files.repository, files.root
        if self.root.resolve() != self.root:
            raise ValueError('Resource blob root must not traverse symlinks')
        # Keep coordination files outside the byte directory; bind it to one metadata store.
        self.control = self.root.parent / ('.' + self.root.name + '-resource-storage')
        self.control.mkdir(exist_ok=True, mode=0o700)
        if self.control.is_symlink():
            raise ValueError('Resource storage control directory must not be a symlink')
        self.root_id = {k: fingerprint(self.root.stat())[k] for k in ('device', 'inode')}
        owner = {**self.root_id, 'database': str((Path(data_dir) / 'resources/resources.sqlite3').resolve())}
        with self.repo.lock, self.lease(exclusive=True):
            marker = self.control / 'owner.json'
            if marker.exists():
                if marker.is_symlink() or marker.stat().st_size > 4096 or json.loads(marker.read_bytes()) != owner:
                    raise ValueError('Resource blob volume belongs to another metadata store or was replaced')
            else:
                with marker.open('xb') as stream:
                    stream.write(encoded(owner)); stream.flush(); os.fsync(stream.fileno())
            with self.repo.transaction():
                local_schema(self.repo.db, '''
                    CREATE TABLE IF NOT EXISTS resource_byte_objects(name TEXT PRIMARY KEY, kind TEXT NOT NULL, document TEXT NOT NULL);
                    CREATE TABLE IF NOT EXISTS resource_byte_gc(id TEXT PRIMARY KEY, created_at TEXT NOT NULL, document TEXT NOT NULL);
                    CREATE INDEX IF NOT EXISTS resource_byte_gc_pending ON resource_byte_gc(created_at)
                        WHERE coalesce(json_extract(document,'$.status'),'') NOT IN ('completed','blocked');
                    CREATE TABLE IF NOT EXISTS resource_byte_scan_cursor(id INTEGER PRIMARY KEY CHECK(id=1), last_name TEXT NOT NULL);
                ''')
                self.repo.db.execute("INSERT INTO resource_byte_scan_cursor VALUES(1,'') ON CONFLICT DO NOTHING")
        # Resume only previously authorized, durably started plans, never a preview.
        with self.repo.lock:
            pending = [json.loads(row[0]) for row in self.repo.db.execute(
                "SELECT document FROM resource_byte_gc WHERE json_extract(document,'$.status')='executing' ORDER BY created_at LIMIT 20")]
        for plan in pending:
            try:
                self.execute(plan['id'], plan['sha256'])
            except HTTPException:
                pass  # A changed input or live lease remains visible in the durable record.

    @contextmanager
    def lease(self, *, exclusive=False):
        fd = os.open(self.control / 'storage.lock', os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
        try:
            try:
                fcntl.flock(fd, (fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH) | fcntl.LOCK_NB)
            except BlockingIOError as exc:
                raise HTTPException(409, '资源文件正在上传、读取或回收，请完成当前操作后重试') from exc
            current = self.root.lstat()
            if not stat.S_ISDIR(current.st_mode) or any(getattr(current, {'device': 'st_dev', 'inode': 'st_ino'}[k]) != v for k, v in self.root_id.items()):
                raise HTTPException(409, '资源字节目录已变化，停止回收和读写')
            yield
        finally:
            os.close(fd)

    def temporary_file(self, prefix):
        return OwnedTemporary(self, prefix)

    def temporary_directory(self, prefix):
        return OwnedTemporary(self, prefix, directory=True)

    def _reserve(self, name, kind):
        with self.repo.transaction():
            self.repo.db.execute('INSERT INTO resource_byte_objects VALUES(?,?,?)',
                (name, kind, encoded({'created_at': now(), 'root': self.root_id}).decode()))

    def _bind(self, name, info):
        with self.repo.transaction():
            self.repo.db.execute('UPDATE resource_byte_objects SET document=? WHERE name=?',
                (encoded({'root': self.root_id, 'device': info.st_dev, 'inode': info.st_ino}).decode(), name))

    def reserve_blob(self, source, sha):
        """Record the inode before publication, independently of its metadata transaction."""
        with self.repo.transaction():
            if os.path.lexists(self.root / sha):
                return  # Never adopt an unowned pre-existing file.
            info = Path(source).stat()
            row = self.repo.db.execute('SELECT document FROM resource_byte_objects WHERE name=?', (sha,)).fetchone()
            owner = json.loads(row[0]) if row else {'root': self.root_id, 'sources': []}
            source_id = {'device': info.st_dev, 'inode': info.st_ino}
            if source_id not in owner.setdefault('sources', []):
                if len(owner['sources']) >= 64:
                    raise HTTPException(409, '同摘要上传预约过多，请先完成当前上传')
                owner['sources'].append(source_id)
            self.repo.db.execute('INSERT INTO resource_byte_objects VALUES(?,?,?) ON CONFLICT(name) DO UPDATE SET kind=excluded.kind,document=excluded.document',
                (sha, 'blob', encoded(owner).decode()))

    def _live(self):
        count = self.repo.db.execute('SELECT COUNT(*) FROM versions').fetchone()[0]
        if count > MAX_VERSIONS:
            raise HTTPException(413, '资源回收版本扫描超过10000项预算')
        metadata_bytes = 0
        for row in self.repo.db.execute('SELECT length(CAST(document AS BLOB)) FROM versions'):
            metadata_bytes += row[0]
            if metadata_bytes > 64 * 1024**2:
                raise HTTPException(413, '资源版本元数据超过64 MiB扫描预算')
        rows = self.repo.db.execute("SELECT json_extract(f.value,'$.sha256') FROM versions v, json_each(v.document,'$.data.files') f")
        result = set()
        for index, row in enumerate(rows):
            if index >= MAX_ENTRIES * 128:
                raise HTTPException(413, '资源文件声明超过扫描预算')
            result.add(row[0])
        return result

    def _inventory(self, name, kind, owner, budget):
        path = self.root / name
        info = path.lstat()
        if owner.get('root') != self.root_id or not any(source.get('device') == info.st_dev and source.get('inode') == info.st_ino for source in owner.get('sources', [owner])):
            raise ValueError('归属或文件身份已变化')
        directories, files = [], []
        pending = [path]
        while pending:
            current = pending.pop()
            info = current.lstat()
            relative = current.relative_to(self.root).as_posix()
            budget['entries'] += 1
            if budget['entries'] > MAX_ENTRIES:
                raise HTTPException(413, '资源回收清单超过4096项预算')
            if stat.S_ISDIR(info.st_mode) and kind == 'directory':
                directories.append({'path': relative, 'device': info.st_dev, 'inode': info.st_ino})
                # Bounded enumeration, including empty directories.
                with os.scandir(current) as children:
                    for child in children:
                        if len(pending) + budget['entries'] >= MAX_ENTRIES:
                            raise HTTPException(413, '资源回收目录超过4096项预算')
                        pending.append(Path(child.path))
                continue
            if not stat.S_ISREG(info.st_mode):
                raise ValueError('仅回收归属明确的普通文件')
            budget['bytes'] += info.st_size
            if budget['bytes'] > MAX_BYTES:
                raise HTTPException(413, '资源回收哈希读取超过2 GiB预算')
            sha = hashlib.sha256()
            with os.fdopen(os.open(current, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), 'rb') as stream:
                if fingerprint(os.fstat(stream.fileno())) != fingerprint(info):
                    raise ValueError('读取前文件变化')
                count = 0
                for chunk in iter(lambda: stream.read(1024**2), b''):
                    count += len(chunk)
                    if count > info.st_size:
                        raise ValueError('哈希期间文件增长，停止读取')
                    sha.update(chunk)
                if fingerprint(os.fstat(stream.fileno())) != fingerprint(info):
                    raise ValueError('哈希期间文件变化')
            if kind == 'blob' and sha.hexdigest() != name:
                raise ValueError('blob内容摘要与名称不同')
            files.append({'path': relative, **fingerprint(info), 'sha256': sha.hexdigest()})
        return {'name': name, 'kind': kind, 'files': sorted(files, key=lambda x: x['path']),
                'directories': sorted(directories, key=lambda x: x['path'], reverse=True)}

    def _save(self, plan):
        self.repo.db.execute('UPDATE resource_byte_gc SET document=? WHERE id=?', (encoded(plan).decode(), plan['id']))

    def preview(self):
        # Bounded pruning commits separately: repeated requests make progress even if the
        # remaining ledger exceeds the preview budget. An exclusive lease excludes publishers.
        with self.repo.lock, self.lease(exclusive=True):
            with self.repo.transaction():
                self._prune_absent_reservations()
            with self.repo.transaction():
                return self._preview()

    @staticmethod
    def _require_local_plan(plan):
        if (not isinstance(plan, dict) or 'schema' in plan or 'storage' in plan
                or 'root' not in plan or not isinstance(plan.get('objects'), list)):
            raise HTTPException(409, '此记录不是本地文件回收计划，请在当前存储重新预览')

    def _pending_object_names(self):
        # Preview can still execute; executing must retain owners needed by recovery.
        # Completed and blocked are terminal (blocked requires a new preview).
        # Unknown future states fail closed by retaining their object reservations.
        names, size = set(), 0
        # A rollback retains object-only previews for history. They never own a
        # local path. Filter them before LIMIT so they cannot starve local plans.
        rows = self.repo.db.execute("""
            SELECT document FROM resource_byte_gc
            WHERE coalesce(json_extract(document,'$.status'),'') NOT IN ('completed','blocked')
              AND NOT coalesce(json_extract(document,'$.schema')=?
                   AND json_extract(document,'$.storage')='versioned_object'
                   AND json_extract(document,'$.status')='preview'
                   AND json_type(document,'$.candidates')='array'
                   AND json_type(document,'$.objects') IS NULL AND json_type(document,'$.root') IS NULL, false)
            ORDER BY created_at DESC LIMIT ?""", (OBJECT_GC_SCHEMA, MAX_VERSIONS + 1))
        for index, row in enumerate(rows):
            size += len(row[0].encode('utf-8'))
            if index >= MAX_VERSIONS or size > 64 * 1024**2:
                raise HTTPException(413, '回收计划保护扫描超过10000记录或64 MiB预算，保留预约')
            plan = json.loads(row[0])
            self._require_local_plan(plan)
            if plan.get('status') not in TERMINAL_GC_STATUSES:
                names.update(item['name'] for item in plan['objects'])
                if len(names) > MAX_ENTRIES:
                    raise HTTPException(413, '未终结回收计划保护对象超过4096项，保留预约')
        return names

    def _prune_absent_reservations(self):
        protected = self._pending_object_names()
        cursor = self.repo.db.execute('SELECT last_name FROM resource_byte_scan_cursor WHERE id=1').fetchone()[0]
        query = 'SELECT name,kind,document FROM resource_byte_objects WHERE name>? ORDER BY name LIMIT ?'
        rows = self.repo.db.execute(query, (cursor, MAX_ENTRIES)).fetchall()
        if not rows and cursor:
            rows = self.repo.db.execute(query, ('', MAX_ENTRIES)).fetchall()
        self.repo.db.execute('UPDATE resource_byte_scan_cursor SET last_name=? WHERE id=1', (rows[-1][0] if rows else '',))
        for name, kind, raw in rows:
            owner = json.loads(raw)
            if (name not in protected and kind in {'blob', 'temporary', 'directory'} and name not in {'.', '..'}
                    and Path(name).name == name and owner.get('root') == self.root_id
                    and not os.path.lexists(self.root / name)):
                self.repo.db.execute('DELETE FROM resource_byte_objects WHERE name=?', (name,))

    def _preview(self):
        live = self._live()
        rows = self.repo.db.execute('SELECT name,kind,document FROM resource_byte_objects ORDER BY name LIMIT ?', (MAX_ENTRIES + 1,)).fetchall()
        if len(rows) > MAX_ENTRIES:
            raise HTTPException(413, '资源归属账本超过4096项预算')
        known = {row[0] for row in rows}
        unknown = 0
        with os.scandir(self.root) as entries:
            for index, entry in enumerate(entries):
                if index >= MAX_ENTRIES:
                    raise HTTPException(413, '资源字节目录超过4096项扫描预算')
                unknown += entry.name not in known
        candidates, retained = [], []
        budget = {'entries': 0, 'bytes': 0}
        for name, kind, raw in rows:
            if kind == 'blob' and name in live:
                retained.append({'name': name, 'reason': '仍被资源版本声明引用'}); continue
            try:
                item = self._inventory(name, kind, json.loads(raw), budget)
            except FileNotFoundError:
                continue
            except (ValueError, OSError) as exc:
                retained.append({'name': name, 'reason': str(exc)}); continue
            candidates.append(item)
        plan = {'id': 'rgc-' + uuid.uuid4().hex, 'created_at': now(), 'root': self.root_id,
            'objects': candidates, 'retained': retained, 'unknown_retained': unknown,
            'file_count': sum(len(item['files']) for item in candidates),
            'byte_count': sum(file['size_bytes'] for item in candidates for file in item['files']),
            'limits': {'entries': MAX_ENTRIES, 'bytes': MAX_BYTES, 'post_unlink_bytes': MAX_BYTES, 'versions': MAX_VERSIONS}}
        plan['sha256'] = hashlib.sha256(encoded(plan)).hexdigest()
        plan.update(status='preview', intents=[], removed=[], removed_bytes=0)
        self.repo.db.execute('INSERT INTO resource_byte_gc VALUES(?,?,?)', (plan['id'], plan['created_at'], encoded(plan).decode()))
        return plan

    def get(self, identifier):
        with self.repo.lock:
            row = self.repo.db.execute('SELECT document FROM resource_byte_gc WHERE id=?', (identifier,)).fetchone()
        if row is None:
            raise HTTPException(404, '资源回收计划不存在')
        return json.loads(row[0])

    def history(self):
        with self.repo.lock:
            rows = self.repo.db.execute('SELECT document FROM resource_byte_gc ORDER BY created_at DESC LIMIT 20').fetchall()
        return {'items': [json.loads(row[0]) for row in rows]}

    def _validate(self, plan):
        live = self._live()
        budget = {'entries': 0, 'bytes': 0}
        actual_files, expected_files_all = {}, {}
        for item in plan['objects']:
            if item['kind'] == 'blob' and item['name'] in live:
                raise HTTPException(409, '预览后新增资源引用，已保留文件；请重新预览')
            owner = self.repo.db.execute('SELECT document FROM resource_byte_objects WHERE name=?', (item['name'],)).fetchone()
            if owner is None:
                raise HTTPException(409, '资源归属记录已变化')
            expected_files = {f['path']: f for f in item['files']}
            try:
                actual = self._inventory(item['name'], item['kind'], json.loads(owner[0]), budget)
            except FileNotFoundError:
                actual = {'files': [], 'directories': []}
            except (ValueError, OSError) as exc:
                raise HTTPException(409, '预览后文件变化，已保留：' + str(exc)) from exc
            actual_files.update({file['path']: file for file in actual['files']})
            expected_files_all.update(expected_files)
            present = {f['path'] for f in actual['files']}
            if any(path not in present and path not in plan['intents'] for path in expected_files):
                raise HTTPException(409, '预览后文件丢失，请重新预览')
            expected_dirs = {d['path']: d for d in item['directories']}
            if plan['status'] == 'preview' and set(expected_dirs) != {d['path'] for d in actual['directories']}:
                raise HTTPException(409, '预览后目录丢失，请重新预览')
            if any(expected_dirs.get(d['path']) != d for d in actual['directories']):
                raise HTTPException(409, '预览后目录变化，已保留')

        # A crash can occur after unlink but before its result commits. Reconcile only
        # missing paths with durable intents, a matching content hash/stable inode metadata,
        # and exactly the corresponding link-count decrease. No unexplained ctime change.
        observed = plan.setdefault('observed_unlinks', [])
        for path, actual in actual_files.items():
            original = expected_files_all.get(path)
            if original is None or path in plan['removed']:
                raise HTTPException(409, '预览后文件变化，已保留；请重新预览')
            expected = self._current_file(original, plan)
            if actual == expected:
                continue
            pending = [name for name in plan['intents'] if name not in observed and name not in actual_files
                and name in expected_files_all and self._inode_key(expected_files_all[name]) == self._inode_key(original)]
            stable = {key: value for key, value in expected.items() if key not in {'ctime_ns', 'nlink'}}
            if (not pending or 'nlink' not in expected
                    or any(actual.get(key) != value for key, value in stable.items())
                    or actual['nlink'] != expected['nlink'] - len(pending)):
                raise HTTPException(409, '预览后文件变化，已保留；请重新预览')
            plan.setdefault('inode_updates', {})[self._inode_key(original)] = {
                key: actual[key] for key in fingerprint_keys()}
            observed.extend(pending)

    @staticmethod
    def _inode_key(file):
        return str(file['device']) + ':' + str(file['inode'])

    def _current_file(self, file, plan):
        return {**file, **plan.get('inode_updates', {}).get(self._inode_key(file), {})}

    def execute(self, identifier, expected_sha):
        with self.repo.lock, self.lease(exclusive=True):
            plan = self.get(identifier)
            self._require_local_plan(plan)
            fixed = {key: plan[key] for key in ('id', 'created_at', 'root', 'objects', 'retained',
                'unknown_retained', 'file_count', 'byte_count', 'limits')}
            if plan['sha256'] != expected_sha or hashlib.sha256(encoded(fixed)).hexdigest() != expected_sha:
                raise HTTPException(409, '资源回收清单摘要不匹配')
            if plan['status'] == 'completed':
                return plan
            if plan['status'] == 'blocked':
                raise HTTPException(409, '此回收记录已保留失败原因，请重新预览')
            resuming = plan['status'] == 'executing'
            try:
                with self.repo.transaction():
                    self._validate(plan)
                    plan.update(status='executing', started_at=plan.get('started_at', now()))
                    self._save(plan)
                verification_budget = {'bytes': 0}
                for item in plan['objects']:
                    for file in item['files']:
                        path = file['path']
                        if path in plan['removed']:
                            continue
                        allow_missing = path in plan['intents']
                        # Intent commits before unlink. References are rechecked in the deletion transaction.
                        with self.repo.transaction():
                            if path not in plan['intents']:
                                plan['intents'].append(path)
                            self._save(plan)
                        with self.repo.transaction():
                            if item['kind'] == 'blob' and item['name'] in self._live():
                                raise HTTPException(409, '回收期间新增引用，剩余文件已保留')
                            updated = self._unlink_file(self._current_file(file, plan), item['directories'],
                                allow_missing=allow_missing, verification_budget=verification_budget)
                            if updated is not None:
                                plan.setdefault('inode_updates', {})[self._inode_key(file)] = updated
                            if path not in plan.setdefault('observed_unlinks', []):
                                plan['observed_unlinks'].append(path)
                            plan['removed'].append(path)
                            plan['removed_bytes'] += file['size_bytes']
                            self._save(plan)
                    for directory in item['directories']:
                        target = self.root / directory['path']
                        if os.path.lexists(target):
                            info = target.lstat()
                            if not stat.S_ISDIR(info.st_mode) or info.st_dev != directory['device'] or info.st_ino != directory['inode']:
                                raise HTTPException(409, '回收目录身份变化，已保留')
                            target.rmdir(); self._sync(target.parent)
                        elif not resuming:
                            raise HTTPException(409, '回收期间目录丢失，请重新预览')
                with self.repo.transaction():
                    plan.update(status='completed', finished_at=now())
                    self._save(plan)
                    self.repo.db.executemany('DELETE FROM resource_byte_objects WHERE name=?', [(item['name'],) for item in plan['objects']])
                return plan
            except (HTTPException, OSError) as exc:
                with self.repo.transaction():
                    plan.update(status='blocked', error=str(exc.detail if isinstance(exc, HTTPException) else exc), finished_at=now())
                    self._save(plan)
                raise HTTPException(409, plan['error']) from exc

    def _unlink_file(self, file, directories, *, allow_missing, verification_budget):
        # Walk with no-follow directory descriptors so an ancestor swap cannot redirect unlink.
        parts = Path(file['path']).parts
        expected = {item['path']: item for item in directories}
        descriptor = os.open(self.root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            for index, part in enumerate(parts[:-1]):
                try:
                    child = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=descriptor)
                except FileNotFoundError:
                    if allow_missing:
                        return  # A previous durable intent may have completed before a crash.
                    raise HTTPException(409, '回收期间父目录丢失，请重新预览')
                info = os.fstat(child)
                owner = expected.get('/'.join(parts[:index + 1]), {})
                if info.st_dev != owner.get('device') or info.st_ino != owner.get('inode'):
                    os.close(child)
                    raise HTTPException(409, '回收期间父目录身份变化，已保留')
                os.close(descriptor); descriptor = child
            try:
                info = os.stat(parts[-1], dir_fd=descriptor, follow_symlinks=False)
            except FileNotFoundError:
                if allow_missing:
                    return
                raise HTTPException(409, '回收期间文件丢失，请重新预览')
            if not stat.S_ISREG(info.st_mode) or fingerprint(info) != {key: file[key] for key in fingerprint(info)}:
                raise HTTPException(409, '回收期间文件变化，已保留')
            # Hold the verified inode across unlink so its precise resulting ctime/link
            # count can be journaled for other aliases without relaxing their checks.
            handle = os.open(parts[-1], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=descriptor)
            try:
                if fingerprint(os.fstat(handle)) != fingerprint(info):
                    raise HTTPException(409, '回收期间文件句柄身份变化，已保留')
                os.unlink(parts[-1], dir_fd=descriptor)
                after = fingerprint(os.fstat(handle))
                stable = {key: value for key, value in fingerprint(info).items() if key not in {'ctime_ns', 'nlink'}}
                if any(after[key] != value for key, value in stable.items()) or after['nlink'] != info.st_nlink - 1:
                    raise HTTPException(409, 'unlink期间发生额外文件或硬链接变化，剩余文件已保留')
                if after['nlink']:
                    verification_budget['bytes'] += file['size_bytes']
                    if verification_budget['bytes'] > MAX_BYTES:
                        raise HTTPException(413, '硬链接删除后核验超过2 GiB预算')
                    digest, size = hashlib.sha256(), 0
                    while chunk := os.read(handle, 1024**2):
                        size += len(chunk)
                        if size > file['size_bytes']:
                            raise HTTPException(409, 'unlink期间文件增长，剩余文件已保留')
                        digest.update(chunk)
                    if digest.hexdigest() != file['sha256'] or fingerprint(os.fstat(handle)) != after:
                        raise HTTPException(409, 'unlink期间文件内容变化，剩余文件已保留')
                os.fsync(descriptor)
                return after
            finally:
                os.close(handle)
        finally:
            os.close(descriptor)

    @staticmethod
    def _sync(directory):
        descriptor = os.open(directory, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(descriptor)
        finally:
            os.close(descriptor)
