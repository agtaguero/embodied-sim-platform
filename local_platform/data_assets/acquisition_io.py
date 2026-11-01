"""Fixed-source transport boundary and bounded, data-only format inspection."""
from __future__ import annotations
import hashlib
import http.client
import ipaddress
import json
from pathlib import Path, PurePosixPath
import socket
import stat
import tarfile
import urllib.request
from urllib.parse import urlsplit, urljoin
import zipfile

HEADER_LIMIT = 64*1024


class BoundedHTTPResponse(http.client.HTTPResponse):
    """Bound all status/header lines, including repeated interim responses."""
    def begin(self):
        original = self.fp
        class Headers:
            count = 0
            def readline(self, size=-1):
                remaining = HEADER_LIMIT-self.count
                line = original.readline(min(size if size>=0 else remaining+1,remaining+1))
                self.count += len(line)
                if self.count > HEADER_LIMIT:
                    raise ValueError('HTTP response headers exceed cumulative 64 KiB limit')
                return line
            def __getattr__(self, name):
                return getattr(original,name)
        wrapper = Headers()
        self.fp = wrapper
        try:
            super().begin()
        except BaseException:
            original.close(); self.fp = None
            raise
        finally:
            if self.fp is wrapper:
                self.fp = original


def stamp(path):
    path = Path(path)
    if any(p.is_symlink() for p in (path, *path.parents)):
        raise ValueError('Source file path contains a symlink')
    s = path.stat()
    if not stat.S_ISREG(s.st_mode):
        raise ValueError('Source file is not regular')
    return [s.st_dev, s.st_ino, s.st_size, s.st_mtime_ns, s.st_ctime_ns]


def public_addresses(host, port):
    addresses = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    if not addresses or any(not ipaddress.ip_address(item[4][0]).is_global for item in addresses):
        raise ValueError('Official download destination must resolve only to public addresses')
    return addresses


def public_url(url):
    parsed = urlsplit(url)
    if (parsed.scheme != 'https' or not parsed.hostname or parsed.username or parsed.password
            or parsed.fragment or parsed.port not in (None, 443)):
        raise ValueError('Official downloads and redirects require public HTTPS on port 443')
    public_addresses(parsed.hostname, 443)


class PublicHTTPSConnection(http.client.HTTPSConnection):
    response_class = BoundedHTTPResponse

    def connect(self):
        if self._tunnel_host:
            raise ValueError('Download proxy tunnels are not allowed')
        # Connect the exact addresses that were checked, avoiding a second DNS lookup.
        last = None
        for family, socktype, proto, _, address in public_addresses(self.host, self.port):
            sock = socket.socket(family, socktype, proto)
            sock.settimeout(self.timeout)
            try:
                sock.connect(address)
                self.sock = self._context.wrap_socket(sock, server_hostname=self.host)
                return
            except OSError as exc:
                sock.close(); last = exc
        raise last or OSError('No public download address')


class PublicHTTPSHandler(urllib.request.HTTPSHandler):
    def https_open(self, request):
        public_url(request.full_url)
        return self.do_open(PublicHTTPSConnection, request, context=self._context)


class PublicRedirect(urllib.request.HTTPRedirectHandler):
    def __init__(self, budget=None, max_requests=512, validate=public_url):
        self.budget, self.max_requests, self.validate = budget, max_requests, validate

    def request(self, *, redirect=False):
        if self.budget is None:
            return
        if self.budget.state.get('http_requests',0) >= self.max_requests:
            raise ValueError('Persistent HTTP request budget exhausted')
        # Every response (initial and redirected) has a hard header byte bound.
        # Keep its full reservation; no unbounded intermediate body is consumed.
        self.budget.reserve(HEADER_LIMIT)
        self.budget.state['http_requests'] = self.budget.state.get('http_requests',0)+1
        self.budget.save()

    def redirect_request(self, request, fp, code, msg, headers, newurl):
        self.validate(newurl)
        return super().redirect_request(request, fp, code, msg, headers, newurl)

    def http_error_302(self, request, fp, code, msg, headers):
        # The stdlib default reads the entire intermediate response body. Close
        # it immediately; no attacker-controlled body reaches an allocation.
        fp.close()
        location = headers.get('Location')
        if not location:
            raise ValueError('Redirect has no Location')
        newurl = urljoin(request.full_url,location)
        self.validate(newurl)
        hops = getattr(request,'official_redirects',0)+1
        if hops > 10:
            raise ValueError('Official redirect hop limit exceeded')
        self.request(redirect=True)
        redirected = self.redirect_request(request,fp,code,msg,headers,newurl)
        if redirected is None:
            raise ValueError('Unsupported official redirect')
        redirected.official_redirects = hops
        return self.parent.open(redirected,timeout=request.timeout)

    http_error_301 = http_error_303 = http_error_307 = http_error_308 = http_error_302


def open_public(request, timeout, *, budget=None, max_requests=512):
    public_url(request.full_url)
    redirects = PublicRedirect(budget,max_requests)
    redirects.request()
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), PublicHTTPSHandler(), redirects)
    return opener.open(request, timeout=timeout)


def member_name(name):
    value = name.rstrip('/')
    p = PurePosixPath(value)
    if (not value or p.is_absolute() or str(p) != value or '\\' in value
            or any(x in ('', '.', '..') for x in value.split('/')) or any(ord(c) < 32 for c in value)):
        raise ValueError('Unsafe archive member name')
    return value


def scan_hdf5(path, source, max_bytes, metadata=None):
    import h5py
    import numpy as np
    total, objects, seen = 0, 0, set()
    with h5py.File(path, 'r') as data:
        def visit(group, depth=0):
            nonlocal total, objects
            if depth > 32:
                raise ValueError('HDF5 nesting limit exceeded')
            address = h5py.h5o.get_info(group.id).addr
            if address in seen:
                raise ValueError('Repeated/cyclic HDF5 group')
            seen.add(address)
            for name in group:
                objects += 1
                if objects > 100000:
                    raise ValueError('HDF5 object limit exceeded')
                if not isinstance(group.get(name, getlink=True), h5py.HardLink):
                    raise ValueError('HDF5 external/soft links are forbidden')
                item = group[name]
                if isinstance(item, h5py.Group):
                    visit(item, depth + 1)
                else:
                    if item.is_virtual or item.external or item.dtype.hasobject or item.dtype.kind not in 'biuf':
                        raise ValueError('HDF5 external/virtual/object storage is forbidden')
                    size = int(item.size) * item.dtype.itemsize
                    total += size
                    if total > max_bytes:
                        raise ValueError('Decoded HDF5 byte budget exceeded')
                    row_bytes = int(np.prod(item.shape[1:], dtype=object)) * item.dtype.itemsize if item.ndim else size
                    if row_bytes > 8 * 1024**2:
                        raise ValueError('HDF5 row exceeds bounded read buffer')
                    step = max(1, 1024**2 // max(1, row_bytes))
                    if item.ndim:
                        for start in range(0, len(item), step):
                            if not np.isfinite(item[start:start+step]).all():
                                raise ValueError('Nonfinite source array')
                    elif not np.isfinite(item[()]).all():
                        raise ValueError('Nonfinite source scalar')
        visit(data)
        if source['benchmark_id'] == 'maniskill':
            if not metadata or metadata.get('env_info', {}).get('env_id') != source['task_id']:
                raise ValueError('ManiSkill metadata task differs from fixed source')
            episodes = metadata.get('episodes', [])
            keys = ['traj_' + str(x['episode_id']) for x in episodes]
            if not episodes or len(keys) != len(set(keys)) or set(keys) != set(data):
                raise ValueError('ManiSkill metadata/trajectory membership differs')
            for item, name in zip(episodes, keys):
                group = data[name]; actions = group['actions']; steps = item['elapsed_steps']
                if (actions.ndim != 2 or not 0 < steps == len(actions) or
                        item.get('control_mode') != source['control_mode'] or 'env_states' not in group):
                    raise ValueError('ManiSkill action/state alignment differs')
                def align(_, value):
                    if isinstance(value, h5py.Dataset) and (not value.ndim or len(value) != steps+1):
                        raise ValueError('ManiSkill states require T+1 frames')
                group['env_states'].visititems(align)
                for field in ('success','terminated','truncated'):
                    if field in group and group[field].shape != (steps,):
                        raise ValueError('ManiSkill result length differs')
        elif source['benchmark_id'] == 'libero':
            group = data['data']; keys = list(group)
            if not keys:
                raise ValueError('LIBERO source has no episodes')
            for name in keys:
                episode = group[name]; actions, states = episode['actions'], episode['states']
                if (actions.ndim != 2 or actions.shape[1] != 7 or not len(actions) or
                        states.ndim != 2 or len(states) != len(actions)):
                    raise ValueError('LIBERO actions/states are not aligned')
        else:
            raise ValueError('HDF5 trajectory adapter unavailable')
    return {'readability': 'PASSED', 'episodes': len(keys), 'decoded_bytes': total,
            'format_scope': 'ALL_NUMERIC_ARRAYS_AND_ALIGNMENT', 'task_result': 'NOT_CHECKED'}


def inspect_archive(path, source, directory, max_bytes):
    """Never extract arbitrary paths, execute metadata, or load simulation libraries."""
    archive = source['archive']
    if archive == 'hdf5':
        return dict(scan_hdf5(path, source, max_bytes), archive_readability='PASSED')
    count, expanded, seen = 0, 0, set()
    def account(name, size):
        nonlocal count, expanded
        name = member_name(name); count += 1; expanded += size
        if name in seen or count > 100000 or expanded > max_bytes:
            raise ValueError('Archive duplicate/member/expanded-byte budget exceeded')
        seen.add(name)
    if archive == 'tar':
        with tarfile.open(path, 'r:') as packed:
            for item in packed:
                account(item.name, item.size)
                if not (item.isdir() or item.isfile()) or item.issparse():
                    raise ValueError('Archive links/special/sparse files are forbidden')
                if item.isfile():
                    with packed.extractfile(item) as stream:
                        remaining = item.size
                        while remaining:
                            block = stream.read(min(1024**2, remaining))
                            if not block: raise ValueError('Truncated archive member')
                            remaining -= len(block)
        return {'archive_readability':'PASSED', 'readability':'NOT_SUPPORTED', 'episodes':None,
                'expanded_bytes':expanded, 'format_scope':'ARCHIVE_ONLY', 'task_result':'NOT_CHECKED'}
    metadata = None
    selected = {record['member']:(name, record) for name, record in source.get('files', {}).items()}
    with zipfile.ZipFile(path) as packed:
        for item in packed.infolist():
            account(item.filename, item.file_size)
            mode = item.external_attr >> 16
            if (item.flag_bits & 1 or stat.S_ISLNK(mode) or
                    (stat.S_IFMT(mode) not in (0, stat.S_IFREG, stat.S_IFDIR))):
                raise ValueError('Archive encrypted/link/special members are forbidden')
        for item in packed.infolist():
            if item.is_dir(): continue
            chosen = selected.get(item.filename)
            out = None; checksum = hashlib.sha256(); received = 0
            if chosen:
                name, record = chosen
                if name not in ('trajectory.h5','trajectory.json') or item.file_size != record['size_bytes']:
                    raise ValueError('Fixed archive member differs')
                if name.endswith('.json') and item.file_size > 8*1024**2:
                    raise ValueError('Source JSON limit exceeded')
                out = (directory/name).open('xb')
            try:
                with packed.open(item) as stream:
                    while block := stream.read(1024**2):
                        received += len(block)
                        if received > item.file_size: raise ValueError('Archive member exceeds declared size')
                        checksum.update(block)
                        if out: out.write(block)
            finally:
                if out: out.close()
            if chosen and checksum.hexdigest() != record['sha256']:
                raise ValueError('Fixed archive member checksum differs')
        if not selected.keys() <= seen:
            raise ValueError('Fixed archive member missing')
    metadata = json.loads((directory/'trajectory.json').read_text())
    return dict(scan_hdf5(directory/'trajectory.h5', source, max_bytes, metadata),
                archive_readability='PASSED', expanded_bytes=expanded)
