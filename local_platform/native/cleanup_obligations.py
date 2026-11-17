"""Durable cleanup barriers shared by lease release and crash recovery."""
from contextlib import contextmanager
import fcntl
import json
import os
from pathlib import Path
import re

HEADER = b'{"schema":"execution-lease-supervision.v1"}\n'
RECEIPT_SCHEMA = 'native-process-cleanup.v1'
MAXIMUM = 8 * 1024**2


def cleanup_receipt(binding, pid):
    with Path(binding['receipt']).open('rb') as stream:
        raw = stream.read(4097)
    if len(raw) > 4096:
        raise RuntimeError('Native cleanup receipt exceeds its budget')
    value = json.loads(raw)
    return verify_receipt(value, binding, pid)


def verify_receipt(value, binding, pid):
    if (value.get('schema') != RECEIPT_SCHEMA or value.get('nonce') != binding['nonce']
            or value.get('supervisor_pid') != pid or value.get('cleanup_complete') is not True
            or type(value.get('returncode')) is not int):
        raise RuntimeError('Native cleanup receipt does not match its supervisor')
    return value


def guard_path(path):
    return Path(str(path) + '.supervision-guard')


@contextmanager
def _journal(path):
    path = Path(path)
    guard = os.open(guard_path(path), os.O_RDWR | os.O_CREAT | os.O_CLOEXEC | os.O_NOFOLLOW, 0o600)
    try:
        fcntl.flock(guard, fcntl.LOCK_EX)
        descriptor = os.open(path, os.O_RDWR | os.O_APPEND | os.O_CLOEXEC | os.O_NOFOLLOW)
        try:
            raw = os.read(descriptor, MAXIMUM + 1)
            if len(raw) > MAXIMUM:
                raise RuntimeError('Execution lease supervision journal exceeds its budget')
            if not raw:
                yield descriptor, None  # Historical empty lease files.
                return
            if not raw.startswith(HEADER) or not raw.endswith(b'\n'):
                raise RuntimeError('Execution lease supervision journal is incomplete')
            records = [json.loads(line) for line in raw[len(HEADER):].splitlines()]
            yield descriptor, records
        finally:
            os.close(descriptor)
    finally:
        os.close(guard)


def _append(descriptor, value):
    data = json.dumps(value, sort_keys=True, separators=(',', ':')).encode() + b'\n'
    if os.fstat(descriptor).st_size + len(data) > MAXIMUM:
        raise RuntimeError('Execution lease supervision journal exceeds its budget')
    while data:
        count = os.write(descriptor, data)
        if count <= 0:
            raise OSError('Execution lease supervision journal write failed')
        data = data[count:]
    os.fsync(descriptor)


def register_supervision(pass_fds, binding, pid, obligations):
    """Register every inherited platform lease before permitting native startup."""
    visited = set()
    for fd in pass_fds:
        path = Path(os.readlink(f'/proc/self/fd/{fd}'))
        if path.parent.name != 'execution-capacity-leases' or re.fullmatch(r'[a-f0-9]{32}\.lock', path.name) is None:
            continue
        try:
            header = os.pread(fd, len(HEADER), 0)
        except OSError as exc:
            raise RuntimeError('Execution lease supervision header cannot be read') from exc
        if header != HEADER:
            raise RuntimeError('Execution lease supervision header is missing or invalid')
        info = os.fstat(fd)
        identity = (info.st_dev, info.st_ino)
        if identity in visited:
            continue
        visited.add(identity)
        with _journal(path) as (journal, records):
            actual = os.fstat(journal)
            if identity != (actual.st_dev, actual.st_ino) or records is None:
                raise RuntimeError('Execution lease supervision identity changed')
            if any(row.get('kind') == 'sealed' for row in records):
                raise RuntimeError('Execution lease is already releasing; native startup refused')
            _append(journal, {'kind': 'supervisor', 'pid': pid, **binding})
            obligations.append({'path': str(path), 'device': identity[0], 'inode': identity[1],
                                'pid': pid, **binding})


def confirm_supervision(obligations, receipt):
    """Persist verified receipts before an invocation's temporary directory exits."""
    for obligation in obligations:
        verify_receipt(receipt, obligation, obligation['pid'])
        with _journal(obligation['path']) as (descriptor, records):
            info = os.fstat(descriptor)
            if (info.st_dev, info.st_ino) != (obligation['device'], obligation['inode']) or records is None:
                raise RuntimeError('Execution lease supervision identity changed before confirmation')
            binding = {key: obligation[key] for key in ('pid', 'nonce', 'receipt')}
            if not any(row == {'kind': 'supervisor', **binding} for row in records):
                raise RuntimeError('Cleanup confirmation has no registered native execution')
            confirmed = {'kind': 'confirmed', **binding, 'evidence': receipt}
            if confirmed not in records:
                _append(descriptor, confirmed)


def seal_supervision(path, *, required=False):
    """Freeze obligations before releasing the parent copy of a lease FD."""
    with _journal(path) as (descriptor, records):
        if records is None:
            if required:
                raise RuntimeError('Execution lease supervision journal is missing')
            return []
        if not any(row.get('kind') == 'sealed' for row in records):
            _append(descriptor, {'kind': 'sealed'})
        return records


def assert_cleanup_complete(path, *, required=False):
    """FD availability cannot replace bound ECHILD receipts, including recovery."""
    records = seal_supervision(path, required=required)
    for row in records:
        if row.get('kind') == 'supervisor':
            confirmed = next((item for item in records if item.get('kind') == 'confirmed'
                and all(item.get(key) == row[key] for key in ('pid', 'nonce', 'receipt'))), None)
            if confirmed is None:
                cleanup_receipt(row, row['pid'])
            else:
                verify_receipt(confirmed['evidence'], row, row['pid'])
        elif row.get('kind') not in {'sealed', 'confirmed'}:
            raise RuntimeError('Unknown execution lease supervision obligation')
