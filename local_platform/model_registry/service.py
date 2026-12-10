"""Local, transactional model identities and append-only protocol validation history."""
from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import sqlite3
import threading
import uuid

from fastapi import HTTPException
from pydantic import ValidationError

from local_platform.persistence.domain import connect_domain, local_schema, local_statement
from ..integration.external_bindings import descriptor_digest, validate_descriptor
from .models import (Descriptor, DeploymentCreate, FamilyCreate, FamilyUpdate,
                     SUPPORTED_ALGORITHMS, SUPPORTED_TARGETS, ValidationResult, VersionCreate)


def encoded(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False)


def canonical_sha256(value):
    return hashlib.sha256(encoded(value).encode("utf-8")).hexdigest()


def now():
    return datetime.now(timezone.utc).isoformat()


def identifier(prefix):
    return prefix + uuid.uuid4().hex


def checked(model, value):
    try:
        return model.model_validate(value)
    except ValidationError as exc:
        raise HTTPException(422, str(exc)) from exc


def pagination(page, page_size):
    if type(page) is not int or not 1 <= page <= 1000000 or type(page_size) is not int or not 1 <= page_size <= 100:
        raise HTTPException(422, "page must be positive and page_size must be between 1 and 100")


class Registry:
    """Use a separate configured data directory; identities contain no host paths.

    Only family labels and archival state are mutable. Versions, deployments and
    reports remain retained, so saved execution references never lose their inputs.
    A validation writer is deliberately internal; the HTTP API only invokes an
    injected execution service and cannot accept success declarations from clients.
    """

    def __init__(self, directory):
        self.directory = Path(directory)
        self.directory.mkdir(parents=True, exist_ok=True)
        self.path = self.directory / "model-registry.sqlite3"
        self.lock = threading.RLock()
        self.db = connect_domain(self.path, "model_registry")


        if isinstance(self.db, sqlite3.Connection):
            schema = self.db.execute("PRAGMA user_version").fetchone()[0]
            if schema not in (0, 1):
                self.db.close()
                raise ValueError(f"Unsupported model registry database schema: {schema}")
        local_schema(self.db, """
            CREATE TABLE IF NOT EXISTS metadata(key TEXT PRIMARY KEY, value TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS families(
                id TEXT PRIMARY KEY, name TEXT NOT NULL, description TEXT NOT NULL,
                revision INTEGER NOT NULL CHECK(revision>=1), archived INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL, updated_at TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS versions(
                id TEXT PRIMARY KEY, family_id TEXT NOT NULL REFERENCES families(id),
                version INTEGER NOT NULL, name TEXT NOT NULL, algorithm TEXT NOT NULL,
                descriptor TEXT NOT NULL, content_sha256 TEXT NOT NULL,
                created_at TEXT NOT NULL, UNIQUE(family_id,version));
            CREATE INDEX IF NOT EXISTS versions_family ON versions(family_id,version DESC);
            CREATE INDEX IF NOT EXISTS versions_algorithm ON versions(algorithm);
            CREATE TABLE IF NOT EXISTS deployments(
                id TEXT PRIMARY KEY, version_id TEXT NOT NULL REFERENCES versions(id),
                revision INTEGER NOT NULL, endpoint_url TEXT NOT NULL, auth_env_var TEXT,
                content_sha256 TEXT NOT NULL, created_at TEXT NOT NULL,
                UNIQUE(version_id,revision));
            CREATE INDEX IF NOT EXISTS deployments_version ON deployments(version_id,revision DESC);
            CREATE TABLE IF NOT EXISTS validations(
                id TEXT PRIMARY KEY, version_id TEXT NOT NULL REFERENCES versions(id),
                deployment_id TEXT NOT NULL REFERENCES deployments(id),
                consumer_runtime_identity TEXT NOT NULL, created_at TEXT NOT NULL,
                report TEXT NOT NULL);
            CREATE INDEX IF NOT EXISTS validations_binding
                ON validations(version_id,deployment_id,consumer_runtime_identity);
            CREATE TRIGGER IF NOT EXISTS immutable_family_identity
                BEFORE UPDATE OF id,created_at ON families
                BEGIN SELECT RAISE(ABORT,'Family identity is immutable'); END;
            CREATE TRIGGER IF NOT EXISTS retained_family BEFORE DELETE ON families
                BEGIN SELECT RAISE(ABORT,'Archive model families instead'); END;
            CREATE TRIGGER IF NOT EXISTS immutable_version BEFORE UPDATE ON versions
                BEGIN SELECT RAISE(ABORT,'Model versions are immutable'); END;
            CREATE TRIGGER IF NOT EXISTS retained_version BEFORE DELETE ON versions
                BEGIN SELECT RAISE(ABORT,'Model versions are retained'); END;
            CREATE TRIGGER IF NOT EXISTS immutable_deployment BEFORE UPDATE ON deployments
                BEGIN SELECT RAISE(ABORT,'Deployment revisions are immutable'); END;
            CREATE TRIGGER IF NOT EXISTS retained_deployment BEFORE DELETE ON deployments
                BEGIN SELECT RAISE(ABORT,'Deployment revisions are retained'); END;
            CREATE TRIGGER IF NOT EXISTS immutable_validation BEFORE UPDATE ON validations
                BEGIN SELECT RAISE(ABORT,'Validation history is immutable'); END;
            CREATE TRIGGER IF NOT EXISTS retained_validation BEFORE DELETE ON validations
                BEGIN SELECT RAISE(ABORT,'Validation history is retained'); END;
        """)
        self.db.execute("INSERT INTO metadata VALUES('registry_id',?) ON CONFLICT DO NOTHING", (identifier("mr_"),))
        local_statement(self.db, "PRAGMA user_version=1")
        self.db.commit()
        self.registry_id = self.db.execute("SELECT value FROM metadata WHERE key='registry_id'").fetchone()[0]

    @contextmanager
    def transaction(self):
        with self.lock:
            self.db.execute("BEGIN IMMEDIATE")
            try:
                yield self.db
                self.db.commit()
            except BaseException:
                self.db.rollback()
                raise

    def close(self):
        with self.lock:
            self.db.close()

    def capabilities(self):
        return {"schema_version": "model-registry-capabilities.v1", "registry_id": self.registry_id,
                "descriptor_schema": Descriptor.model_json_schema(), "model_kind": "external_policy_v2",
                "supported_targets": list(SUPPORTED_TARGETS), "supported_algorithms": list(SUPPORTED_ALGORITHMS),
                "max_page_size": 100,
                "deployment_transport": "loopback_http", "authentication": "environment_variable_reference",
                "weights_attestation": "provider_declared", "validation_kind": "protocol_io",
                "validation_scope": "Protocol I/O only; not native task success or model quality",
                "lifecycle": "archive_only", "schema_revision": 1}

    def create_family(self, name, description=""):
        spec = checked(FamilyCreate, {"name": name, "description": description})
        family_id, timestamp = identifier("mf_"), now()
        with self.transaction() as db:
            db.execute("INSERT INTO families VALUES(?,?,?,?,?,?,?)",
                       (family_id, spec.name, spec.description, 1, 0, timestamp, timestamp))
        return self.get_family(family_id)

    def get_family(self, family_id):
        with self.lock:
            row = self.db.execute("SELECT f.*,(SELECT COUNT(*) FROM versions v WHERE v.family_id=f.id) "
                                  "AS version_count FROM families f WHERE f.id=?", (family_id,)).fetchone()
        if row is None:
            raise HTTPException(404, "Model family does not exist")
        result = dict(row)
        result["archived"] = bool(result["archived"])
        return result

    def update_family(self, family_id, *, expected_revision, name=None, description=None, archived=None):
        spec = checked(FamilyUpdate, dict(expected_revision=expected_revision, name=name,
                                         description=description, archived=archived))
        with self.transaction() as db:
            current = self.get_family(family_id)
            if current["revision"] != spec.expected_revision:
                raise HTTPException(409, "Family revision changed; reload before editing")
            db.execute("UPDATE families SET name=?,description=?,archived=?,revision=revision+1,updated_at=? WHERE id=?",
                       (spec.name if spec.name is not None else current["name"],
                        spec.description if spec.description is not None else current["description"],
                        int(spec.archived if spec.archived is not None else current["archived"]), now(), family_id))
        return self.get_family(family_id)

    def _page(self, sql, params, *, order_by, page, page_size, transform=dict):
        pagination(page, page_size)
        with self.lock:
            total = self.db.execute(f"SELECT COUNT(*) FROM ({sql}) AS matching_rows", params).fetchone()[0]
            rows = self.db.execute(f"{sql} ORDER BY {order_by} DESC LIMIT ? OFFSET ?", (*params, page_size, (page - 1) * page_size)).fetchall()
            items = [transform(row) for row in rows]
        return {"items": items, "total": total, "page": page, "page_size": page_size,
                "pages": (total + page_size - 1) // page_size}

    @staticmethod
    def _filters(*, q=None, archived=None, column="f.name"):
        conditions, params = [], []
        if q is not None:
            if not isinstance(q, str) or len(q) > 200:
                raise HTTPException(422, "Search text exceeds 200 characters")
            conditions.append(column + " LIKE ? ESCAPE '\\'")
            params.append("%" + q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%")
        if archived is not None:
            if type(archived) is not bool:
                raise HTTPException(422, "archived must be a boolean")
            conditions.append("f.archived=?")
            params.append(int(archived))
        return conditions, params

    @staticmethod
    def _algorithm_filter(algorithm):
        if algorithm is not None and (not isinstance(algorithm, str) or algorithm not in SUPPORTED_ALGORITHMS):
            raise HTTPException(422, "Unsupported algorithm; choose one of: " + ", ".join(SUPPORTED_ALGORITHMS))
        return algorithm

    def list_families(self, *, page=1, page_size=20, q=None, archived=None, algorithm=None):
        self._algorithm_filter(algorithm)
        conditions, params = self._filters(q=q, archived=archived)
        if algorithm is not None:
            conditions.append("(EXISTS(SELECT 1 FROM versions v WHERE v.family_id=f.id AND v.algorithm=?) "
                              "OR NOT EXISTS(SELECT 1 FROM versions v WHERE v.family_id=f.id))")
            params.append(algorithm)
        sql = "SELECT f.id FROM families f" + (" WHERE " + " AND ".join(conditions) if conditions else "")
        return self._page(sql, params, order_by="f.rowid", page=page, page_size=page_size,
                          transform=lambda row: self.get_family(row["id"]))

    def create_version(self, family_id, *, name, descriptor, expected_revision):
        spec = checked(VersionCreate, dict(name=name, descriptor=descriptor, expected_revision=expected_revision))
        try:
            normalized = validate_descriptor(spec.descriptor.model_dump(mode="json", exclude_none=True))
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        version_id = identifier("mv_")
        with self.transaction() as db:
            family = self.get_family(family_id)
            if family["archived"]:
                raise HTTPException(409, "Archived family cannot receive new versions")
            if family["revision"] != spec.expected_revision:
                raise HTTPException(409, "Family revision changed; reload before creating a version")
            version = db.execute("SELECT COALESCE(MAX(version),0)+1 FROM versions WHERE family_id=?",
                                 (family_id,)).fetchone()[0]
            timestamp = now()
            db.execute("INSERT INTO versions VALUES(?,?,?,?,?,?,?,?)",
                       (version_id, family_id, version, spec.name, normalized["algorithm"], encoded(normalized),
                        descriptor_digest(normalized), timestamp))
            db.execute("UPDATE families SET revision=revision+1,updated_at=? WHERE id=?", (timestamp, family_id))
        return self.get_version(version_id)

    def get_version(self, version_id):
        with self.lock:
            row = self.db.execute("SELECT v.*,f.name AS family_name,f.revision AS family_revision,f.archived "
                                  "FROM versions v JOIN families f ON f.id=v.family_id WHERE v.id=?",
                                  (version_id,)).fetchone()
            if row is None:
                raise HTTPException(404, "Model version does not exist")
            revision = self.db.execute("SELECT COALESCE(MAX(revision),0) FROM deployments WHERE version_id=?",
                                       (version_id,)).fetchone()[0]
        result = dict(row)
        try:
            raw = result["descriptor"]
            if not isinstance(raw, str) or len(raw.encode("utf-8")) > 16384:
                raise ValueError("Stored descriptor exceeds its bound")
            declaration = json.loads(raw)
            normalized = validate_descriptor(declaration)
            if (declaration != normalized or descriptor_digest(normalized) != result["content_sha256"]
                    or result["algorithm"] != normalized["algorithm"]):
                raise ValueError("Stored model content differs from its immutable identity")
        except (ValueError, TypeError, KeyError, RecursionError) as exc:
            raise HTTPException(409, "Model version storage is corrupt: descriptor identity mismatch") from exc
        result["descriptor"] = normalized
        result.update(version_id=result["id"], manifest_sha256=result["content_sha256"],
                      weights_sha256=result["descriptor"]["weights_sha256"], model_kind="external_policy_v2",
                      archived=bool(result["archived"]), deployment_revision=revision,
                      status="UNVERIFIED", weights_attestation="provider_declared",
                      supported_targets=[t for t in result["descriptor"]["targets"] if t in SUPPORTED_TARGETS],
                      unsupported_targets=[t for t in result["descriptor"]["targets"] if t not in SUPPORTED_TARGETS])
        return result

    def list_versions(self, *, family_id=None, page=1, page_size=20, q=None, archived=None, algorithm=None):
        self._algorithm_filter(algorithm)
        conditions, params = self._filters(q=q, archived=archived, column="v.name")
        if family_id is not None:
            self.get_family(family_id)
            conditions.append("v.family_id=?")
            params.append(family_id)
        if algorithm is not None:
            conditions.append("v.algorithm=?")
            params.append(algorithm)
        sql = "SELECT v.id FROM versions v JOIN families f ON f.id=v.family_id"
        if conditions:
            sql += " WHERE " + " AND ".join(conditions)
        return self._page(sql, params, order_by="v.rowid", page=page, page_size=page_size,
                          transform=lambda row: self.get_version(row["id"]))

    def create_deployment(self, version_id, *, endpoint_url, auth_env_var=None, expected_revision):
        spec = checked(DeploymentCreate, dict(endpoint_url=endpoint_url, auth_env_var=auth_env_var,
                                             expected_revision=expected_revision))
        deployment_id = identifier("md_")
        with self.transaction() as db:
            version = self.get_version(version_id)
            if version["archived"]:
                raise HTTPException(409, "Archived family cannot receive deployments")
            if version["deployment_revision"] != spec.expected_revision:
                raise HTTPException(409, "Deployment revision changed; reload before creating a revision")
            payload = {"schema_version": "external-policy-deployment.v1", "version_id": version_id,
                       "model_content_sha256": version["content_sha256"], "endpoint_url": spec.endpoint_url,
                       "auth_env_var": spec.auth_env_var}
            db.execute("INSERT INTO deployments VALUES(?,?,?,?,?,?,?)",
                       (deployment_id, version_id, spec.expected_revision + 1, spec.endpoint_url,
                        spec.auth_env_var, canonical_sha256(payload), now()))
        return self.get_deployment(deployment_id)

    def get_deployment(self, deployment_id):
        with self.lock:
            row = self.db.execute("SELECT * FROM deployments WHERE id=?", (deployment_id,)).fetchone()
        if row is None:
            raise HTTPException(404, "Model deployment does not exist")
        result = dict(row)
        try:
            version = self.get_version(result["version_id"])
            normalized = DeploymentCreate.model_validate({"endpoint_url": result["endpoint_url"],
                "auth_env_var": result["auth_env_var"], "expected_revision": result["revision"] - 1})
            payload = {"schema_version": "external-policy-deployment.v1", "version_id": result["version_id"],
                       "model_content_sha256": version["content_sha256"], "endpoint_url": normalized.endpoint_url,
                       "auth_env_var": normalized.auth_env_var}
            if (result["endpoint_url"] != normalized.endpoint_url
                    or canonical_sha256(payload) != result["content_sha256"]):
                raise ValueError("Stored deployment differs from its immutable identity")
        except (ValueError, TypeError, KeyError, RecursionError) as exc:
            raise HTTPException(409, "Model deployment storage is corrupt: deployment identity mismatch") from exc
        return result

    def latest_deployment(self, version_id):
        self.get_version(version_id)
        with self.lock:
            row = self.db.execute("SELECT * FROM deployments WHERE version_id=? ORDER BY revision DESC LIMIT 1",
                                  (version_id,)).fetchone()
        return self.get_deployment(row["id"]) if row is not None else None

    def list_deployments(self, version_id, *, page=1, page_size=20):
        self.get_version(version_id)
        return self._page("SELECT id FROM deployments WHERE version_id=?", (version_id,), order_by="revision",
                          page=page, page_size=page_size, transform=lambda row: self.get_deployment(row["id"]))

    def record_validation(self, version_id, deployment_id, *, consumer_runtime_identity, passed, checks, error=None):
        spec = checked(ValidationResult, dict(consumer_runtime_identity=consumer_runtime_identity,
                                             passed=passed, checks=checks, error=error))
        with self.transaction() as db:
            version = self.get_version(version_id)
            deployment = self.get_deployment(deployment_id)
            if deployment["version_id"] != version_id:
                raise HTTPException(409, "Deployment belongs to a different model version")
            report = {"id": identifier("mval_"), "schema_version": "external-policy-validation.v1",
                      "report_kind": "protocol_io", "version_id": version_id,
                      "model_content_sha256": version["content_sha256"], "weights_sha256": version["weights_sha256"],
                      "deployment_id": deployment_id, "deployment_content_sha256": deployment["content_sha256"],
                      "created_at": now(), **spec.model_dump(mode="json"),
                      "status": "passed" if passed else "failed", "task_success_evaluated": False,
                      "quality_evaluated": False, "weights_attestation": "provider_declared"}
            db.execute("INSERT INTO validations VALUES(?,?,?,?,?,?)",
                       (report["id"], version_id, deployment_id, spec.consumer_runtime_identity,
                        report["created_at"], encoded(report)))
        return report

    def get_validation(self, validation_id):
        with self.lock:
            row = self.db.execute("SELECT report FROM validations WHERE id=?", (validation_id,)).fetchone()
        if row is None:
            raise HTTPException(404, "Model validation does not exist")
        return json.loads(row[0])

    def list_validations(self, version_id, *, deployment_id=None, page=1, page_size=20):
        self.get_version(version_id)
        where, params = "version_id=?", [version_id]
        if deployment_id is not None:
            deployment = self.get_deployment(deployment_id)
            if deployment["version_id"] != version_id:
                raise HTTPException(409, "Deployment belongs to a different model version")
            where += " AND deployment_id=?"
            params.append(deployment_id)
        return self._page("SELECT report FROM validations WHERE " + where, params, order_by="rowid",
                          page=page, page_size=page_size, transform=lambda row: json.loads(row["report"]))

    def latest_validation(self, version_id, deployment_id=None, consumer_runtime_identity=None):
        self.get_version(version_id)
        where, params = "version_id=?", [version_id]
        if deployment_id is not None:
            where += " AND deployment_id=?"
            params.append(deployment_id)
        if consumer_runtime_identity is not None:
            where += " AND consumer_runtime_identity=?"
            params.append(consumer_runtime_identity)
        with self.lock:
            row = self.db.execute("SELECT report FROM validations WHERE " + where + " ORDER BY rowid DESC LIMIT 1",
                                  params).fetchone()
        return json.loads(row[0]) if row is not None else None

    def model(self, version_id, *, deployment_id=None, consumer_runtime_identity=None):
        version = self.get_version(version_id)
        deployment = self.get_deployment(deployment_id) if deployment_id else self.latest_deployment(version_id)
        if deployment and deployment["version_id"] != version_id:
            raise HTTPException(409, "Deployment belongs to a different model version")
        # Select the latest evidence for this deployment before checking runtime;
        # a newer failure must never reveal an older success via a filtered query.
        validation = self.latest_validation(version_id, deployment["id"]) if deployment else None
        ready = bool(consumer_runtime_identity and validation and validation["passed"]
                     and validation["consumer_runtime_identity"] == consumer_runtime_identity
                     and validation["model_content_sha256"] == version["content_sha256"]
                     and validation["deployment_content_sha256"] == deployment["content_sha256"]
                     and version["algorithm"] in SUPPORTED_ALGORITHMS
                     and version["supported_targets"] and not version["archived"])
        return {**version, "status": "READY" if ready else "UNVERIFIED", "validation": validation,
                "deployment_id": deployment["id"] if deployment else None, "deployment": deployment,
                "readiness_scope": "protocol_io", "task_success_evaluated": False}

    def models(self, *, consumer_runtime_identity=None):
        """All active immutable versions for the legacy catalog integration."""
        result, page = [], 1
        while True:
            batch = self.list_versions(archived=False, page=page, page_size=100)
            result.extend(self.model(item["id"], consumer_runtime_identity=consumer_runtime_identity)
                          for item in batch["items"])
            if page >= batch["pages"]:
                return result
            page += 1
