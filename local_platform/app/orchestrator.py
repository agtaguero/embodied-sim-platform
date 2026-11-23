"""The standalone single-controller process owns database admission and Kubernetes observation."""

from __future__ import annotations

from contextlib import closing, nullcontext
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
from local_platform.persistence.postgres import credential_path


class Orchestrator:
    def __init__(self, executor):
        self.service = ClusterService(executor)
        self.executor = executor
        self.runner = RemoteWorkerRunner(self.service)
        executor.store.claim_scheduler()
        self.service.durable_dispatch = True
        self.next_inventory = 0.0

    @classmethod
    def from_environment(cls):
        if not credential_path() or not os.environ.get("SIM_PLATFORM_ATTEMPT_CREDENTIAL_FILE"):
            raise ValueError("The orchestrator requires PostgreSQL and attempt-signing credentials")
        config = ClusterConfiguration.load(os.environ["SIM_PLATFORM_CLUSTER_CONFIG"])
        if not internal_callbacks(config.callback_url):
            raise ValueError("The orchestrator requires the internal v1 callback path")
        executor = ClusterExecutor.from_configuration(Path(os.environ["SIM_PLATFORM_DATA"]), config)
        try:
            return cls(executor)
        except BaseException:
            executor.close()
            raise

    def reconcile_once(self):
        for attempt_id in self.executor.store.pending_stops():
            try:
                self.executor.cancel(attempt_id)
            except Exception as exc:
                self.executor.store.note(attempt_id, error=str(exc))
                logging.getLogger(__name__).exception("Could not request stop for %s", attempt_id)
        self.service.reconcile_once()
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
                handle.assert_current(require_completed=True)
                self.runner.verify(handle, attempt)
            except Exception as exc:
                self.executor.store.note(attempt_id, error=str(exc))
                logging.getLogger(__name__).exception("Could not finalize sealed attempt %s", attempt_id)

    def run(self, stop):
        from local_platform.persistence.domain import selected_backend
        from .factory import run_domain_controller

        domains = run_domain_controller(self.executor.store.directory, self.service) if selected_backend() == "postgresql" else nullcontext()
        with domains:
            while not stop.is_set():
                self.reconcile_once()
                stop.wait(self.service.interval)

    def close(self):
        self.executor.close()


def main():
    stop = threading.Event()
    for signum in (signal.SIGTERM, signal.SIGINT):
        signal.signal(signum, lambda *_: stop.set())
    with closing(Orchestrator.from_environment()) as controller:
        controller.run(stop)


if __name__ == "__main__":
    main()
