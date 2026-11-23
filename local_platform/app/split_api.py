"""Database-backed HTTP entry point for the Kubernetes deployment."""

from __future__ import annotations

from contextlib import ExitStack, asynccontextmanager, closing
import os
from pathlib import Path

from fastapi import FastAPI, HTTPException
from local_platform.cluster_execution.artifact_store.api import configured_artifacts, mount_artifact_api
from local_platform.cluster_execution.artifact_store.worker_api import mount_worker_artifacts
from local_platform.cluster_execution.api import invoke, mount_versioned_tasks, mount_worker_callbacks
from local_platform.cluster_execution.configuration import ClusterConfiguration
from local_platform.cluster_execution.models import internal_callbacks
from local_platform.cluster_execution.ledger.attempt_store import PostgresAttemptStore
from local_platform.cluster_execution.ledger.postgres_attempts import PostgresAttemptDatabase
from local_platform.cluster_execution.protocol import AttemptProtocol
from local_platform.persistence.postgres import credential_path
from local_platform.persistence.domain_postgres import DomainConnection
from local_platform.runs.api import mount_run_queries
from local_platform.runs.repository import Store
from local_platform.version import VERSION
from .auth import load_token, mount_authentication


def create_api():
    credential = credential_path()
    if not credential or not os.environ.get("SIM_PLATFORM_AUTH_TOKEN"):
        raise ValueError("The API requires a PostgreSQL credential and a shared platform access token")
    config = ClusterConfiguration.load(os.environ["SIM_PLATFORM_CLUSTER_CONFIG"])
    if not internal_callbacks(config.callback_url):
        raise ValueError("The split API requires the internal v1 callback path")
    directory = Path(os.environ["SIM_PLATFORM_DATA"])
    token = load_token(directory)

    @asynccontextmanager
    async def lifespan(app):
        with ExitStack() as stack:
            store = stack.enter_context(
                closing(
                    PostgresAttemptStore(
                        directory,
                        database=PostgresAttemptDatabase(credential, None),
                        startup_seconds=config.startup_seconds, lease_seconds=config.lease_seconds,
                        exit_seconds=config.exit_seconds, finalize_seconds=config.finalize_seconds,
                    )
                )
            )
            app.state.protocol = AttemptProtocol(store, config)
            app.state.artifacts = configured_artifacts(store)
            app.state.protocol.artifacts = app.state.artifacts
            if config.artifact_backend == "s3" and app.state.artifacts is None:
                raise ValueError("Object-backed execution requires a versioned bucket")
            if app.state.artifacts is not None:
                stack.callback(app.state.artifacts.objects.close)
            db = stack.enter_context(closing(DomainConnection(credential, "runs", readonly=True)))
            app.state.runs = Store(directory, database=db)
            yield

    app = FastAPI(title="Sim Platform API", version=VERSION, lifespan=lifespan)
    mount_authentication(app, token)

    def store():
        return app.state.protocol.store

    def freeze(body):
        protocol = app.state.protocol
        profile = protocol.resolve_profile(body.scope, body.handler)
        return protocol.frozen_request(handler=body.handler, payload=body.payload, profile_id=profile.id)

    mount_versioned_tasks(app, store, freeze, orchestrated_stop=True)
    mount_artifact_api(app, lambda: app.state.artifacts)
    mount_worker_artifacts(app, lambda: app.state.artifacts)
    mount_worker_callbacks(app, "/internal/v1/attempts", lambda: app.state.protocol, internal=True)
    mount_run_queries(app, lambda: app.state.runs, directory)

    @app.get("/api/cluster-execution/attempts/{attempt_id}")
    def get_attempt(attempt_id: str):
        return invoke(store().attempt_detail, attempt_id)

    @app.get("/livez")
    def live():
        return {"status": "ok"}

    @app.get("/readyz")
    def ready():
        try:
            with store().unit_of_work(read_only=True):
                row = store().db.execute("SELECT state FROM domain_authority WHERE singleton").fetchone()
        except Exception as exc:
            raise HTTPException(503, "PostgreSQL is unavailable") from exc
        if row is None or row[0] != "ACTIVE":
            raise HTTPException(503, "Domain writes are frozen")
        return {"status": "ok"}

    return app
