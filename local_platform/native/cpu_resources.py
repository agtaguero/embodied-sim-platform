"""CPU capacity visible to this process, including Linux container quotas."""
import os
import re
from pathlib import Path


def _quota(directory, *, unified):
    try:
        if unified:
            quota, period = (directory / "cpu.max").read_text().split()
            if quota == "max":
                return None
        else:
            quota = (directory / "cpu.cfs_quota_us").read_text().strip()
            period = (directory / "cpu.cfs_period_us").read_text().strip()
            if int(quota) < 0:
                return None
        quota, period = int(quota), int(period)
        if quota <= 0 or period <= 0:
            raise ValueError("CPU cgroup quota must be positive")
        # A fractional CPU still permits one runnable task. More than one CPU
        # is rounded down so thread budgets never round a partial core upward.
        return max(1, quota // period)
    except FileNotFoundError:
        return None


def quota_limits(cgroup_file=Path("/proc/self/cgroup"), mount_file=Path("/proc/self/mountinfo")):
    """Inspect this process's cgroup and ancestors, including remounted roots."""
    try:
        groups = [line.split(":", 2) for line in cgroup_file.read_text().splitlines()]
        mounts = [line.split() for line in mount_file.read_text().splitlines()]
    except FileNotFoundError:
        return []  # Non-Linux systems rely on affinity / OS CPU enumeration.
    limits = []
    for mount in mounts:
        separator = mount.index("-")
        filesystem, options = mount[separator + 1], mount[separator + 3].split(",")
        unified = filesystem == "cgroup2"
        if not unified and not (filesystem == "cgroup" and "cpu" in options):
            continue
        selected = next((path for _, controllers, path in groups
                         if (unified and controllers == "") or
                         (not unified and "cpu" in controllers.split(","))), None)
        if selected is None:
            continue
        # mountinfo escapes spaces and backslashes in mount paths.
        decode = lambda value: value.replace("\\040", " ").replace("\\011", "\t").replace("\\134", "\\")
        root, mountpoint = Path(decode(mount[3])), Path(decode(mount[4]))
        path = Path(selected)
        if path.is_relative_to(root):
            directory = mountpoint / path.relative_to(root)
        elif path == Path("/"):
            # A cgroup namespace reports '/' while mountinfo can expose the
            # host root. Its mountpoint still identifies our allocation.
            directory = mountpoint
        else:
            continue
        while directory.is_relative_to(mountpoint):
            limit = _quota(directory, unified=unified)
            if limit is not None:
                limits.append(limit)
            if directory == mountpoint:
                break
            directory = directory.parent
    return limits


def available_slots():
    """Return a logical CPU budget bounded by affinity and every CPU quota."""
    affinity = len(os.sched_getaffinity(0)) if hasattr(os, "sched_getaffinity") else os.cpu_count()
    if not affinity:
        raise OSError("Cannot determine the process CPU allocation")
    limits = quota_limits()
    return min(affinity, *limits) if limits else affinity


def _positive(value, name):
    if not re.fullmatch(r'[1-9][0-9]*', value):
        raise ValueError(name + ' must be a positive integer')
    return int(value)


def assigned_cpu_threads(environment=None):
    """Worker libraries use the lease budget; standalone CLI uses its allocation."""
    environment = os.environ if environment is None else environment
    values = [environment[name] for name in ('SIM_PLATFORM_CPU_THREADS', 'SIM_PLATFORM_CPU_SLOTS')
              if name in environment]
    if not values:
        return available_slots()
    parsed = [_positive(value, 'Assigned CPU threads') for value in values]
    if len(set(parsed)) != 1:
        raise ValueError('Assigned CPU thread budgets disagree')
    return parsed[0]
