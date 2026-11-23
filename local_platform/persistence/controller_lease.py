"""Database-clocked leadership and immutable ownership of controller sessions."""

from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from pathlib import Path
import threading
from uuid import uuid4

from .postgres import connect


@dataclass(frozen=True)
class ControllerTerm:
    holder: str
    epoch: int
    revoked: threading.Event = field(default_factory=threading.Event, compare=False, repr=False)

    def bind(self, connection):
        connection.execute(
            "SELECT set_config('sim_platform.controller_holder',%s,false),"
            "set_config('sim_platform.controller_epoch',%s,false)",
            (self.holder, str(self.epoch)),
        )
        connection.controller_term = self


def check_write(connection):
    term = getattr(connection, "controller_term", None)
    if term is not None:
        if term.revoked.is_set():
            raise ControllerTermLost("Controller renewal stopped")
        connection.execute("SELECT sim_platform.check_controller_term()")


class ControllerTermLost(RuntimeError):
    """The process must relinquish its consumers and discard this immutable term."""


_constructing = ContextVar("constructing_controller_term", default=None)
_directories = {}
_directories_lock = threading.Lock()


@contextmanager
def domain_term(directory, term):
    root = Path(directory).resolve()
    with _directories_lock:
        if root in _directories:
            raise RuntimeError("Controller data root already has an owner")
        _directories[root] = term
    token = _constructing.set(term)
    try:
        yield
    finally:
        _constructing.reset(token)
        with _directories_lock:
            del _directories[root]


def term_for(path=None):
    term = _constructing.get()
    if term is not None or path is None:
        return term
    parents = Path(path).resolve().parents
    with _directories_lock:
        return next((_directories[parent] for parent in parents if parent in _directories), None)


class ControllerLease:
    """A dedicated connection campaigns and renews, independently of network reconciliation."""

    def __init__(self, credential, seconds=15):
        if type(seconds) is not int or not 3 <= seconds <= 300:
            raise ValueError("Controller lease seconds must be between 3 and 300")
        self.seconds = seconds
        self.holder = str(uuid4())
        self.db = connect(credential, connect_timeout=5)
        self.db.execute("SELECT set_config('statement_timeout',%s,false)", (str(seconds * 500),))
        # Block a legacy single-owner scheduler while new replicas share the lease protocol.
        self.compatible = self.db.execute("SELECT pg_try_advisory_lock_shared(184923151,2)").fetchone()[0]
        self.term = None
        self.authority_open = True

    def _authority_open(self, *, campaigning=False):
        statement = "SELECT state FROM domain_authority WHERE singleton FOR SHARE"
        row = self.db.execute(statement + (" SKIP LOCKED" if campaigning else "")).fetchone()
        self.authority_open = bool(row and row[0] in {"EMPTY", "ACTIVE"})
        return self.authority_open

    def campaign(self):
        if not self.compatible:
            self.compatible = self.db.execute("SELECT pg_try_advisory_lock_shared(184923151,2)").fetchone()[0]
            if not self.compatible:
                return None
        with self.db.transaction():
            if not self._authority_open(campaigning=True):
                return None
            available = self.db.execute(
                "SELECT epoch FROM controller_leases WHERE singleton AND expires_at<=clock_timestamp() FOR UPDATE SKIP LOCKED"
            ).fetchone()
            if available is None:
                return None
            row = self.db.execute(
                """UPDATE controller_leases SET holder=%s,epoch=epoch+1,
                       expires_at=clock_timestamp()+make_interval(secs=>%s)
                   WHERE singleton AND expires_at<=clock_timestamp() RETURNING epoch""",
                (self.holder, self.seconds),
            ).fetchone()
        if row:
            self.term = ControllerTerm(self.holder, row[0])
        return self.term

    def renew(self):
        with self.db.transaction():
            if not self._authority_open():
                return False
            updated = self.db.execute(
                """UPDATE controller_leases SET expires_at=clock_timestamp()+make_interval(secs=>%s)
                   WHERE singleton AND holder=%s AND epoch=%s AND expires_at>clock_timestamp()""",
                (self.seconds, self.holder, self.term.epoch),
            )
            return updated.rowcount == 1

    def close(self):
        try:
            if self.term and not self.db.closed:
                with self.db.transaction():
                    if self._authority_open():
                        self.db.execute(
                            "SELECT epoch FROM controller_leases WHERE singleton AND holder=%s AND epoch=%s FOR UPDATE",
                            (self.holder, self.term.epoch),
                        )
                        self.db.execute(
                            "UPDATE controller_leases SET expires_at=clock_timestamp() "
                            "WHERE singleton AND holder=%s AND epoch=%s AND expires_at>clock_timestamp()",
                            (self.holder, self.term.epoch),
                        )
        finally:
            self.db.close()
