"""Host and cgroup memory limits, and the allocation's scratch filesystem.

These observations bound cooperative reservations. They do not impose a process
memory limit, reserve physical pages, or replace filesystem/Kubernetes quotas.
"""
from dataclasses import dataclass
import os
from pathlib import Path
import re

MIB = 1024**2


@dataclass(frozen=True)
class Capacity:
    total_mib: int
    available_mib: int


def _integer(value, name):
    if re.fullmatch(r'[0-9]+', value) is None:
        raise ValueError(name + ' must be a nonnegative integer')
    return int(value)


def _decode(value):
    return re.sub(r'\\([0-7]{3})', lambda match: chr(int(match[1], 8)), value)


def cgroup_memory(cgroup_file=Path('/proc/self/cgroup'), mount_file=Path('/proc/self/mountinfo')):
    """Return (limit, remaining) bytes for every visible constrained ancestor.

    Missing Linux proc metadata or unreadable/malformed limits fail closed. The
    unified hierarchy root legitimately has no memory.max/current files.
    """
    groups = [line.split(':', 2) for line in cgroup_file.read_text().splitlines()]
    mounts = [line.split() for line in mount_file.read_text().splitlines()]
    if any(len(group) != 3 for group in groups):
        raise ValueError('Invalid process cgroup membership')
    limits = []
    memberships = [group for group in groups if group[1] == '' or 'memory' in group[1].split(',')]
    resolved = set()
    for mount in mounts:
        separator = mount.index('-')
        filesystem, options = mount[separator + 1], mount[separator + 3].split(',')
        unified = filesystem == 'cgroup2'
        if not unified and not (filesystem == 'cgroup' and 'memory' in options):
            continue
        selected = next((path for _, controllers, path in memberships
                         if (unified and controllers == '') or (not unified and 'memory' in controllers.split(','))), None)
        if selected is None:
            continue
        root, mountpoint, path = Path(_decode(mount[3])), Path(_decode(mount[4])), Path(selected)
        if '..' in path.parts or not path.is_absolute():
            raise ValueError('Invalid process cgroup path')
        if path.is_relative_to(root):
            directory = mountpoint / path.relative_to(root)
        elif path == Path('/'):
            directory = mountpoint  # A namespaced hierarchy may expose its host root.
        else:
            continue
        resolved.add(selected)
        while directory.is_relative_to(mountpoint):
            limit_file = directory / ('memory.max' if unified else 'memory.limit_in_bytes')
            usage_file = directory / ('memory.current' if unified else 'memory.usage_in_bytes')
            try:
                raw_limit = limit_file.read_text().strip()
            except FileNotFoundError:
                if not directory.is_dir():
                    raise OSError('Process memory cgroup is missing')
                # cgroup2's real root has neither file; absent lower-level files
                # are safe only when the memory controller is explicitly absent.
                if unified and not usage_file.exists() and ((directory == mountpoint and root == Path('/')) or
                        'memory' not in (directory / 'cgroup.controllers').read_text().split()):
                    if directory == mountpoint:
                        break
                    directory = directory.parent
                    continue
                raise
            usage = _integer(usage_file.read_text().strip(), 'Cgroup memory usage')
            if raw_limit != 'max' or not unified:
                limit = _integer(raw_limit, 'Cgroup memory limit')
                # v1 uses a page-rounded LONG_MAX for unlimited memory.
                if unified or limit < 2**60:
                    limits.append((limit, max(0, limit - usage)))
            if directory == mountpoint:
                break
            directory = directory.parent
    if any(path not in resolved for _, _, path in memberships):
        raise OSError('Cannot locate the process memory cgroup allocation')
    return limits


def memory_capacity(meminfo=Path('/proc/meminfo'), *, cgroup_file=Path('/proc/self/cgroup'),
                    mount_file=Path('/proc/self/mountinfo')):
    values = {}
    for line in meminfo.read_text().splitlines():
        name, _, raw = line.partition(':')
        if name in {'MemTotal', 'MemAvailable'}:
            match = re.fullmatch(r'\s*([0-9]+)\s+kB\s*', raw)
            if match is None:
                raise ValueError('Invalid host memory quantity: ' + name)
            values[name] = int(match[1]) * 1024
    if set(values) != {'MemTotal', 'MemAvailable'} or values['MemTotal'] <= 0:
        raise OSError('Cannot determine host RAM allocation and availability')
    limits = cgroup_memory(cgroup_file, mount_file)
    total = min([values['MemTotal'], *(limit for limit, _ in limits)])
    remaining = min([values['MemAvailable'], total, *(free for _, free in limits)])
    return Capacity(total // MIB, remaining // MIB)


def storage_capacity(directory):
    info = os.statvfs(directory)
    size = info.f_frsize or info.f_bsize
    if size <= 0 or info.f_blocks < 0 or info.f_bavail < 0:
        raise OSError('Cannot determine scratch filesystem allocation')
    return Capacity(info.f_blocks * size // MIB, info.f_bavail * size // MIB)
