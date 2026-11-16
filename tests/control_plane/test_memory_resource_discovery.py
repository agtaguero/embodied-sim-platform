"""Container-aware physical capacity observations do not create reservations."""
import pytest

from local_platform.execution_capacity import memory


def fixture(tmp_path, *, unified=True, group='/pod/task', root='/'):
    mount = tmp_path / 'mount'
    mount.mkdir()
    groups = tmp_path / 'cgroup'
    groups.write_text(f'0::{group}\n' if unified else f'4:memory:{group}\n')
    mounts = tmp_path / 'mountinfo'
    mounts.write_text(f'1 0 0:1 {root} {mount} rw - ' + ('cgroup2 cgroup rw\n' if unified else 'cgroup cgroup rw,memory\n'))
    meminfo = tmp_path / 'meminfo'
    meminfo.write_text('MemTotal: 16384 kB\nMemAvailable: 12288 kB\n')
    return mount, groups, mounts, meminfo


def set_memory(path, maximum, current, *, unified=True):
    path.mkdir(parents=True, exist_ok=True)
    (path / ('memory.max' if unified else 'memory.limit_in_bytes')).write_text(str(maximum))
    (path / ('memory.current' if unified else 'memory.usage_in_bytes')).write_text(str(current))


def test_cgroup_v2_constrains_total_and_available_at_each_ancestor(tmp_path):
    mount, groups, mounts, meminfo = fixture(tmp_path)
    set_memory(mount / 'pod/task', 10 * memory.MIB, 2 * memory.MIB)
    set_memory(mount / 'pod', 9 * memory.MIB, 6 * memory.MIB)
    actual = memory.memory_capacity(meminfo, cgroup_file=groups, mount_file=mounts)
    assert actual == memory.Capacity(9, 3)


def test_cgroup_v1_remounted_root_and_unlimited_sentinel(tmp_path):
    mount, groups, mounts, meminfo = fixture(tmp_path, unified=False, group='/host/task', root='/host')
    set_memory(mount, 2**63 - 4096, 0, unified=False)
    set_memory(mount / 'task', 5 * memory.MIB, memory.MIB, unified=False)
    assert memory.memory_capacity(meminfo, cgroup_file=groups, mount_file=mounts) == memory.Capacity(5, 4)


def test_namespaced_root_remains_bounded(tmp_path):
    mount, groups, mounts, meminfo = fixture(tmp_path, group='/', root='/host/pod')
    set_memory(mount, 8 * memory.MIB, 9 * memory.MIB)
    assert memory.memory_capacity(meminfo, cgroup_file=groups, mount_file=mounts) == memory.Capacity(8, 0)


@pytest.mark.parametrize('maximum,current', [('garbage', '0'), ('-1', '0'), ('100', 'no'), ('max', '-1')])
def test_malformed_memory_limits_fail_closed(tmp_path, maximum, current):
    mount, groups, mounts, _ = fixture(tmp_path, group='/')
    set_memory(mount, maximum, current)
    with pytest.raises(ValueError):
        memory.cgroup_memory(groups, mounts)


def test_missing_constrained_mount_limit_fails_closed(tmp_path):
    mount, groups, mounts, _ = fixture(tmp_path, group='/', root='/host/pod')
    with pytest.raises(OSError):
        memory.cgroup_memory(groups, mounts)


def test_missing_process_cgroup_fails_closed(tmp_path):
    _, groups, mounts, _ = fixture(tmp_path)
    with pytest.raises(OSError):
        memory.cgroup_memory(groups, mounts)


def test_unresolvable_cgroup_membership_fails_closed(tmp_path):
    _, groups, mounts, _ = fixture(tmp_path, root='/some-other-allocation')
    with pytest.raises(OSError, match='locate'):
        memory.cgroup_memory(groups, mounts)


def test_missing_host_availability_is_not_guessed_from_memfree(tmp_path):
    _, groups, mounts, meminfo = fixture(tmp_path)
    meminfo.write_text('MemTotal: 16384 kB\nMemFree: 8192 kB\n')
    with pytest.raises(OSError):
        memory.memory_capacity(meminfo, cgroup_file=groups, mount_file=mounts)
