"""A local slot budget, durable run leases, and one control-plane owner.

The file lock and durable supervisor receipts authorize recovery; elapsed time
is never evidence that an old worker stopped. Children inherit its open
description; new supervisors also attest all descendants exited, including
helpers that closed inherited descriptors or created new sessions. This is a local
CPU/RAM/whole-GPU/scratch budget, not a multi-host scheduler. Memory and
storage reservations are cooperative accounting, not enforced process limits.
"""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timezone
import fcntl
import math
import subprocess
import json
import os
from pathlib import Path
import re
import sqlite3
import threading
import time
import uuid

from .admission_gate import AdmissionGate
from .memory import memory_capacity, storage_capacity
from .resources import Resources, ResourceRequest, digest, quantity
from local_platform.native.cpu_resources import available_slots
from local_platform.native.cleanup_obligations import HEADER, assert_cleanup_complete, guard_path, seal_supervision


MODES = frozenset({"exclusive", "cpu_shared", "gpu"})
# "execution": native evaluation, generation, model qualification and capture.
# "service": data/resource workers. Each has its own default per-task CPU budget.
WORKLOADS = frozenset({"service", "execution"})
OUTCOMES = frozenset({"completed", "cancelled", "failed", "interrupted"})
_SCOPE = re.compile(r"[a-z][a-z0-9_.:-]{0,63}\Z")
_RUN = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}\Z")


class CapacityOwnershipError(RuntimeError):
    """This instance no longer owns the local control plane."""


class LeaseLostError(CapacityOwnershipError):
    """A run's fencing token no longer identifies its active lease."""


class CapacityConflict(RuntimeError):
    """The requested run or configuration conflicts with active work."""


class CapacityUnavailable(RuntimeError):
    """A task cannot fit the configured CPU/GPU resource pool."""


class InheritedLeaseBusy(CapacityConflict):
    """A verified lease file is still locked by an inherited descriptor."""


def _now():
    return datetime.now(timezone.utc).isoformat()


def _validate_slots(value):
    if type(value) is not int or not 1 <= value <= 2**63 - 1:
        raise ValueError("Local CPU slot capacity must be a positive SQLite integer")


def _validate_gpu_memory(value):
    if type(value) is not int or not 0 <= value <= 2**63 - 1:
        raise ValueError("GPU free memory threshold must be a nonnegative SQLite integer")


def _validate_request(scope, run_id, mode):
    if not isinstance(scope, str) or not _SCOPE.fullmatch(scope):
        raise ValueError("Execution scope must be a lowercase identifier of at most 64 characters")
    if not isinstance(run_id, str) or not _RUN.fullmatch(run_id):
        raise ValueError("Execution run_id must be an identifier of at most 128 characters")
    if not isinstance(mode, str) or mode not in MODES:
        raise ValueError("Execution mode must be exclusive, cpu_shared or gpu")


def _cancelled(cancel):
    return bool(cancel() if callable(cancel) else cancel.is_set()) if cancel is not None else False


@dataclass(frozen=True)
class ExecutionLease:
    """One fenced attempt. Release only after all child processes are reaped."""

    id: str
    fencing_token: int
    owner: str
    scope: str
    run_id: str
    mode: str
    _capacity: "ExecutionCapacity" = field(repr=False, compare=False)

    gpu_uuid: str | None = None
    cpu_slots: int = 1
    memory_mib: int = 0
    gpu_memory_mib: int = 0
    ephemeral_storage_mib: int = 0
    profile_id: str | None = None
    profile_sha256: str | None = None
    gpu_memory_policy: str = 'minimum'

    @property
    def resources(self):
        return Resources(self.cpu_slots, self.memory_mib, self.gpu_memory_mib, self.ephemeral_storage_mib)

    def child_environment(self, environment=None):
        from .gpu import child_environment
        self.assert_current()
        env = child_environment(self.gpu_uuid, environment, cpu_slots=self.cpu_slots)
        env.update(SIM_PLATFORM_MEMORY_MIB=str(self.memory_mib),
                   SIM_PLATFORM_GPU_MEMORY_MIB=str(self.gpu_memory_mib),
                   SIM_PLATFORM_EPHEMERAL_STORAGE_MIB=str(self.ephemeral_storage_mib),
                   SIM_PLATFORM_RESOURCE_PROFILE=self.profile_id or '',
                   SIM_PLATFORM_RESOURCE_PROFILE_SHA256=self.profile_sha256 or '')
        return env

    @property
    def pass_fds(self):
        return self._capacity._lease_pass_fds(self)

    def assert_current(self):
        self._capacity._assert_lease(self)
        return self

    def release(self, outcome="completed"):
        return self._capacity._release(self, outcome)

    def __enter__(self):
        return self.assert_current()

    def __exit__(self, exc_type, exc, traceback):
        self.release("failed" if exc_type else "completed")


class ExecutionCapacity:
    """Persistent resource reservations for one canonical data root.

    ``start`` must precede application recovery. A second control plane using
    this root fails closed. ``close`` follows child termination and supervisor
    joins. An inherited owner descriptor deliberately survives an early close.

    ``claim`` requires an explicit scope/run identity and returns None on
    timeout/cancellation. Its lease may be checked/released by another
    supervisor thread; capacity state is observed through ``snapshot``.
    """

    def __init__(self, directory, *, cpu_slots="auto", gpu_min_free_memory_mib=2048, cluster_execution=None):
        if cpu_slots != "auto":
            _validate_slots(cpu_slots)
        _validate_gpu_memory(gpu_min_free_memory_mib)
        # The Kubernetes backend, when configured, coordinates remote leases.
        self.cluster_execution = cluster_execution
        self.directory = Path(directory).resolve()
        self.database_path = self.directory / "execution-capacity.sqlite3"
        self.owner_lock_path = self.directory / "execution-capacity.owner.lock"
        self._lease_directory = self.directory / "execution-capacity-leases"
        self._initial_cpu_slots = cpu_slots
        self._initial_gpu_min_free_memory_mib = gpu_min_free_memory_mib
        self._admission_gate = AdmissionGate()
        self._condition = threading.Condition(threading.RLock())
        self._db = None
        self._owner_fd = None
        self._owner_stat = None
        self._owner = None
        self._pid = None
        self._started = False
        self._closed = False
        self._accepting = False
        self._lease_fds = {}
        self._lease_inodes = {}
        self._gpu_available = []
        self._gpu_checked_at = 0.0
        self._gpu_discovery_error = None
        self._automatic_memory_mib = None
        self._automatic_storage_mib = None
        # Serializes driver queries, which always run outside ``_condition``.
        self._gpu_refresh = threading.Lock()

    @contextmanager
    def _transaction(self):
        self._db.execute("BEGIN IMMEDIATE")
        try:
            yield
            self._db.execute("COMMIT")
        except BaseException:
            self._db.execute("ROLLBACK")
            raise

    def start(self):
        with self._condition:
            if self._started:
                self._assert_owner()
                return self
            if self._closed:
                raise CapacityOwnershipError("A closed capacity owner cannot be restarted; create a new instance")
            self.directory.mkdir(parents=True, exist_ok=True)
            self._automatic_memory_mib = memory_capacity().available_mib
            self._automatic_storage_mib = storage_capacity(self.directory).available_mib
            descriptor = os.open(self.owner_lock_path, os.O_RDWR | os.O_CREAT | os.O_CLOEXEC, 0o600)
            try:
                fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as exc:
                os.close(descriptor)
                raise CapacityOwnershipError("Another control plane or inherited worker still owns this data root") from exc
            try:
                db = sqlite3.connect(self.database_path, timeout=10, isolation_level=None,
                                     check_same_thread=False)
                db.row_factory = sqlite3.Row
                self._db = db
                db.execute("PRAGMA journal_mode=WAL")
                db.execute("PRAGMA foreign_keys=ON")
                db.executescript("""
                    CREATE TABLE IF NOT EXISTS capacity_config(
                        singleton INTEGER PRIMARY KEY CHECK(singleton=1),
                        cpu_slots INTEGER NOT NULL CHECK(typeof(cpu_slots)='integer' AND cpu_slots>0),
                        version INTEGER NOT NULL,
                        gpu_min_free_memory_mib INTEGER NOT NULL
                            CHECK(typeof(gpu_min_free_memory_mib)='integer' AND gpu_min_free_memory_mib>=0));
                    CREATE TABLE IF NOT EXISTS capacity_owners(
                        owner TEXT PRIMARY KEY, pid INTEGER NOT NULL,
                        created_at TEXT NOT NULL, finished_at TEXT, state TEXT NOT NULL);
                    CREATE UNIQUE INDEX IF NOT EXISTS capacity_one_owner
                        ON capacity_owners(state) WHERE state='active';
                    CREATE TABLE IF NOT EXISTS capacity_leases(
                        fencing_token INTEGER PRIMARY KEY AUTOINCREMENT,
                        id TEXT NOT NULL UNIQUE, owner TEXT NOT NULL REFERENCES capacity_owners(owner),
                        scope TEXT NOT NULL, run_id TEXT NOT NULL,
                        mode TEXT NOT NULL CHECK(mode IN ('exclusive','cpu_shared','gpu')),
                        state TEXT NOT NULL, created_at TEXT NOT NULL, finished_at TEXT, gpu_uuid TEXT);
                    CREATE UNIQUE INDEX IF NOT EXISTS capacity_one_run
                        ON capacity_leases(scope,run_id) WHERE state='active';
                    CREATE UNIQUE INDEX IF NOT EXISTS capacity_one_live_run
                        ON capacity_leases(scope,run_id) WHERE state IN ('active','releasing');
                    CREATE TABLE IF NOT EXISTS capacity_waiters(
                        position INTEGER PRIMARY KEY AUTOINCREMENT,
                        id TEXT NOT NULL UNIQUE, owner TEXT NOT NULL REFERENCES capacity_owners(owner),
                        scope TEXT NOT NULL, run_id TEXT NOT NULL,
                        mode TEXT NOT NULL CHECK(mode IN ('exclusive','cpu_shared','gpu')),
                        created_at TEXT NOT NULL, UNIQUE(scope,run_id));
                """)
                db.execute("CREATE TABLE IF NOT EXISTS capacity_gpu_config(singleton INTEGER PRIMARY KEY CHECK(singleton=1), devices TEXT NOT NULL)")
                self._lease_directory.mkdir(mode=0o700, exist_ok=True)
                if self._lease_directory.is_symlink():
                    raise CapacityOwnershipError("Execution lease directory cannot be a symlink")
                owner, stamp = uuid.uuid4().hex, _now()
                # Check individual inherited gates as well as the owner gate.
                # This also fails closed if a caller passed only a lease FD.
                with self._recoverable_lease_gates() as recovered:
                    with self._transaction():
                        self._migrate_gpu_schema()
                        self._migrate_capacity_config()
                        existing = db.execute("SELECT 1 FROM capacity_config WHERE singleton=1").fetchone()
                        db.execute("INSERT OR IGNORE INTO capacity_gpu_config VALUES(1,'[]')")
                        initial_cpu = available_slots() if self._initial_cpu_slots == "auto" else self._initial_cpu_slots
                        db.execute("INSERT OR IGNORE INTO capacity_config VALUES(1,?,1,?)",
                                   (initial_cpu, self._initial_gpu_min_free_memory_mib))
                        self._migrate_resource_schema(existing=bool(existing))
                        db.execute("UPDATE capacity_leases SET state='interrupted',finished_at=? WHERE state IN ('active','releasing')", (stamp,))
                        db.execute('UPDATE capacity_leases SET cleanup_verified=1 WHERE supervision_version=1')
                        db.execute("DELETE FROM capacity_waiters")
                        db.execute("UPDATE capacity_owners SET state='interrupted',finished_at=? WHERE state='active'", (stamp,))
                        db.execute("INSERT INTO capacity_owners VALUES(?,?,?,NULL,'active')", (owner, os.getpid(), stamp))
                    for path, _ in recovered:
                        path.unlink()
                        guard_path(path).unlink(missing_ok=True)
                self._owner_fd, self._owner = descriptor, owner
                self._owner_stat = os.fstat(descriptor)
                self._pid, self._started, self._accepting = os.getpid(), True, True
            except BaseException:
                if self._db is not None:
                    self._db.close()
                    self._db = None
                os.close(descriptor)
                raise
            return self

    def _migrate_gpu_schema(self):
        # Called inside a transaction after both owner and inherited worker locks
        # are acquired. Preserve history, indices and fencing tokens atomically.
        for table in ("capacity_leases", "capacity_waiters"):
            sql = self._db.execute("SELECT sql FROM sqlite_master WHERE name=?", (table,)).fetchone()[0]
            if "'gpu'" in sql:
                continue
            columns = [row[1] for row in self._db.execute(f"PRAGMA table_info({table})")]
            new_sql = sql.replace(table, table + "_gpu_migration", 1).replace("'exclusive','cpu_shared'", "'exclusive','cpu_shared','gpu'")
            if table == "capacity_leases":
                new_sql = new_sql.rstrip().removesuffix(")") + ", gpu_uuid TEXT)"
            self._db.execute(new_sql)
            names = ','.join(columns)
            self._db.execute(f"INSERT INTO {table}_gpu_migration({names}) SELECT {names} FROM {table}")
            self._db.execute(f"DROP TABLE {table}")
            self._db.execute(f"ALTER TABLE {table}_gpu_migration RENAME TO {table}")
        self._db.execute("CREATE UNIQUE INDEX IF NOT EXISTS capacity_one_run ON capacity_leases(scope,run_id) WHERE state='active'")
        self._db.execute("CREATE UNIQUE INDEX IF NOT EXISTS capacity_one_live_run ON capacity_leases(scope,run_id) WHERE state IN ('active','releasing')")
        columns = {row[1] for row in self._db.execute('PRAGMA table_info(capacity_leases)')}
        for name in ('supervision_version', 'cleanup_verified'):
            if name not in columns:
                self._db.execute(f'ALTER TABLE capacity_leases ADD COLUMN {name} INTEGER NOT NULL DEFAULT 0')

    def _migrate_capacity_config(self):
        # The old 1/2 CHECK cannot be removed with ALTER COLUMN. Rebuild this
        # standalone singleton inside the ownership-gated startup transaction.
        columns = {row[1] for row in self._db.execute("PRAGMA table_info(capacity_config)")}
        if "gpu_min_free_memory_mib" in columns:
            return
        self._db.execute("""CREATE TABLE capacity_config_next(
            singleton INTEGER PRIMARY KEY CHECK(singleton=1),
            cpu_slots INTEGER NOT NULL CHECK(typeof(cpu_slots)='integer' AND cpu_slots>0),
            version INTEGER NOT NULL,
            gpu_min_free_memory_mib INTEGER NOT NULL
                CHECK(typeof(gpu_min_free_memory_mib)='integer' AND gpu_min_free_memory_mib>=0))""")
        self._db.execute("INSERT INTO capacity_config_next SELECT singleton,cpu_slots,version,2048 FROM capacity_config")
        self._db.execute("DROP TABLE capacity_config")
        self._db.execute("ALTER TABLE capacity_config_next RENAME TO capacity_config")

    def _migrate_resource_schema(self, *, existing):
        self._db.execute("""CREATE TABLE IF NOT EXISTS capacity_resource_config(
            singleton INTEGER PRIMARY KEY CHECK(singleton=1),
            cpu_policy TEXT NOT NULL CHECK(cpu_policy IN ('auto','manual')),
            gpu_policy TEXT NOT NULL CHECK(gpu_policy IN ('auto','manual')),
            task_cpu_slots INTEGER NOT NULL CHECK(typeof(task_cpu_slots)='integer' AND task_cpu_slots>0),
            execution_cpu_slots INTEGER CHECK(execution_cpu_slots IS NULL OR
                (typeof(execution_cpu_slots)='integer' AND execution_cpu_slots>0)))""")
        columns = {row[1] for row in self._db.execute("PRAGMA table_info(capacity_resource_config)")}
        if "execution_cpu_slots" not in columns:
            # NULL is the automatic native-execution budget.
            self._db.execute("""ALTER TABLE capacity_resource_config ADD COLUMN execution_cpu_slots INTEGER
                CHECK(execution_cpu_slots IS NULL OR (typeof(execution_cpu_slots)='integer' AND execution_cpu_slots>0))""")
        cpu_policy = "manual" if existing or self._initial_cpu_slots != "auto" else "auto"
        self._db.execute("INSERT OR IGNORE INTO capacity_resource_config(singleton,cpu_policy,gpu_policy,task_cpu_slots) "
                         "VALUES(1,?,?,1)", (cpu_policy, "manual" if existing else "auto"))
        for table in ("capacity_leases", "capacity_waiters"):
            columns = {row[1] for row in self._db.execute(f"PRAGMA table_info({table})")}
            if "cpu_slots" not in columns:
                self._db.execute(f"ALTER TABLE {table} ADD COLUMN cpu_slots INTEGER NOT NULL DEFAULT 1 CHECK(cpu_slots>0)")
            # Legacy history has no trustworthy memory quantities. NULL means
            # unrecorded, never zero; ownership-gated startup retires old attempts.
            for name in ('memory_mib', 'gpu_memory_mib', 'ephemeral_storage_mib'):
                if name not in columns:
                    self._db.execute(f"ALTER TABLE {table} ADD COLUMN {name} INTEGER CHECK({name} IS NULL OR "
                                     f"(typeof({name})='integer' AND {name}>=0))")
            for name in ('profile_id', 'profile_sha256', 'gpu_memory_policy'):
                if name not in columns:
                    self._db.execute(f"ALTER TABLE {table} ADD COLUMN {name} TEXT")
        self._db.execute("""CREATE TABLE IF NOT EXISTS capacity_memory_config(
            singleton INTEGER PRIMARY KEY CHECK(singleton=1),
            memory_mib INTEGER CHECK(memory_mib IS NULL OR (typeof(memory_mib)='integer' AND memory_mib>0)),
            ephemeral_storage_mib INTEGER CHECK(ephemeral_storage_mib IS NULL OR
                (typeof(ephemeral_storage_mib)='integer' AND ephemeral_storage_mib>0)),
            task_memory_mib INTEGER CHECK(task_memory_mib IS NULL OR (typeof(task_memory_mib)='integer' AND task_memory_mib>0)),
            task_ephemeral_storage_mib INTEGER CHECK(task_ephemeral_storage_mib IS NULL OR
                (typeof(task_ephemeral_storage_mib)='integer' AND task_ephemeral_storage_mib>0)),
            task_gpu_memory_mib INTEGER CHECK(task_gpu_memory_mib IS NULL OR
                (typeof(task_gpu_memory_mib)='integer' AND task_gpu_memory_mib>0)))""")
        self._db.execute("INSERT OR IGNORE INTO capacity_memory_config(singleton) VALUES(1)")

    def _memory_config(self):
        return self._db.execute("SELECT * FROM capacity_memory_config WHERE singleton=1").fetchone()

    def _memory_pool(self):
        config = self._memory_config()
        ram, storage = memory_capacity(), storage_capacity(self.directory)
        return {'memory_mib': min(config['memory_mib'] or self._automatic_memory_mib, ram.total_mib),
                'memory_free_mib': ram.available_mib,
                'ephemeral_storage_mib': min(config['ephemeral_storage_mib'] or self._automatic_storage_mib,
                                             storage.total_mib),
                'ephemeral_storage_free_mib': storage.available_mib}

    def _automatic_request(self, mode, cpu_slots, pool_cpu, pool, minimum_gpu_memory_mib):
        config = self._memory_config()
        # This is an allocation policy, not a measured peak or model minimum.
        # Use current headroom for automatic waiters; granted leases and
        # explicit resource profiles never shrink after external pressure.
        memory = config['task_memory_mib'] or max(1, min(pool['memory_mib'], pool['memory_free_mib']) * cpu_slots // pool_cpu)
        storage = config['task_ephemeral_storage_mib'] or max(1, min(pool['ephemeral_storage_mib'],
                    pool['ephemeral_storage_free_mib']) * cpu_slots // pool_cpu)
        gpu_memory = max(config['task_gpu_memory_mib'] or 1, minimum_gpu_memory_mib) if mode == 'gpu' else 0
        policy = 'whole_device' if mode == 'gpu' and config['task_gpu_memory_mib'] is None else 'minimum'
        resources = Resources(cpu_slots, memory, gpu_memory, storage)
        identity = {'policy': 'automatic-cpu-share.v1', 'resources': resources.to_dict(), 'gpu_memory_policy': policy}
        return ResourceRequest(resources, identity['policy'], digest(identity), policy)

    def _resource_config(self):
        return self._db.execute("SELECT * FROM capacity_resource_config WHERE singleton=1").fetchone()

    def _workload_cpu_slots(self, workload, pool=None):
        resource = self._resource_config()
        if workload == "service":
            return resource["task_cpu_slots"]
        configured = resource["execution_cpu_slots"]
        if configured is not None:
            return configured
        # Divide the pool among its configured GPU workers. CPU-only deployments
        # keep one slot per execution so native CPU tasks can run concurrently.
        # No hardware shape or fixed native thread count is a business limit.
        slots = self._cpu_slots() if pool is None else pool
        devices = len(self._gpu_devices())
        return max(1, slots // devices) if devices else 1

    def _cpu_slots(self):
        configured = self._db.execute("SELECT cpu_slots FROM capacity_config WHERE singleton=1").fetchone()[0]
        detected = available_slots()
        return detected if self._resource_config()["cpu_policy"] == "auto" else min(configured, detected)

    def _refresh_gpu(self, *, admission=False):
        """Query the driver without the capacity lock or an open transaction.

        GPU admission always needs current availability; status reads query only
        when the automatic policy derives the pool from discovery. A slow or hung
        query must not stall unrelated claims and releases: one caller queries at
        a time, and while a snapshot exists the others keep using it instead of
        waiting. Never call this while holding ``_condition``.
        """
        from .gpu import discover
        with self._condition:
            if self._db is None or not (admission or self._resource_config()["gpu_policy"] == "auto"):
                return
        if not self._gpu_refresh.acquire(blocking=not self._gpu_checked_at):
            return
        try:
            if self._gpu_checked_at and time.monotonic() - self._gpu_checked_at <= 1:
                return
            try:
                devices, error = discover(), None
            except (OSError, ValueError, subprocess.SubprocessError) as exc:
                devices, error = [], str(exc)
            with self._condition:
                # A device query never expands container visibility. Existing leases
                # remain reserved when a GPU is unhealthy or temporarily missing.
                self._gpu_available, self._gpu_discovery_error = devices, error
                self._gpu_checked_at = time.monotonic()
                self._condition.notify_all()
        finally:
            self._gpu_refresh.release()

    def _discover_gpu(self):
        """The last ``_refresh_gpu`` snapshot; locked paths never query the driver."""
        return self._gpu_available

    def _gpu_devices(self):
        if self._resource_config()["gpu_policy"] == "auto":
            return [{key: value for key, value in row.items() if key != "memory_free_mib"}
                    for row in self._discover_gpu()]
        return json.loads(self._db.execute("SELECT devices FROM capacity_gpu_config WHERE singleton=1").fetchone()[0])

    def _available_gpu(self, active, minimum):
        configured = self._gpu_devices()
        busy = {row['gpu_uuid'] for row in active}
        threshold = self._db.execute("SELECT gpu_min_free_memory_mib FROM capacity_config WHERE singleton=1").fetchone()[0]
        # The live driver observation screens external pressure only. The UUID
        # plus persisted memory budget are the actual cooperative reservation.
        available = {row['uuid']: row for row in self._discover_gpu()
                     if row.get('memory_total_mib', 0) >= minimum and row.get('memory_free_mib', 0) >= max(threshold, minimum)}
        return next((available[row['uuid']] for row in configured
                     if row['uuid'] not in busy and row['uuid'] in available), None)

    def _next_eligible(self, active, slots, pool):
        """Oldest satisfiable multidimensional waiter; exclusive is a barrier."""
        used = {key: sum(row[key] for row in active) for key in
                ('cpu_slots', 'memory_mib', 'ephemeral_storage_mib')}
        if any(row['mode'] == 'exclusive' for row in active):
            return None, None
        for waiter in self._db.execute('SELECT * FROM capacity_waiters ORDER BY position'):
            fits = (used['cpu_slots'] + waiter['cpu_slots'] <= slots and
                    used['memory_mib'] + waiter['memory_mib'] <= pool['memory_mib'] and
                    used['ephemeral_storage_mib'] + waiter['ephemeral_storage_mib'] <= pool['ephemeral_storage_mib'] and
                    waiter['memory_mib'] <= pool['memory_free_mib'] and
                    waiter['ephemeral_storage_mib'] <= pool['ephemeral_storage_free_mib'])
            if waiter['mode'] == 'exclusive':
                return (waiter['id'], None) if not active and fits else (None, None)
            if not fits:
                continue
            if waiter['mode'] == 'gpu':
                device = self._available_gpu(active, waiter['gpu_memory_mib'])
                if device is None:
                    continue
                return waiter['id'], device
            return waiter['id'], None
        return None, None

    @contextmanager
    def _recoverable_lease_gates(self):
        acquired = []
        try:
            columns = {row[1] for row in self._db.execute('PRAGMA table_info(capacity_leases)')}
            current = ({row['id']: row['cleanup_verified'] for row in self._db.execute(
                'SELECT id,cleanup_verified FROM capacity_leases WHERE supervision_version=1')}
                if {'supervision_version', 'cleanup_verified'} <= columns else {})
            for identifier, verified in current.items():
                if not verified and not (self._lease_directory / (identifier + '.lock')).exists():
                    raise CapacityOwnershipError('Previous execution supervision journal is missing; ownership remains blocked')
            for path in sorted(self._lease_directory.glob("*.lock")):
                if not re.fullmatch(r"[a-f0-9]{32}\.lock", path.name):
                    raise CapacityOwnershipError("Unrecognized execution lease lock file")
                descriptor = os.open(path, os.O_RDWR | os.O_CLOEXEC | os.O_NOFOLLOW)
                try:
                    fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BaseException as exc:
                    os.close(descriptor)
                    if isinstance(exc, BlockingIOError):
                        raise CapacityOwnershipError("An inherited worker still owns a previous execution lease") from exc
                    raise
                acquired.append((path, descriptor))
                try:
                    if not current.get(path.stem, False):
                        assert_cleanup_complete(path, required=path.stem in current)
                except (OSError, ValueError, RuntimeError) as exc:
                    raise CapacityOwnershipError('Previous execution cleanup is unconfirmed; resource ownership remains blocked') from exc
            yield acquired
        finally:
            for _, descriptor in acquired:
                os.close(descriptor)

    def _assert_owner(self):
        if not self._started or self._db is None or self._pid != os.getpid() or self._owner_fd is None:
            raise CapacityOwnershipError("This control plane does not own execution capacity")
        try:
            actual = os.fstat(self._owner_fd)
        except OSError as exc:
            raise CapacityOwnershipError("The execution owner descriptor is no longer open") from exc
        if (actual.st_dev, actual.st_ino) != (self._owner_stat.st_dev, self._owner_stat.st_ino):
            raise CapacityOwnershipError("The execution owner descriptor was replaced")
        row = self._db.execute("SELECT state FROM capacity_owners WHERE owner=?", (self._owner,)).fetchone()
        if row is None or row["state"] != "active":
            raise CapacityOwnershipError("The durable execution owner is no longer current")

    @property
    def owner_pass_fds(self):
        with self._condition:
            self._assert_owner()
            return (self._owner_fd,)

    def assert_owner(self):
        """Fence control-plane recovery or metadata writes without a run lease."""
        with self._condition:
            self._assert_owner()
        return self

    def begin_shutdown(self):
        """Stop admission while retaining ownership for publication and cleanup.

        Existing leases remain current. The application may call ``close`` only
        after its worker and supervisor threads have actually finished; a failed
        shutdown must leave this owner and its descriptors alive.
        """
        with self._condition:
            self._assert_owner()
            self._accepting = False
            try:
                with self._transaction():
                    self._db.execute("DELETE FROM capacity_waiters WHERE owner=?", (self._owner,))
            finally:
                self._condition.notify_all()
        return self.snapshot()

    stop_accepting = begin_shutdown

    def _lease_pass_fds(self, lease):
        with self._condition:
            self._assert_lease(lease)
            descriptor = self._lease_fds.get(lease.id)
            if descriptor is None:
                raise LeaseLostError("Execution lease no longer owns its worker descriptor")
            return (self._owner_fd, descriptor)

    def claim(self, scope, run_id, mode="exclusive", timeout=None, *, cancel=None, cpu_slots=None, workload="service",
              request=None, minimum_gpu_memory_mib=0):
        """Atomically reserve CPU, RAM, scratch and any whole GPU for one attempt.

        Trusted server code may supply a frozen resource profile. Otherwise CPU
        share determines automatic RAM/scratch budgets; that policy is not an
        assertion about a workload's measured consumption. Known model minima
        are enforced independently of administrator-adjustable default budgets.
        """
        _validate_request(scope, run_id, mode)
        quantity(minimum_gpu_memory_mib, 'Minimum GPU memory', zero=True)
        if request is not None and not isinstance(request, ResourceRequest):
            raise ValueError('Explicit resources require a trusted ResourceRequest, not client JSON')
        if request is not None and cpu_slots is not None and cpu_slots != request.resources.cpu_slots:
            raise ValueError('Explicit CPU request disagrees with its resource profile')
        if workload not in WORKLOADS:
            raise ValueError("Execution workload must be service or execution")
        if timeout is not None and (isinstance(timeout, bool) or not isinstance(timeout, (float, int))
                                    or not math.isfinite(timeout) or timeout < 0):
            raise ValueError("Claim timeout must be a finite nonnegative number or None")
        deadline = None if timeout is None else time.monotonic() + timeout
        request_id = uuid.uuid4().hex
        # Caller callbacks may take application locks. Never invoke them while
        # holding the capacity lock: publication takes those locks before fencing.
        cancelled = _cancelled(cancel)
        if mode == "gpu":
            self._refresh_gpu(admission=True)  # CPU claims use the snapshot GPU waiters keep fresh.
        with self._condition:
            self._assert_owner()
            if not self._accepting or cancelled:
                return None
            requested_cpu = (request.resources.cpu_slots if request is not None else
                             self._workload_cpu_slots(workload) if cpu_slots is None else cpu_slots)
            _validate_slots(requested_cpu)
            pool_cpu, initial_pool = self._cpu_slots(), self._memory_pool()
            if requested_cpu > pool_cpu:
                raise CapacityUnavailable("Task CPU request exceeds the process resource pool")
            if mode == "gpu" and not self._gpu_devices():
                raise CapacityUnavailable("GPU task requires an available GPU pool; no CPU fallback is allowed")
            automatic = request is None
            request = request or self._automatic_request(mode, requested_cpu, pool_cpu, initial_pool, minimum_gpu_memory_mib)
            resources = request.resources
            if (mode == 'gpu') != bool(resources.gpu_count):
                raise ValueError('Resource profile GPU demand disagrees with the execution mode')
            if resources.gpu_memory_mib < minimum_gpu_memory_mib:
                raise ValueError('Resource request cannot lower the execution minimum GPU memory')
            for key in ('memory_mib', 'ephemeral_storage_mib'):
                if getattr(resources, key) > initial_pool[key]:
                    raise CapacityUnavailable('Task ' + key + ' request exceeds the process resource pool')
            if mode == 'gpu' and not any(row['memory_total_mib'] >= resources.gpu_memory_mib for row in self._gpu_devices()):
                raise CapacityUnavailable('Task GPU memory request exceeds every configured GPU')
            with self._transaction():
                active = self._db.execute("SELECT 1 FROM capacity_leases WHERE scope=? AND run_id=? AND state IN ('active','releasing')",
                                          (scope, run_id)).fetchone()
                waiting = self._db.execute("SELECT 1 FROM capacity_waiters WHERE scope=? AND run_id=?", (scope, run_id)).fetchone()
                if active or waiting:
                    raise CapacityConflict("This execution scope/run already has an active lease or waiter")
                self._db.execute("INSERT INTO capacity_waiters(id,owner,scope,run_id,mode,created_at,cpu_slots,memory_mib,gpu_memory_mib,"
                                 "ephemeral_storage_mib,profile_id,profile_sha256,gpu_memory_policy) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                                 (request_id, self._owner, scope, run_id, mode, _now(), requested_cpu, resources.memory_mib,
                                  resources.gpu_memory_mib, resources.ephemeral_storage_mib, request.profile_id,
                                  request.profile_sha256, request.gpu_memory_policy))
        attempted = False
        try:
            while True:
                cancelled = _cancelled(cancel)
                if mode == "gpu":
                    self._refresh_gpu(admission=True)
                with self._condition:
                    if not self._started or not self._accepting:
                        return None
                    self._assert_owner()
                    if cancelled:
                        return None
                    if attempted and deadline is not None and time.monotonic() >= deadline:
                        return None
                    with self._transaction():
                        active = self._db.execute("SELECT * FROM capacity_leases WHERE state IN ('active','releasing')").fetchall()
                        slots = self._cpu_slots()
                        # Enqueueing releases the condition before this first
                        # admission too, so its initial observation can be stale.
                        pool = self._memory_pool()
                        if requested_cpu > slots:
                            raise CapacityUnavailable("CPU allocation shrank below the task request")
                        if automatic:
                            # An automatic budget is a share of the pool when it is granted.
                            # Frozen at queue entry, a whole-pool share would wait for the
                            # host to free that exact amount again: any write to the data
                            # root or allocation meanwhile would starve it indefinitely.
                            request = self._automatic_request(mode, requested_cpu, slots, pool, minimum_gpu_memory_mib)
                            resources = request.resources
                            self._db.execute("UPDATE capacity_waiters SET memory_mib=?,gpu_memory_mib=?,ephemeral_storage_mib=?,"
                                             "profile_sha256=? WHERE id=?",
                                             (resources.memory_mib, resources.gpu_memory_mib, resources.ephemeral_storage_mib,
                                              request.profile_sha256, request_id))
                        for key in ('memory_mib', 'ephemeral_storage_mib'):
                            if getattr(resources, key) > pool[key]:
                                raise CapacityUnavailable('Resource allocation shrank below task ' + key + ' request')
                        next_id, device = self._next_eligible(active, slots, pool)
                        gpu_uuid = device['uuid'] if device else None
                        reserved_gpu_memory = (device['memory_total_mib'] if device and request.gpu_memory_policy == 'whole_device'
                                               else resources.gpu_memory_mib)
                        if next_id == request_id and self._admission_gate.snapshot()["allowed"]:
                            lease_id = uuid.uuid4().hex
                            path = self._lease_directory / (lease_id + ".lock")
                            descriptor = os.open(path, os.O_RDWR | os.O_CREAT | os.O_EXCL | os.O_CLOEXEC | os.O_NOFOLLOW, 0o600)
                            try:
                                fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
                                os.write(descriptor, HEADER)
                                os.fsync(descriptor)
                                cursor = self._db.execute("INSERT INTO capacity_leases(id,owner,scope,run_id,mode,state,created_at,gpu_uuid,cpu_slots,"
                                                          "memory_mib,gpu_memory_mib,ephemeral_storage_mib,profile_id,profile_sha256,gpu_memory_policy,supervision_version) "
                                                          "VALUES(?,?,?,?,?,'active',?,?,?,?,?,?,?,?,?,1)",
                                                          (lease_id, self._owner, scope, run_id, mode, _now(), gpu_uuid, requested_cpu,
                                                           resources.memory_mib, reserved_gpu_memory, resources.ephemeral_storage_mib,
                                                           request.profile_id, request.profile_sha256, request.gpu_memory_policy))
                                self._db.execute("DELETE FROM capacity_waiters WHERE id=?", (request_id,))
                            except BaseException:
                                os.close(descriptor)
                                path.unlink()
                                raise
                            self._lease_fds[lease_id] = descriptor
                            info = os.fstat(descriptor)
                            self._lease_inodes[lease_id] = (info.st_dev, info.st_ino)
                            lease = ExecutionLease(lease_id, cursor.lastrowid, self._owner, scope, run_id, mode, self, gpu_uuid, requested_cpu,
                                                   resources.memory_mib, reserved_gpu_memory, resources.ephemeral_storage_mib,
                                                   request.profile_id, request.profile_sha256, request.gpu_memory_policy)
                        else:
                            lease = None
                    if lease is not None:
                        self._condition.notify_all()
                    else:
                        attempted = True
                        remaining = None if deadline is None else deadline - time.monotonic()
                        if remaining is not None and remaining <= 0:
                            return None
                        # Cancellation is externally owned and need not notify
                        # our condition. Releases also wake this wait promptly.
                        self._condition.wait(min(0.05, remaining) if remaining is not None else 0.05)
                if lease is not None:
                    # The earlier False sample may predate a blocked acquisition
                    # of the condition. Fence that race after the provisional
                    # grant, before the caller can inherit any worker descriptor.
                    # Arbitrary cancellation callbacks must still run unlocked.
                    try:
                        cancelled = _cancelled(cancel)
                    except BaseException:
                        lease.release("failed")
                        raise
                    with self._condition:
                        if not self._started:
                            return None  # close already retired this attempt.
                        self._assert_owner()
                        if cancelled or not self._accepting:
                            lease.release("cancelled" if cancelled else "interrupted")
                            return None
                        lease.assert_current()
                        return lease
        finally:
            with self._condition:
                if self._started and self._db is not None:
                    try:
                        self._assert_owner()
                    except CapacityOwnershipError:
                        pass
                    else:
                        with self._transaction():
                            self._db.execute("DELETE FROM capacity_waiters WHERE id=? AND owner=?", (request_id, self._owner))
                        self._condition.notify_all()

    def _lease_row(self, lease):
        self._assert_owner()
        if not isinstance(lease, ExecutionLease) or lease._capacity is not self or lease.owner != self._owner:
            raise LeaseLostError("Execution lease belongs to another owner")
        row = self._db.execute("SELECT * FROM capacity_leases WHERE id=? AND fencing_token=? AND owner=?",
                               (lease.id, lease.fencing_token, lease.owner)).fetchone()
        fields = ('scope', 'run_id', 'mode', 'gpu_uuid', 'cpu_slots', 'memory_mib', 'gpu_memory_mib',
                  'ephemeral_storage_mib', 'profile_id', 'profile_sha256', 'gpu_memory_policy')
        if row is None or any(row[key] != getattr(lease, key) for key in fields):
            raise LeaseLostError("Execution lease fencing token or run scope changed")
        return row

    def _assert_lease(self, lease):
        with self._condition:
            row = self._lease_row(lease)
            if row["state"] != "active":
                raise LeaseLostError("Execution lease is no longer active")

    def _release(self, lease, outcome):
        if not isinstance(outcome, str) or outcome not in OUTCOMES:
            raise ValueError("Lease release requires a terminal outcome")
        with self._condition:
            self._assert_owner()
            with self._transaction():
                row = self._lease_row(lease)
                if row["state"] not in {"active", "releasing"}:
                    return False
                self._db.execute("UPDATE capacity_leases SET state='releasing' WHERE id=? AND fencing_token=? AND owner=? AND state='active'",
                                 (lease.id, lease.fencing_token, lease.owner))
            path = self._lease_directory / (lease.id + ".lock")
            try:
                seal_supervision(path, required=bool(row['supervision_version']))
            except (OSError, ValueError, RuntimeError) as exc:
                raise CapacityConflict('Execution cleanup proof is unconfirmed; capacity remains reserved') from exc
            descriptor = self._lease_fds.pop(lease.id, None)
            if descriptor is not None:
                os.close(descriptor)
            probe = None
            try:
                probe = os.open(path, os.O_RDWR | os.O_CLOEXEC | os.O_NOFOLLOW)
                info = os.fstat(probe)
                if (info.st_dev, info.st_ino) != self._lease_inodes.get(lease.id):
                    raise CapacityConflict("Execution lease lock identity changed; capacity remains reserved")
                try:
                    fcntl.flock(probe, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError as exc:
                    raise InheritedLeaseBusy("An inherited worker still holds the lease; capacity remains reserved until release is retried") from exc
                try:
                    assert_cleanup_complete(path, required=bool(row['supervision_version']))
                except (OSError, ValueError, RuntimeError) as exc:
                    raise CapacityConflict('Execution cleanup proof is unconfirmed; capacity remains reserved') from exc
                with self._transaction():
                    row = self._lease_row(lease)
                    if row["state"] != "releasing":
                        raise LeaseLostError("Execution lease changed during worker reclamation")
                    self._db.execute("UPDATE capacity_leases SET state=?,finished_at=?,cleanup_verified=1 WHERE id=? AND fencing_token=? AND owner=? AND state='releasing'",
                                     (outcome, _now(), lease.id, lease.fencing_token, lease.owner))
                try:
                    path.unlink()
                    guard_path(path).unlink(missing_ok=True)
                except OSError:
                    # The terminal lease is durable and the worker gate was
                    # acquired. An unused lock file can be retired on restart.
                    pass
                self._lease_inodes.pop(lease.id, None)
            except OSError as exc:
                raise CapacityConflict("Execution lease lock cannot be verified; capacity remains reserved") from exc
            finally:
                if probe is not None:
                    os.close(probe)
            self._condition.notify_all()
            return True

    def snapshot(self):
        self._refresh_gpu()
        with self._condition:
            base = {"schema_version": "local-execution-capacity.v1", "status": "unavailable",
                    "accepting": False,
                    "local_only": True, "multi_node": False, "gpu_parallelism": False,
                    "exclusive_mode": "blocks_all_other_execution",
                    "budget_kind": "local_cpu_memory_gpu_and_storage_reservations", "gpu_devices": [],
                    "memory_enforcement": "cooperative_accounting", "storage_enforcement": "cooperative_accounting",
                    "resource_guarantee": "allocation_policy_not_validated_peak_or_oom_guarantee",
                    "memory_mib": None, "memory_free_mib": None, "memory_used_mib": 0, "memory_available_mib": 0,
                    "ephemeral_storage_mib": None, "ephemeral_storage_free_mib": None,
                    "ephemeral_storage_used_mib": 0, "ephemeral_storage_available_mib": 0,
                    "memory_policy": None, "ephemeral_storage_policy": None,
                    "configured_memory_mib": None, "configured_ephemeral_storage_mib": None,
                    "task_memory_mib": None, "task_ephemeral_storage_mib": None, "task_gpu_memory_mib": None,
                    "cpu_slots": None, "configured_cpu_slots": None, "cpu_policy": None, "gpu_policy": None,
                    "task_cpu_slots": None, "execution_cpu_slots": None, "configured_execution_cpu_slots": None,
                    "cpu_used": 0, "cpu_available": 0,
                    "gpu_discovery_error": None,
                    "gpu_min_free_memory_mib": None, "configuration_version": None, "owner_id": None,
                    "owner": None, "active": [], "waiting": [], "active_count": 0, "waiting_count": 0}
            try:
                self._assert_owner()
            except CapacityOwnershipError:
                return base
            config = self._db.execute("SELECT cpu_slots,version,gpu_min_free_memory_mib FROM capacity_config WHERE singleton=1").fetchone()
            resource = self._resource_config()
            memory_config, pool = self._memory_config(), self._memory_pool()
            owner = dict(self._db.execute("SELECT * FROM capacity_owners WHERE owner=?", (self._owner,)).fetchone())
            active = [dict(row) for row in self._db.execute("SELECT * FROM capacity_leases WHERE state IN ('active','releasing') ORDER BY fencing_token")]
            devices = self._gpu_devices()
            devices = [{**row, 'memory_reserved_mib': sum(lease['gpu_memory_mib'] for lease in active
                                                        if lease['gpu_uuid'] == row['uuid'])} for row in devices]
            gpu_indices = {row['uuid']: row['index'] for row in devices}
            active = [{**row, "gpu_index": gpu_indices.get(row["gpu_uuid"])} for row in active]
            waiting = [dict(row) for row in self._db.execute("SELECT * FROM capacity_waiters ORDER BY position")]
            gate = self._admission_gate.snapshot()
            cpu_slots = self._cpu_slots()
            used = sum(row["cpu_slots"] for row in active)
            memory_used = sum(row['memory_mib'] for row in active)
            storage_used = sum(row['ephemeral_storage_mib'] for row in active)
            return {**base, **pool,
                    "memory_used_mib": memory_used, "memory_available_mib": max(0, pool['memory_mib'] - memory_used),
                    "ephemeral_storage_used_mib": storage_used,
                    "ephemeral_storage_available_mib": max(0, pool['ephemeral_storage_mib'] - storage_used),
                    "memory_policy": 'auto' if memory_config['memory_mib'] is None else 'manual',
                    "ephemeral_storage_policy": 'auto' if memory_config['ephemeral_storage_mib'] is None else 'manual',
                    "configured_memory_mib": memory_config['memory_mib'],
                    "configured_ephemeral_storage_mib": memory_config['ephemeral_storage_mib'],
                    "task_memory_mib": memory_config['task_memory_mib'] or 'auto',
                    "task_ephemeral_storage_mib": memory_config['task_ephemeral_storage_mib'] or 'auto',
                    "task_gpu_memory_mib": memory_config['task_gpu_memory_mib'] or 'whole_device', "status": ("ready" if gate["allowed"] else "paused") if self._accepting else "draining",
                    "accepting": self._accepting and gate["allowed"], "execution_gate": gate, "owner_id": self._owner,
                    "cpu_slots": cpu_slots, "configured_cpu_slots": config["cpu_slots"] if resource["cpu_policy"] == "manual" else None,
                    "cpu_policy": resource["cpu_policy"], "gpu_policy": resource["gpu_policy"],
                    "task_cpu_slots": resource["task_cpu_slots"],
                    "execution_cpu_slots": self._workload_cpu_slots("execution", cpu_slots),
                    "configured_execution_cpu_slots": resource["execution_cpu_slots"], "cpu_used": used,
                    "cpu_available": max(0, cpu_slots - used),
                    "configuration_version": config["version"],
                    "gpu_min_free_memory_mib": config["gpu_min_free_memory_mib"],
                    "gpu_devices": devices, "gpu_parallelism": len(devices) > 1,
                    "gpu_discovery_error": self._gpu_discovery_error,
                    "owner": owner, "active": active, "waiting": waiting,
                    "active_count": len(active), "waiting_count": len(waiting)}

    def configure(self, cpu_slots=None, gpu_devices=None, gpu_min_free_memory_mib=None, task_cpu_slots=None,
                  execution_cpu_slots=None, *, memory_mib=None, ephemeral_storage_mib=None,
                  task_memory_mib=None, task_ephemeral_storage_mib=None, task_gpu_memory_mib=None):
        memory_changes = {'memory_mib': memory_mib, 'ephemeral_storage_mib': ephemeral_storage_mib,
                          'task_memory_mib': task_memory_mib, 'task_ephemeral_storage_mib': task_ephemeral_storage_mib,
                          'task_gpu_memory_mib': task_gpu_memory_mib}
        for name, value in memory_changes.items():
            automatic = 'whole_device' if name == 'task_gpu_memory_mib' else 'auto'
            if value is not None and value != automatic:
                quantity(value, name)
        if cpu_slots is not None and cpu_slots != "auto":
            _validate_slots(cpu_slots)
        if gpu_min_free_memory_mib is not None:
            _validate_gpu_memory(gpu_min_free_memory_mib)
        if task_cpu_slots is not None:
            _validate_slots(task_cpu_slots)
        if execution_cpu_slots is not None and execution_cpu_slots != "auto":
            _validate_slots(execution_cpu_slots)
        requested_devices = None
        if gpu_devices is not None and gpu_devices != "auto":
            from .gpu import select
            requested_devices = select(gpu_devices)  # Driver query outside the capacity lock.
        with self._condition:
            self._assert_owner()
            if not self._accepting:
                raise CapacityConflict("Capacity configuration cannot change while the control plane is shutting down")
            with self._transaction():
                if (self._db.execute("SELECT 1 FROM capacity_leases WHERE state IN ('active','releasing') LIMIT 1").fetchone()
                        or self._db.execute("SELECT 1 FROM capacity_waiters LIMIT 1").fetchone()):
                    raise CapacityConflict("Capacity can change only when no leases or waiters are active")
                config = self._db.execute("SELECT * FROM capacity_config WHERE singleton=1").fetchone()
                resource = self._resource_config()
                previous_memory = dict(self._memory_config())
                next_memory = dict(previous_memory)
                for name, value in memory_changes.items():
                    if value is not None:
                        next_memory[name] = None if value in ('auto', 'whole_device') else value
                ram, storage = memory_capacity(), storage_capacity(self.directory)
                effective_memory = min(next_memory['memory_mib'] or self._automatic_memory_mib, ram.total_mib)
                effective_storage = min(next_memory['ephemeral_storage_mib'] or self._automatic_storage_mib, storage.total_mib)
                if next_memory['task_memory_mib'] is not None and next_memory['task_memory_mib'] > effective_memory:
                    raise ValueError('Per-task RAM exceeds the process resource pool')
                if next_memory['task_ephemeral_storage_mib'] is not None and next_memory['task_ephemeral_storage_mib'] > effective_storage:
                    raise ValueError('Per-task ephemeral storage exceeds the process resource pool')
                cpu_policy = resource["cpu_policy"] if cpu_slots is None else "auto" if cpu_slots == "auto" else "manual"
                cpu_budget = config["cpu_slots"] if cpu_slots in (None, "auto") else cpu_slots
                task_budget = resource["task_cpu_slots"] if task_cpu_slots is None else task_cpu_slots
                effective_cpu = available_slots() if cpu_policy == "auto" else min(cpu_budget, available_slots())
                if task_budget > effective_cpu:
                    raise ValueError("Per-task CPU slots exceed the process resource pool")
                execution_budget = (resource["execution_cpu_slots"] if execution_cpu_slots is None
                                    else None if execution_cpu_slots == "auto" else execution_cpu_slots)
                if execution_budget is not None and execution_budget > effective_cpu:
                    raise ValueError("Native execution CPU slots exceed the process resource pool")
                threshold = config["gpu_min_free_memory_mib"] if gpu_min_free_memory_mib is None else gpu_min_free_memory_mib
                gpu_policy = resource["gpu_policy"]
                previous_devices = json.loads(self._db.execute("SELECT devices FROM capacity_gpu_config WHERE singleton=1").fetchone()[0])
                selected = previous_devices
                if gpu_devices is not None:
                    if gpu_devices == "auto":
                        gpu_policy, selected = "auto", []
                    else:
                        gpu_policy, selected = "manual", requested_devices
                changed = (cpu_budget != config["cpu_slots"] or threshold != config["gpu_min_free_memory_mib"]
                           or cpu_policy != resource["cpu_policy"] or gpu_policy != resource["gpu_policy"]
                           or task_budget != resource["task_cpu_slots"] or selected != previous_devices
                           or execution_budget != resource["execution_cpu_slots"] or next_memory != previous_memory)
                if changed:
                    self._db.execute("UPDATE capacity_config SET cpu_slots=?,gpu_min_free_memory_mib=?,version=version+1 WHERE singleton=1",
                                     (cpu_budget, threshold))
                    self._db.execute("UPDATE capacity_resource_config SET cpu_policy=?,gpu_policy=?,task_cpu_slots=?,"
                                     "execution_cpu_slots=? WHERE singleton=1",
                                     (cpu_policy, gpu_policy, task_budget, execution_budget))
                    self._db.execute("UPDATE capacity_gpu_config SET devices=? WHERE singleton=1", (json.dumps(selected),))
                    self._db.execute("UPDATE capacity_memory_config SET memory_mib=?,ephemeral_storage_mib=?,task_memory_mib=?,"
                                     "task_ephemeral_storage_mib=?,task_gpu_memory_mib=? WHERE singleton=1",
                                     tuple(next_memory[name] for name in memory_changes))
                    self._gpu_checked_at = 0.0
        return self.snapshot()

    def close(self):
        with self._condition:
            if self._closed:
                return
            if not self._started:
                self._closed = True
                return
            # A lost owner may close its own handles but must not modify records.
            try:
                self._assert_owner()
                owned = True
            except CapacityOwnershipError:
                owned = False
            try:
                if owned:
                    with self._transaction():
                        stamp = _now()
                        self._db.execute("UPDATE capacity_leases SET state='interrupted',finished_at=? WHERE owner=? AND state IN ('active','releasing')", (stamp, self._owner))
                        self._db.execute("DELETE FROM capacity_waiters WHERE owner=?", (self._owner,))
                        self._db.execute("UPDATE capacity_owners SET state='closed',finished_at=? WHERE owner=? AND state='active'", (stamp, self._owner))
            finally:
                self._started, self._closed, self._accepting = False, True, False
                self._db.close()
                self._db = None
                for descriptor in self._lease_fds.values():
                    os.close(descriptor)
                self._lease_fds.clear()
                self._lease_inodes.clear()
                # Do not use LOCK_UN: it would unlock all inherited copies too.
                try:
                    actual = os.fstat(self._owner_fd)
                    if (actual.st_dev, actual.st_ino) == (self._owner_stat.st_dev, self._owner_stat.st_ino):
                        os.close(self._owner_fd)
                except OSError:
                    pass
                self._owner_fd = None
                self._condition.notify_all()
