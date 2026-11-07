#!/usr/bin/env python3
"""Prepare fixed official RoboCasa Pi05 assets; no runtime changes or admission.

Without --execute this prints a plan without writes or network. --offline installs
from verified cache only. A single cache lock excludes concurrent setup writers.
"""
from __future__ import annotations

import argparse
from contextlib import contextmanager
import ctypes
import fcntl
import hashlib
import http.client
import json
import os
import re
from pathlib import Path, PurePosixPath
import shutil
import signal
import stat
import sys
import tarfile
import tempfile
import time
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parents[2]
SPEC_ROOT = ROOT / 'config/runtime-specs/policy-pi05-robocasa'
SPEC_HASHES = {
    'checkpoint.json': '1fe957ce716d69b951981a798f8f7630bc0ba8e8b38fa53a8e312ba550bdc182',
    'source.json': 'c0e1822233aaa232b0deb788a27028a91c74add093209083a52b7e05afde3a54',
}
BLOCK = 4 * 1024**2
MANIFEST = 'installation.json'


class SetupError(RuntimeError):
    pass


def canonical(path):
    path = Path(path)
    if not path.is_absolute() or '..' in path.parts or path != path.resolve():
        raise SetupError('Paths must be canonical absolute paths without symlinks')
    return path


def relative(name):
    p = PurePosixPath(name)
    if (not name or p.is_absolute() or str(p) != name or '..' in p.parts
            or '\\' in name or any(ord(c) < 32 for c in name)):
        raise SetupError('Unsafe relative path')
    return p


def mkdir(path):
    canonical(path)
    path.mkdir(parents=True, exist_ok=True)
    canonical(path)
    if not path.is_dir():
        raise SetupError('Expected a directory')


def regular(path, mode='rb'):
    canonical(path)
    flags = {'rb': os.O_RDONLY, 'xb': os.O_WRONLY | os.O_CREAT | os.O_EXCL,
             'ab': os.O_WRONLY | os.O_APPEND}[mode]
    fd = os.open(path, flags | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
    info = os.fstat(fd)
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        os.close(fd)
        raise SetupError('Expected a single-link regular file')
    return os.fdopen(fd, mode)


def tick(deadline):
    if time.monotonic() >= deadline:
        raise SetupError('Total time limit reached; resumable cache retained')


def digest_file(path, item, deadline=float('inf')):
    digest = hashlib.sha256() if item['digest_type'] == 'sha256' else hashlib.sha1()
    if item['digest_type'] == 'git-blob-sha1':
        digest.update(f"blob {item['size']}\0".encode())
    with regular(path) as stream:
        before = os.fstat(stream.fileno())
        if before.st_size != item['size']:
            raise SetupError(f'Size mismatch: {path}')
        count = 0
        while block := stream.read(BLOCK):
            tick(deadline)
            count += len(block)
            if count > item['size']:
                raise SetupError('File grew beyond expected size')
            digest.update(block)
        after = os.fstat(stream.fileno())
        if ((before.st_size, before.st_mtime_ns, before.st_ctime_ns)
                != (after.st_size, after.st_mtime_ns, after.st_ctime_ns)):
            raise SetupError('File changed while hashing')
    if count != item['size'] or digest.hexdigest() != item['digest']:
        raise SetupError(f'Digest mismatch: {path}; retained for inspection')
    return digest.hexdigest()


def publish(src, dst):
    """Linux renameat2: atomic publish without replacing even an empty target."""
    libc = ctypes.CDLL(None, use_errno=True)
    if not hasattr(libc, 'renameat2'):
        raise SetupError('Atomic no-replace rename requires Linux renameat2')
    result = libc.renameat2(-100, os.fsencode(src), -100, os.fsencode(dst), 1)
    if result:
        code = ctypes.get_errno()
        raise OSError(code, os.strerror(code), str(dst))


def write_json(path, value):
    with regular(path, 'xb') as stream:
        stream.write((json.dumps(value, indent=2, sort_keys=True) + '\n').encode())
        stream.flush()
        os.fsync(stream.fileno())


@contextmanager
def locked(cache):
    mkdir(cache)
    path = cache / '.setup.lock'
    canonical(path)
    fd = os.open(path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise SetupError('Unsafe setup lock')
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise SetupError('Another setup process owns this cache') from exc
        yield
    finally:
        os.close(fd)


def strong_etag(value):
    return isinstance(value, str) and re.fullmatch(r'"[\x21\x23-\x7e\x80-\xff]*"', value) is not None


def download(item, destination, deadline, *, opener=urlopen):
    """Resume only with a persisted strong ETag and exact Content-Range."""
    if destination.exists():
        digest_file(destination, item, deadline)
        return
    part = destination.with_name(destination.name + '.part')
    meta = destination.with_name(destination.name + '.part.json')
    identity = {k: item[k] for k in ('url', 'size', 'digest_type', 'digest')}
    offset, etag = 0, None
    if part.exists():
        with regular(meta) as stream:
            saved = json.load(stream)
        if saved.get('identity') != identity or not strong_etag(saved.get('etag')):
            raise SetupError('Resume identity or ETag missing/mismatched')
        etag = saved['etag']
        with regular(part) as stream:
            offset = os.fstat(stream.fileno()).st_size
        if offset > item['size']:
            raise SetupError('Partial file exceeds the fixed byte bound')
        if offset == item['size']:
            digest_file(part, item, deadline)
            publish(part, destination)
            meta.unlink()
            return
    elif meta.exists():
        # A crash after writing metadata but before creating an empty part is safe.
        with regular(meta) as stream:
            saved = json.load(stream)
        if saved.get('identity') != identity or not strong_etag(saved.get('etag')):
            raise SetupError('Orphan resume metadata has the wrong identity')
        etag = saved['etag']
    tick(deadline)
    headers = {'Accept-Encoding': 'identity', 'User-Agent': 'sim-platform-robocasa-setup/1'}
    if offset:
        headers.update({'Range': f"bytes={offset}-{item['size'] - 1}", 'If-Range': etag})
    timeout = max(0.1, min(30, deadline - time.monotonic()))
    with opener(Request(item['url'], headers=headers), timeout=timeout) as response:
        status = response.status
        actual_etag = response.headers.get('ETag')
        if not strong_etag(actual_etag):
            raise SetupError('Download requires a strong ETag')
        if etag and actual_etag != etag:
            raise SetupError('ETag changed; refusing to append to partial data')
        if response.headers.get('Content-Encoding', 'identity') != 'identity':
            raise SetupError('Encoded downloads are forbidden')
        if offset or status == 206:
            expected_range = f"bytes {offset}-{item['size'] - 1}/{item['size']}"
            if status != 206 or response.headers.get('Content-Range') != expected_range:
                raise SetupError('Resume requires exact HTTP 206 Content-Range')
        elif status != 200:
            raise SetupError('Unexpected HTTP status')
        length = response.headers.get('Content-Length')
        if length is not None and length != str(item['size'] - offset):
            raise SetupError('HTTP Content-Length differs from pinned size')
        if not meta.exists():
            write_json(meta, {'identity': identity, 'etag': actual_etag})
        with regular(part, 'ab' if part.exists() else 'xb') as output:
            received = offset
            while True:
                tick(deadline)
                # HTTPResponse.read(size) can wait indefinitely under a slow
                # trickle; read1 returns after one bounded socket read.
                reader = getattr(response, 'read1', response.read)
                data = reader(min(BLOCK, item['size'] - received + 1))
                if not data:
                    break
                if received + len(data) > item['size']:
                    raise SetupError('HTTP body exceeds the fixed byte bound')
                output.write(data)
                received += len(data)
            output.flush()
            os.fsync(output.fileno())
        if received != item['size']:
            raise SetupError('Truncated download; resumable cache retained')
    digest_file(part, item, deadline)
    publish(part, destination)
    meta.unlink()


def load_specs():
    values = []
    for name, expected in SPEC_HASHES.items():
        data = (SPEC_ROOT / name).read_bytes()
        if hashlib.sha256(data).hexdigest() != expected:
            raise SetupError(f'Pinned specification changed: {name}')
        values.append(json.loads(data))
    return tuple(values)


def transfers(checkpoint, source):
    result = []
    for item in checkpoint['files']:
        relative(item['path'])
        result.append({**item, 'cache_name': item['digest'], 'url':
            f"https://huggingface.co/{checkpoint['repo']}/resolve/{checkpoint['revision']}/"
            f"{checkpoint['prefix']}/{item['path']}?download=true"})
    result.append({'path': 'source.tar.gz', 'cache_name': source['archive_sha256'] + '.tar.gz',
                   'size': source['archive_size'], 'digest_type': 'sha256',
                   'digest': source['archive_sha256'], 'url': source['url']})
    return result


def file_inventory(root):
    found = set()
    for path in root.rglob('*'):
        canonical(path)
        info = path.lstat()
        if stat.S_ISREG(info.st_mode) and info.st_nlink == 1:
            found.add(path.relative_to(root).as_posix())
        elif not stat.S_ISDIR(info.st_mode):
            raise SetupError('Installed tree contains a link or special file')
    return found


def verify_tree(root, entries, manifest, deadline):
    if file_inventory(root) != {item['path'] for item in entries} | {MANIFEST}:
        raise SetupError('Existing installation has unexpected or missing files')
    with regular(root / MANIFEST) as stream:
        if json.load(stream) != manifest:
            raise SetupError('Existing installation identity differs; refusing overwrite')
    for item in entries:
        digest_file(root / item['path'], item, deadline)


class BoundedTarInfo(tarfile.TarInfo):
    def _proc_member(self, archive):
        archive._setup_count = getattr(archive, '_setup_count', 0) + 1
        if archive._setup_count > 1000 or self.size < 0 or self.size > 8 * 1024**2:
            raise SetupError('Source archive member bounds exceeded')
        ordinary = (tarfile.REGTYPE, tarfile.AREGTYPE, tarfile.DIRTYPE)
        extension = (tarfile.GNUTYPE_LONGNAME, tarfile.XHDTYPE, tarfile.XGLTYPE)
        if self.type not in ordinary + extension:
            raise SetupError('Source links, sparse records and special files forbidden')
        if self.type in extension and self.size > 65536:
            raise SetupError('Source archive extension is oversized')
        member = super()._proc_member(archive)
        if member.sparse is not None or any('sparse' in key.lower() for key in member.pax_headers):
            raise SetupError('Sparse source metadata forbidden')
        return member


def extract_source(archive_path, stage, source, deadline):
    expected = {item['path']: item for item in source['files']}
    seen = set()
    with regular(archive_path) as raw, tarfile.open(fileobj=raw, mode='r:gz', tarinfo=BoundedTarInfo) as archive:
        for member in archive:
            tick(deadline)
            parts = relative(member.name).parts
            if parts[0] != source['top_level']:
                raise SetupError('Wrong source archive root')
            name = '/'.join(parts[1:])
            if member.isdir():
                if member.size:
                    raise SetupError('Directory contains data')
                continue
            if name not in expected or name in seen or member.size != expected[name]['size']:
                raise SetupError('Source archive differs from exact file allowlist')
            destination = stage / name
            mkdir(destination.parent)
            with archive.extractfile(member) as incoming, regular(destination, 'xb') as output:
                count = 0
                while block := incoming.read(BLOCK):
                    tick(deadline)
                    count += len(block)
                    if count > member.size:
                        raise SetupError('Source member exceeds pinned size')
                    output.write(block)
                if count != member.size:
                    raise SetupError('Source member truncated')
            digest_file(destination, {**expected[name], 'digest_type': 'sha256',
                                     'digest': expected[name]['sha256']}, deadline)
            seen.add(name)
    if seen != set(expected):
        raise SetupError('Source archive missing pinned files')


def install(target, entries, manifest, builder, deadline):
    if target.exists():
        verify_tree(target, entries, manifest, deadline)
        return 'already_verified'
    mkdir(target.parent)
    stage = Path(tempfile.mkdtemp(prefix=f'.{target.name}.staging-', dir=target.parent))
    try:
        builder(stage)
        write_json(stage / MANIFEST, manifest)
        verify_tree(stage, entries, manifest, deadline)
        publish(stage, target)
        return 'installed'
    finally:
        # Only this process's private staging; verified download cache is retained.
        if stage.exists():
            shutil.rmtree(stage)


def run(cache, model_target, source_target, *, execute=False, offline=False,
        download_only=False, max_seconds=3600, specs=None, opener=urlopen):
    if not 1 <= max_seconds <= 86400:
        raise SetupError('Total time limit must be between 1 and 86400 seconds')
    cache, model_target, source_target = map(canonical, (cache, model_target, source_target))
    paths = (cache, model_target, source_target)
    if any(a == b or a in b.parents or b in a.parents for i, a in enumerate(paths) for b in paths[i+1:]):
        raise SetupError('Cache and installation directories must be disjoint')
    checkpoint, source = specs or load_specs()
    items = transfers(checkpoint, source)
    deadline = time.monotonic() + max_seconds
    report = {'status': 'plan', 'model_ready': False, 'checkpoint_revision': checkpoint['revision'],
              'source_revision': source['revision'], 'model_file_count': len(checkpoint['files']),
              'model_bytes': checkpoint['inference_bytes'], 'source_archive_bytes': source['archive_size'],
              'cache': str(cache), 'model_target': str(model_target), 'source_target': str(source_target),
              'offline': offline, 'max_seconds': max_seconds,
              'excluded': ['train_state', 'environment installation', 'GPU validation', 'registry admission']}
    if not execute:
        return report
    with locked(cache):
        required = sum(item['size'] for item in items if not (cache / item['cache_name']).exists())
        if not download_only:
            required += checkpoint['inference_bytes'] + sum(item['size'] for item in source['files'])
        if shutil.disk_usage(cache).free < required + 512 * 1024**2:
            raise SetupError('Insufficient disk space for cache plus independent atomic staging')
        for item in items:
            tick(deadline)
            destination = cache / item['cache_name']
            if offline:
                digest_file(destination, item, deadline)
            else:
                download(item, destination, deadline, opener=opener)
            print(json.dumps({'verified': item['path'], 'bytes': item['size']}), flush=True)
        report['status'] = 'cache_verified'
        if download_only:
            return report
        model_manifest = {'schema': 'robocasa-pi05-installation.v1', 'status': 'installed_not_validated',
                          'model_ready': False, 'repo': checkpoint['repo'], 'revision': checkpoint['revision'],
                          'prefix': checkpoint['prefix'], 'files': checkpoint['files']}
        source_entries = [{**item, 'digest_type': 'sha256', 'digest': item['sha256']} for item in source['files']]
        source_manifest = {'schema': 'robocasa-pi05-source-installation.v1', 'status': 'source_verified',
                           'model_ready': False, 'revision': source['revision'],
                           'archive_sha256': source['archive_sha256'], 'content_sha256': source['content_sha256']}
        def copy_model(stage):
            for item in items[:-1]:
                destination = stage / item['path']
                mkdir(destination.parent)
                with regular(cache / item['cache_name']) as incoming, regular(destination, 'xb') as output:
                    while block := incoming.read(BLOCK):
                        tick(deadline)
                        output.write(block)
        report['model_installation'] = install(model_target, checkpoint['files'], model_manifest, copy_model, deadline)
        report['source_installation'] = install(source_target, source_entries, source_manifest,
            lambda stage: extract_source(cache / items[-1]['cache_name'], stage, source, deadline), deadline)
        report['status'] = 'installed_not_validated'
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--project-root', type=Path, default=ROOT,
                        help='Physical project root holding .models/.runtimes/.cache')
    parser.add_argument('--execute', action='store_true')
    parser.add_argument('--offline', action='store_true')
    parser.add_argument('--download-only', action='store_true')
    parser.add_argument('--max-seconds', type=int, default=3600)
    args = parser.parse_args()
    previous_handler = signal.getsignal(signal.SIGALRM)
    def expired(signum, frame):
        raise SetupError('Total time limit reached; resumable cache retained')
    try:
        if not 1 <= args.max_seconds <= 86400:
            raise SetupError('Total time limit must be between 1 and 86400 seconds')
        signal.signal(signal.SIGALRM, expired)
        signal.alarm(args.max_seconds)
        root = canonical(args.project_root)
        report = run(root / '.cache/downloads/robocasa-pi05', root / '.models/robocasa-pi05-native',
                     root / '.runtimes/sources/openpi-robocasa-source', execute=args.execute,
                     offline=args.offline, download_only=args.download_only, max_seconds=args.max_seconds)
        print(json.dumps(report, indent=2))
        return 0
    except (SetupError, OSError, ValueError, tarfile.TarError, http.client.HTTPException) as exc:
        print(json.dumps({'status': 'failed', 'model_ready': False, 'error': str(exc),
                          'cache_retained': True}), file=sys.stderr)
        return 1
    finally:
        signal.alarm(0)
        signal.signal(signal.SIGALRM, previous_handler)


if __name__ == '__main__':
    raise SystemExit(main())
