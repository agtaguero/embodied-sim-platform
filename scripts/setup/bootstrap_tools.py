"""Install the pinned Linux x86-64 toolchain in a fresh checkout using the standard library."""
import argparse
import fcntl
import hashlib
import json
import os
from pathlib import Path
import platform
import shutil
import subprocess
import tempfile
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import Request, urlopen
import zipfile

ROOT = Path(__file__).resolve().parents[2]
UV_URL = ('https://files.pythonhosted.org/packages/0c/31/f774e18ea9282f63fb3a4f83db8b818b860fb10efda1d295e4547e993bf8/'
          'uv-0.12.13-py3-none-manylinux_2_17_x86_64.manylinux2014_x86_64.whl')
UV_SHA = '5312891392eb5b72eaca9b880e85fe3e706a2b11342e59f7a5cf0304d14d5cc5'
NODE_URL = 'https://nodejs.org/dist/v24.13.0/node-v24.13.0-linux-x64.tar.xz'
NODE_SHA = 'e798599612f4bb71333a3397ab0d095fd62214e115aea45aa858a145fc72d67e'


def sha256(path):
    value = hashlib.sha256()
    with path.open('rb') as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b''):
            value.update(block)
    return value.hexdigest()


def download(url, target, checksum, *, offline=False):
    """Publish only verified bytes. Distinct callers can reuse the same download."""
    target.parent.mkdir(parents=True, exist_ok=True)
    lock = os.open(target.parent, os.O_RDONLY)
    try:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if target.exists():
            if sha256(target) == checksum:
                return target
            raise ValueError(f'Existing file differs from the release SHA256: {target}')
        if offline:
            raise ValueError(f'Missing verified download in offline mode: {target}')
        partial = target.with_name('.' + target.name + '.partial')
        offset = partial.stat().st_size if partial.exists() else 0
        if offset and sha256(partial) == checksum:
            partial.replace(target)
            return target
        headers = {'Range': f'bytes={offset}-'} if offset else {}
        try:
            response = urlopen(Request(url, headers=headers), timeout=120)
        except HTTPError as error:
            if not offset or error.code != 416:
                raise
            error.close()
            # A complete partial already matched above. An oversized or corrupt
            # partial cannot be resumed and must be fetched from the beginning.
            response = urlopen(Request(url), timeout=120)
            offset = 0
        with response as source:
            append = bool(offset and source.status == 206)
            if append and not source.headers.get('Content-Range', '').startswith(f'bytes {offset}-'):
                raise ValueError(f'Unexpected resume offset for {target.name}')
            with partial.open('ab' if append else 'wb') as dest:
                shutil.copyfileobj(source, dest, 1024 * 1024)
        if sha256(partial) != checksum:
            partial.unlink()
            raise ValueError(f'SHA256 mismatch for {target.name} from {url}')
        partial.replace(target)
    finally:
        os.close(lock)
    return target


def wheel(package, version, checksum, cache, offline=False):
    # The project digest selects one exact artifact from the publisher's release.
    for existing in cache.glob(f'{package}-{version}-*.whl'):
        if sha256(existing) == checksum:
            return existing
    if offline:
        raise ValueError(f'Offline wheel missing: {package}=={version}')
    with urlopen(f'https://pypi.org/pypi/{package}/{version}/json', timeout=30) as response:
        files = json.load(response)['urls']
    item = next(item for item in files if item['digests']['sha256'] == checksum)
    return download(item['url'], cache / item['filename'], checksum)


def checkout(repository, revision, target, *, submodules=False, sparse=None):
    """Existing checkouts are verified in place; new ones publish at a fixed commit."""
    target.parent.mkdir(parents=True, exist_ok=True)
    if not target.exists():
        with tempfile.TemporaryDirectory(dir=target.parent) as tmp:
            stage = Path(tmp) / 'source'
            def git(*args):
                subprocess.run(['git', '-C', stage, *args], check=True)
            subprocess.run(['git', 'init', '--quiet', stage], check=True)
            git('remote', 'add', 'origin', repository)
            if sparse:
                git('sparse-checkout', 'init', '--cone')
                git('sparse-checkout', 'set', sparse)
            git('fetch', '--depth=1', '--filter=blob:none', 'origin', revision)
            git('checkout', '--quiet', '--detach', revision)
            if submodules:
                git('submodule', 'update', '--init', '--recursive', '--depth=1')
            stage.rename(target)
    head = subprocess.check_output(['git', '-C', target, 'rev-parse', 'HEAD'], text=True).strip()
    if head != revision:
        raise ValueError(f'Existing source has revision {head}, expected {revision}: {target}')
    subprocess.run(['git', '-C', target, 'diff', '--quiet', 'HEAD', '--'], check=True)
    if submodules:
        status = subprocess.check_output(['git', '-C', target, 'submodule', 'status', '--recursive'], text=True)
        if any(not line.startswith(' ') for line in status.splitlines()):
            raise ValueError(f'Incomplete or changed submodules: {target}')


def install(root):
    if platform.system() != 'Linux' or platform.machine() not in {'x86_64', 'amd64'}:
        raise ValueError('The pinned native toolchain requires Linux x86-64')
    tools, cache = root / '.runtimes/tools', root / '.cache/downloads/toolchain'
    tools.mkdir(parents=True, exist_ok=True)
    with (tools / '.bootstrap.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        uv = Path(os.environ.get('UV_BIN', tools / 'bin/uv'))
        node = Path(os.environ.get('SIM_PLATFORM_NODE_BIN_DIR', tools / 'node/bin'))
        if not uv.is_file():
            if 'UV_BIN' in os.environ:
                raise ValueError(f'Explicit UV_BIN does not exist: {uv}')
            archive = download(UV_URL, cache / Path(urlsplit(UV_URL).path).name, UV_SHA)
            uv.parent.mkdir(exist_ok=True)
            with tempfile.TemporaryDirectory(dir=uv.parent) as stage, zipfile.ZipFile(archive) as packed:
                binary = Path(stage) / 'uv'
                member, = (name for name in packed.namelist() if name.endswith('.data/scripts/uv'))
                with packed.open(member) as source, binary.open('xb') as dest:
                    shutil.copyfileobj(source, dest)
                binary.chmod(0o755)
                binary.replace(uv)
        if not (node / 'node').is_file() or not (node / 'npm').is_file():
            if 'SIM_PLATFORM_NODE_BIN_DIR' in os.environ or (tools / 'node').exists():
                raise ValueError(f'Incomplete Node.js installation: {node}')
            archive = download(NODE_URL, cache / Path(urlsplit(NODE_URL).path).name, NODE_SHA)
            with tempfile.TemporaryDirectory(dir=tools) as stage:
                subprocess.run(['tar', '-xJf', archive, '-C', stage], check=True)
                (Path(stage) / 'node-v24.13.0-linux-x64').rename(tools / 'node')
        subprocess.run([uv, '--version'], check=True)
        subprocess.run([node / 'node', '--version'], check=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', type=Path, default=ROOT)
    parser.add_argument('--wheel', nargs=3, metavar=('PACKAGE', 'VERSION', 'SHA256'))
    parser.add_argument('--offline', action='store_true')
    args = parser.parse_args()
    if args.wheel:
        print(wheel(*args.wheel, args.root / '.cache/wheels/bootstrap', offline=args.offline))
    else:
        install(args.root)
