"""Standalone primary and standby orchestrators with database-fenced state writes."""

from __future__ import annotations

from contextlib import ExitStack, closing, nullcontext
import logging
import os
from pathlib import Path
import signal
import threading
import time

from local_platform.cluster_execution.configuration import ClusterConfiguration
from local_platform.cluster_execution.models import internal_callbacks
from local_platform.cluster_execution.executor import ClusterExecutor
from local_platform.cluster_execution.runner import RemoteHandle, RemoteWorkerRunner
from local_platform.cluster_execution.service import ClusterService
from local_platform.cluster_execution.watch import ObjectWatch
from local_platform.generation_control.capabilities import declared_recipe
from local_platform.persistence.controller_lease import (
    ControllerLease,
    ControllerTerm,
    ControllerTermLost,
    check_write,
    domain_term,
)
from local_platform.persistence.domain import selected_backend
from local_platform.persistence.freeze import claim_application_root
from local_platform.persistence.postgres import credential_path


class Orchestrator:
    def __init__(self, executor, *, lease_seconds=None):
        self.service = ClusterService(executor)
        self.executor = executor
        self.runner = RemoteWorkerRunner(self.service)
        seconds = (
            int(os.environ.get("SIM_PLATFORM_CONTROLLER_LEASE_SECONDS", "15"))
            if lease_seconds is None
            else lease_seconds
        )
        self.lease = ControllerLease(executor.store.database.credential, seconds)
        self.closed = threading.Event()
        self.renewal = None
        self.term = None
        self.recovered = False
        self.dispatch_ready = False
        self.domain_ownership = None
        self.last_db_contact = 0.0
        self.watch = None
        self.next_scan = 0.0
        self.executor.client.before_mutation = self._check_external
        self.service.durable_dispatch = True
        self.service.rate_limit_reconciliation = True
        self.next_inventory = 0.0
        try:
            ControllerTerm(self.lease.holder, 0).bind(executor.store.db)
            if selected_backend() == "postgresql":
                # A standby must be able to take over with this exact file root.
                # Recovery can already mutate Jobs before business consumers start.
                self.domain_ownership = ExitStack()
                self.domain_ownership.enter_context(claim_application_root(executor.store.directory))
            self.campaign()
        except BaseException:
            if self.domain_ownership is not None:
                self.domain_ownership.close()
            self.lease.close()
            raise

    def campaign(self):
        if self.term is None:
            self.term = self.lease.campaign()
            self.last_db_contact = time.monotonic()
            if self.term is not None:
                self.term.bind(self.executor.store.db)
                self.renewal = threading.Thread(target=self._renew, name="controller-lease", daemon=True)
                self.renewal.start()
        return self.term is not None and not self.term.revoked.is_set()

    def _renew(self):
        while not self.closed.wait(self.lease.seconds / 3):
            try:
                if not self.lease.renew():
                    break
                self.last_db_contact = time.monotonic()
            except Exception:
                logging.getLogger(__name__).warning("Controller renewal could not be confirmed")
                break
        if not self.closed.is_set():
            self.term.revoked.set()
            self.service.detaching = True

    def _check_external(self):
        if self.term is None or self.term.revoked.is_set():
            raise ControllerTermLost("No live controller term authorizes a Kubernetes mutation")
        with self.executor.store.lock, self.executor.store.db.transaction():
            check_write(self.executor.store.db)

    def health(self):
        sessions = (self.lease.db, self.executor.store.db, *getattr(self.service, "domain_sessions", ()))
        live = not self.closed.is_set() and not any(connection.broken for connection in sessions)
        ready = live and self.lease.authority_open and time.monotonic() - self.last_db_contact < self.lease.seconds
        if self.term and self.term.revoked.is_set():
            ready = False
        primary = self.term is not None and ready
        value = {
            "live": live,
            "ready": ready and (self.term is None or self.dispatch_ready),
            "role": "primary" if primary else "standby",
            "epoch": self.term.epoch if self.term else None,
        }
        if self.watch:
            with self.watch.lock:
                value["watch"] = {
                    kind: {
                        "relists": self.watch.relists[kind],
                        "disconnects": self.watch.disconnects[kind],
                        "objects": len(self.watch.seen[kind]),
                    }
                    for kind in self.watch.seen
                }
        return value

    @classmethod
    def from_environment(cls):
        if not credential_path() or not os.environ.get("SIM_PLATFORM_ATTEMPT_CREDENTIAL_FILE"):
            raise ValueError("The orchestrator requires PostgreSQL and attempt-signing credentials")
        config = ClusterConfiguration.load(os.environ["SIM_PLATFORM_CLUSTER_CONFIG"])
        if not internal_callbacks(config.callback_url):
            raise ValueError("The orchestrator requires the internal v1 callback path")
        executor = ClusterExecutor.from_configuration(
            Path(os.environ["SIM_PLATFORM_DATA"]), config, lookup_recipe=declared_recipe
        )
        try:
            return cls(executor)
        except BaseException:
            executor.close()
            raise

    def _reconcile(self, *, claim_new, attempt_ids=None):
        observed = True
        for attempt_id in self.executor.store.pending_stops():
            try:
                self.executor.cancel(attempt_id)
            except Exception as exc:
                observed = False
                self.executor.store.note(attempt_id, error=str(exc))
                logging.getLogger(__name__).exception("Could not request stop for %s", attempt_id)
        observed = self.service.reconcile_once(claim_new=claim_new, attempt_ids=attempt_ids) and observed
        if time.monotonic() >= self.next_inventory:
            from psycopg.types.json import Jsonb

            inventory = self.executor.node_inventory()
            with self.executor.store.unit_of_work():
                self.executor.store.db.execute(
                    "INSERT INTO cluster_observations(namespace,inventory) VALUES(%s,%s) ON CONFLICT(namespace) "
                    "DO UPDATE SET inventory=excluded.inventory,observed_at=clock_timestamp()",
                    (self.executor.configuration.namespace, Jsonb(inventory)),
                )
            self.next_inventory = time.monotonic() + 30
        for attempt_id in self.executor.store.awaiting_publication():
            attempt = self.executor.store.get(attempt_id)
            try:
                handle = RemoteHandle(self.runner, attempt, None)
                self.runner.verify(handle, attempt, allow_failure=attempt["state"] == "failed").close()
            except Exception as exc:
                self.executor.store.note(attempt_id, error=str(exc))
                logging.getLogger(__name__).exception("Could not finalize sealed attempt %s", attempt_id)
        return observed

    def recover(self):
        if self.term is None:
            return False
        if not self.recovered:
            # Enumerating the durable backlog is required for takeover. Individual
            # attempts retain their own errors and are retried by later sweeps.
            self._reconcile(claim_new=False)
            if self.term.revoked.is_set():
                raise ControllerTermLost("Controller lost its term during recovery")
            self.recovered = True
        return self.recovered

    def reconcile_once(self, *, attempt_ids=None):
        if not self.campaign():
            return False
        if not self.recover():
            return False
        self._reconcile(claim_new=True, attempt_ids=attempt_ids)
        self.dispatch_ready = not self.service.queue_failed
        return True

    def run(self, stop):
        from .factory import run_domain_controller

        while not stop.is_set() and (not self.campaign() or not self.recover()):
            if self.term and self.term.revoked.is_set():
                raise ControllerTermLost("Controller lost its term during recovery")
            stop.wait(min(1, self.service.interval))
        if stop.is_set():
            return
        root = self.executor.store.directory
        domains = (run_domain_controller(root, self.service, self.domain_ownership)
                   if self.domain_ownership is not None else nullcontext())
        self.watch = ObjectWatch(self.executor.client)
        self.watch.start()
        self.service.start_diagnostic_retention()
        try:
            with domain_term(root, self.term), domains:
                while not stop.is_set():
                    if self.term.revoked.is_set():
                        raise ControllerTermLost("Controller lost its database term")
                    keys, relisted = self.watch.drain()
                    if relisted or time.monotonic() >= self.next_scan:
                        keys = None
                        self.next_scan = time.monotonic() + 15
                    self.reconcile_once(attempt_ids=keys)
                    self.watch.changed.wait(self.service.interval)
        finally:
            self.dispatch_ready = False
            self.watch.close()

    def close(self):
        self.closed.set()
        if self.renewal:
            self.renewal.join()
        if self.term:
            self.term.revoked.set()
        try:
            self.lease.close()
        finally:
            self.service.close()
            if self.domain_ownership is not None:
                self.domain_ownership.close()


def main():
    stop = threading.Event()
    for signum in (signal.SIGTERM, signal.SIGINT):
        signal.signal(signum, lambda *_: stop.set())
    with closing(Orchestrator.from_environment()) as controller:
        from .orchestrator_health import probes

        with probes(
            controller,
            os.environ.get("SIM_PLATFORM_ORCHESTRATOR_PROBE_PORT"),
            host=os.environ.get("SIM_PLATFORM_ORCHESTRATOR_PROBE_HOST", "0.0.0.0"),
        ):
            controller.run(stop)


if __name__ == "__main__":
    main()
